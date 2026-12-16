"""Package atlas/<slug>/ as a versioned zip and post it to the current Canvas course (the one sanctioned write).

Run by /atlas-publish from the repo root, never by users:

    CANVAS_TOKEN="$(security find-generic-password -a eduard -s canvas-token -w)" \\
      python3 .eduard/tools/publish.py --slug <slug>
    python3 .eduard/tools/publish.py --slug <slug> --dry-run   # local only, no Canvas needed
    CANVAS_TOKEN=... python3 .eduard/tools/publish.py --slug <slug> --relink   # page only

The Canvas address and course come from state/auth.json, written by /course-init; CANVAS_BASE_URL and
CANVAS_COURSE_ID in the environment override it (a maintainer's testing hook, never a user-facing step).
stdout: one JSON object. stderr: progress and plain failure lines. Exit 0 done, 1 refused or failed, 2 usage.

Gotchas:
- The version is one past the higher of this machine's manifest `version` and any `atlas-<slug>-v<N>.zip`
  already in the course, so two instructors publishing from different machines never collide. --dry-run
  cannot see the course and uses the local manifest alone.
- The local manifest.json is rewritten (version, files, teaching_note) only once Canvas holds the file, and
  with exactly the bytes embedded in the zip. --dry-run never touches it.
- Zips are byte-deterministic: a leftover dist/ zip for the same version is reused when identical and
  refused when it differs; a dist/ version is never overwritten.
- graph/staging/, dotfiles, *.tmp and __pycache__ never enter the zip; a symbolic link anywhere in the atlas
  stops the run, since following one could post a file from outside the atlas, and so does any other file
  outside the atlas layout (MEMBER_RE), since every student's copy would refuse it.
- validate() refuses any member holding a Canvas download verifier, since that link opens the file for anyone
  who has the map; the refusal names the file and line, never the link.
- A map learned from last year's course (source_kind prior, or absent) is never posted into that course:
  a connected course equal to the manifest's source_course_id stops the run before any Canvas contact, since
  this year's students look only in this year's course.
- Canvas access per docs/canvas-playbook.md: GETs, plus the folder create (only when absent), the file
  announce, the upload itself and the page upsert. Every GET goes through .eduard/tools/canvas_http.py,
  the shipped tools' one Canvas read layer (the connection settings, the bearer rule, the backoff); the
  POSTs and the PUT, the sanctioned write, are built here and nowhere else, and POSTs are never retried
  since a repeat could post a second copy. The bearer header is attached unredirected and only to the
  course's Canvas address; the upload address never receives it.
- Students' copies find the map through one course page, `eduard` (PAGE_URL), which this tool writes
  (PUT, upsert) as the last step of the same sanctioned write: Canvas lets an enrolled student read a
  published page by its url even when the course hides its Pages and Files navigation, and lets them fetch a
  file by id even when it refuses the course's file listing (both without any tab check; a folder's contents
  listing is what the hidden Files tab blocks). The page links the posted file and states its sha256, and
  carries no other content. --relink rewrites only that page, pointing it at the highest version already in
  the course (the instructor's own file listing finds it), without posting a file.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    """A sibling tool as a module, loaded by path without leaving a __pycache__
    folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        f'ca_{name}', str(Path(__file__).resolve().parent / f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


canvas_http = _load('canvas_http')
_connection, _reason = canvas_http.connection, canvas_http.reason
FOLDER = 'eduard'
# The one course page students' copies read to find the map: fixed url, fixed title, no other content.
PAGE_URL = 'eduard'
PAGE_TITLE = 'EduARD'
SLUG_RE = re.compile(r'[a-z0-9][a-z0-9-]*')
REQUIRED = ('manifest.json', 'MAP.md', 'graph/structure.jsonl', 'graph/concepts.jsonl', 'graph/links.jsonl')
# Everything a map may carry besides manifest.json (docs/atlas-spec.md "Directory layout"); atlas-fetch.py
# refuses any other file, so one here would make every student's copy refuse the whole map.
MEMBER_RE = re.compile(r'(MAP|TEACHING|timeline)\.md|graph/(structure|concepts|links)\.jsonl|weeks/\d{2,}\.md')
# The zip format cannot store dates before 1980; also the stamp used when built_at is absent or unreadable.
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
MAX_PAGES = canvas_http.MAX_PAGES
# A Canvas download link's verifier opens the file for anyone holding the link, whatever the course has
# released; only atlases migrated from v1 crawls carry them (docs/atlas-spec.md, "v1 to v2").
VERIFIER_RE = re.compile(rb'[?&]verifier=')


parser = argparse.ArgumentParser(description='Package the atlas and post it to the current Canvas course.')
parser.add_argument('--slug', required=True, help='the atlas folder name under atlas/')
parser.add_argument('--dry-run', action='store_true',
                    help='build the zip and checksum only; no Canvas, no manifest write')
parser.add_argument('--relink', action='store_true',
                    help='post no file: rewrite the eduard page to point at the highest version already in the course')


def fail(message: str, code: int = 1) -> None:
    print(f'publish: {message}', file=sys.stderr)
    raise SystemExit(code)


def say(message: str) -> None:
    print(f'publish: {message}', file=sys.stderr)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def when(value) -> datetime.datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)


# ---- the local side: read, validate, package ----

def collect(atlas: Path) -> tuple[dict[str, bytes], bool]:
    """Every publishable file under the atlas as {posix relative path: bytes}, plus whether staging exists."""
    files: dict[str, bytes] = {}
    for top, dirs, names in os.walk(atlas, followlinks=False):
        here = Path(top)
        rel_dir = here.relative_to(atlas).as_posix()
        # Pruned in place, so the walk never descends into a build's venv (full of links) or extracted text.
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith('.') and d != '__pycache__'
                         and not (rel_dir == 'graph' and d == 'staging'))
        for entry in [*dirs, *names]:
            if (here / entry).is_symlink():
                fail(f'atlas/{atlas.name}/{(here / entry).relative_to(atlas).as_posix()} is a link to somewhere '
                     'else; the curriculum map must be plain files. Replace it with the file itself or remove '
                     'it, then run again.')
        for name in sorted(names):
            if name.startswith('.') or name.endswith(('.pyc', '.tmp')):
                continue
            rel = (here / name).relative_to(atlas).as_posix()
            if '\\' in rel:
                fail(f'atlas/{atlas.name}/{rel} has a name a student\'s copy would refuse to unpack; rename it.')
            files[rel] = (here / name).read_bytes()
    return files, (atlas / 'graph' / 'staging').exists()


def validate(slug: str, files: dict[str, bytes]) -> dict:
    """The loaded manifest, after checking the map is whole enough for a student's copy to load it."""
    for rel in REQUIRED:
        if rel not in files:
            fail(f'atlas/{slug}/{rel} is missing, so a student\'s copy could not load the map. Finish or '
                 're-run /atlas-build before posting.')
    stray = sorted(rel for rel in files if rel != 'manifest.json' and not MEMBER_RE.fullmatch(rel))
    if stray:
        fail(f'atlas/{slug}/{stray[0]} is not part of the curriculum map, and students\' copies refuse a map that '
             'carries anything else. Move it out of the map folder, then run again.')
    try:
        manifest = json.loads(files['manifest.json'])
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        fail(f'atlas/{slug}/manifest.json is not valid JSON ({e}); re-run the finalize step of /atlas-build.')
    if not isinstance(manifest, dict):
        fail(f'atlas/{slug}/manifest.json is not a JSON object; re-run the finalize step of /atlas-build.')
    if manifest.get('course_slug') not in (None, slug):
        fail(f'atlas/{slug}/manifest.json names course_slug {manifest["course_slug"]!r}; run with that --slug '
             'or correct the manifest.')
    folded: dict[str, str] = {}
    for rel in sorted(files):
        # Students' copies unpack onto case-folding disks and refuse such pairs (atlas-fetch.py).
        if rel.casefold() in folded:
            fail(f'atlas/{slug}/{rel} and atlas/{slug}/{folded[rel.casefold()]} differ only in capitals; a '
                 'student\'s copy would refuse the pair. Rename or remove one.')
        folded[rel.casefold()] = rel
    for rel in sorted(r for r in files if r.endswith('.jsonl')):
        for n, line in enumerate(files[rel].decode('utf-8', errors='replace').splitlines(), start=1):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except json.JSONDecodeError:
                fail(f'atlas/{slug}/{rel} line {n} is not valid JSON: the map looks half-written. Finish or '
                     're-run /atlas-build before posting.')
    for rel in sorted(files):
        hit = VERIFIER_RE.search(files[rel])
        if hit:
            line = files[rel].count(b'\n', 0, hit.start()) + 1
            fail(f'atlas/{slug}/{rel} line {line} holds a file link that opens the file for anyone who has the '
                 'map, released or not. Run python3 .eduard/tools/weave.py migrate --atlas '
                 f'atlas/{slug} to replace those links, then post again.')
    return manifest


def local_version(manifest: dict) -> int:
    v = manifest.get('version')
    # bool is an int subclass; a stray true must not read as version 1.
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def next_manifest(slug: str, manifest: dict, version: int, files: dict[str, bytes]) -> tuple[dict, bytes]:
    """The manifest as it ships: key order kept, version / teaching_note / files set, manifest.json not hashed."""
    # atlas-fetch.py refuses a package whose manifest names no course_slug; validate() has ruled out a mismatch,
    # so the only value left to replace is an explicit null, which the spread alone would carry through.
    new = {'course_slug': slug, **manifest}
    new['course_slug'] = slug
    new['version'] = version
    new['teaching_note'] = 'TEACHING.md' in files
    new['files'] = {rel: sha256(files[rel]) for rel in sorted(files) if rel != 'manifest.json'}
    return new, (json.dumps(new, indent=1, ensure_ascii=False) + '\n').encode('utf-8')


def build_zip(manifest_bytes: bytes, files: dict[str, bytes], built_at) -> bytes:
    """Byte-deterministic for the same atlas: fixed order, timestamp, permissions and compression level."""
    stamp = when(built_at)
    date_time = (stamp.astimezone(datetime.timezone.utc).timetuple()[:6]
                 if stamp and stamp.year >= 1980 else ZIP_EPOCH)
    members = [('manifest.json', manifest_bytes)]
    members += [(rel, files[rel]) for rel in sorted(files) if rel != 'manifest.json']
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for name, data in members:
            info = zipfile.ZipInfo(filename=name, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            # Unix attributes on every platform, so the same atlas zips to the same bytes on any machine.
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            zf.writestr(info, data, compresslevel=9)
    return buf.getvalue()


def write_dist(pairs: list[tuple[Path, bytes]]) -> bool:
    """Write each (path, bytes) that is absent; True when all were already there, identical.

    Every conflict is checked before anything is written, so a refusal never leaves a zip beside a
    checksum that belongs to different bytes.
    """
    for path, data in pairs:
        if path.exists() and path.read_bytes() != data:
            fail(f'{path.relative_to(ROOT)} already exists with different contents, and a packaged version is '
                 'never overwritten. Move it out of dist/ (or delete it, if it was never posted) and run again.')
    present = [path.exists() for path, _ in pairs]
    for (path, data), there in zip(pairs, present):
        if not there:
            with open(path, 'xb') as w:
                w.write(data)
    return all(present)


def write_manifest(atlas: Path, manifest_bytes: bytes) -> None:
    tmp = atlas / 'manifest.json.tmp'
    tmp.write_bytes(manifest_bytes)
    os.replace(tmp, atlas / 'manifest.json')


# ---- the Canvas side ----

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # The upload's confirm step has to see Canvas's 3xx itself: left alone, urllib would turn it into a GET
    # of the Location on its own, and that GET may carry the bearer only when it stays on the base URL.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# The writes' own opener: canvas_http's handles every GET, and follows redirects (bearer dropped).
OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=canvas_http.tls_context()))


def _open(req: urllib.request.Request, timeout: int) -> tuple[int, dict[str, str], bytes]:
    """(status, lowercased headers, body) of one write; an HTTP error status is returned, not raised."""
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        _unreachable(req.full_url, e)


def _unreachable(url: str, e: Exception) -> None:
    fail(f'could not reach {urllib.parse.urlsplit(url).netloc} ({_reason(e)}). Check '
         'the internet connection and run again; anything already posted stays posted.')


def _json(body: bytes) -> dict | list | None:
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _messages(body: bytes) -> str:
    data = _json(body)
    if not isinstance(data, dict):
        return 'no details given'
    errors = data.get('errors')
    if isinstance(errors, list):
        text = '; '.join(str(e.get('message', e)) if isinstance(e, dict) else str(e) for e in errors)
    else:
        text = json.dumps(errors) if errors else str(data.get('message', 'no details given'))
    return text[:300]


def _rate_limited(status: int, body: bytes) -> bool:
    return status == 429 or status >= 500 or (status == 403 and b'rate limit' in (body or b'').lower())


def refused(status: int, headers: dict[str, str], body: bytes, stage: str) -> None:
    # Canvas answers 401 both for a dead key and for a missing permission; only the first carries
    # WWW-Authenticate (canvas_http.dead_key reads it the same way), and only the first is fixed by /course-init.
    if _rate_limited(status, body):
        fail(f'Canvas asked for a pause during {stage} (rate limit) and kept asking; wait a minute and run '
             'again. Nothing is overwritten.')
    if status == 401 and headers.get('www-authenticate'):
        fail('Canvas did not accept the stored connection (401); it has probably expired. Run /course-init to '
             'reconnect, then post again.')
    if status in (401, 403):
        fail(f'Canvas refused {stage} ({status}): this sign-in\'s role in the current course is not allowed to do '
             'that. Posting needs a teacher, TA or course designer enrollment that may add files, in the course '
             'this copy is connected to.')
    if status == 404:
        fail(f'Canvas could not find what {stage} needed (404); check that the course connection names the '
             'current course (/course-init, the course step).')
    fail(f'Canvas answered {status} during {stage}: {_messages(body)}. Run again later; nothing is overwritten.')


class Canvas:
    """The current course as the signed-in instructor; the bearer goes only to the base URL, never across a redirect."""

    def __init__(self, base: str, course: str, token: str):
        self.base = base.rstrip('/')
        self.course = urllib.parse.quote(course, safe=':')
        self._token = token

    def on_base(self, url: str) -> bool:
        return canvas_http.on_base(url, self.base)

    def url(self, path: str, params: dict | None = None) -> str:
        return canvas_http.api_url(self.base, path, params)

    def _read_failed(self, e: Exception, stage: str) -> None:
        """A GET canvas_http gave up on, as this tool's plain failure line (every one ends the run)."""
        if isinstance(e, urllib.error.HTTPError):
            refused(status=e.code, headers={k.lower(): v for k, v in (e.headers or {}).items()}, body=e.body,
                    stage=stage)
        if isinstance(e, canvas_http.NotJson):
            fail(f'Canvas sent something other than JSON during {stage}; check the Canvas address in the course '
                 'connection (/course-init, the Canvas address step).')
        _unreachable(self.base, e)

    def get(self, url: str, stage: str) -> dict | list:
        """One GET on the base URL, retried per the playbook by canvas_http."""
        assert self.on_base(url), f'bearer requested for off-base host {urllib.parse.urlsplit(url).netloc}'
        try:
            data, _ = canvas_http.get_json(url, base=self.base, token=self._token, timeout=60,
                                           accept='application/json')
            return data
        except _READ_FAILURES as e:
            self._read_failed(e, stage)

    def get_all(self, path: str, params: dict, stage: str) -> list:
        url, out = self.url(path=path, params={**params, 'per_page': canvas_http.PER_PAGE}), []
        try:
            for page, _ in canvas_http.pages(url, base=self.base, token=self._token, timeout=60,
                                             accept='application/json', pause=0):
                if not isinstance(page, list):
                    fail(f'Canvas sent an unexpected answer during {stage}; check the course in the course connection (/course-init, the course step).')
                out.extend(page)
            return out
        except canvas_http.OffBase:
            fail(f'Canvas pointed the next page of {stage} at another address; stopping rather than follow it.')
        except canvas_http.PageCap:
            fail(f'{stage} ran past {MAX_PAGES} pages; stopping rather than post against an incomplete listing.')
        except _READ_FAILURES as e:
            self._read_failed(e, stage)

    def _write(self, method: str, path: str, fields: dict, stage: str, encoding: str) -> dict:
        """The sanctioned write's form requests, built here and nowhere else; never retried, since a
        repeated POST could leave a second copy of the map in the course."""
        req = urllib.request.Request(self.url(path=path), data=urllib.parse.urlencode(fields).encode(encoding),
                                     method=method)
        req.add_unredirected_header('Authorization', f'Bearer {self._token}')
        req.add_header('Accept', 'application/json')
        req.add_header('Content-Type', 'application/x-www-form-urlencoded')
        status, headers, body = _open(req, timeout=60)
        if status >= 400:
            refused(status=status, headers=headers, body=body, stage=stage)
        reply = _json(body)
        if not isinstance(reply, dict):
            fail(f'Canvas accepted {stage} but its answer was unreadable; check the course\'s Files and '
                 f'{PAGE_TITLE} pages before running again.')
        return reply

    def post_form(self, path: str, fields: dict, stage: str) -> dict:
        return self._write(method='POST', path=path, fields=fields, stage=stage, encoding='ascii')

    def put_form(self, path: str, fields: dict, stage: str) -> dict:
        # The page upsert: a repeat rewrites the same page, so unlike the file POSTs it is safe to run again.
        return self._write(method='PUT', path=path, fields=fields, stage=stage, encoding='utf-8')


_READ_FAILURES = (urllib.error.HTTPError, canvas_http.NotJson) + canvas_http.NETWORK_ERRORS


def find_folder(canvas: Canvas) -> dict | None:
    folders = canvas.get_all(path=f'/courses/{canvas.course}/folders', params={},
                             stage='the course folder listing')
    # full_name is "<root folder>/<name>"; only a top-level eduard counts, the same reading as sync.py's.
    return next((f for f in folders if (f.get('full_name') or '').split('/')[1:] == [FOLDER]), None)


def posted_versions(canvas: Canvas, slug: str) -> tuple[int, dict | None]:
    """The highest version already in the course and, for an exactly named copy, its file record."""
    files = canvas.get_all(path=f'/courses/{canvas.course}/files', params={'search_term': 'atlas-'},
                           stage='the course file search')
    # The optional -N suffix is Canvas's on_duplicate rename; such a copy still claims its version number
    # but is never linked, since students' copies accept only the exact name.
    pattern = re.compile(rf'atlas-{re.escape(slug)}-v(\d+)(?:-\d+)?\.zip')
    highest, record = 0, None
    for f in files:
        for name in (f.get('display_name'), f.get('filename')):
            m = pattern.fullmatch(name or '')
            if not m:
                continue
            n = int(m.group(1))
            if n > highest or (n == highest and record is None):
                highest, record = n, (f if name == f'atlas-{slug}-v{n}.zip' else None)
    return highest, record


def download_posted(canvas: Canvas, record: dict) -> bytes:
    """The posted zip's bytes, for --relink's checksum.

    Canvas answers a file download with a redirect to its file store; canvas_http follows it with the
    bearer dropped (the header is unredirected), so the key goes only to the base host. The body must be
    the whole file, since an empty read-back once put the checksum of nothing on the page."""
    url = record.get('url')
    if not url:
        fail('Canvas gave no download address for the posted file; open it on the Files page and run again.')
    try:
        body, _ = canvas_http.get_bytes(url, base=canvas.base, token=canvas._token, timeout=300)
    except urllib.error.HTTPError as e:
        fail(f'the posted file could not be read back ({e.code}); run again later.')
    except canvas_http.NETWORK_ERRORS as e:
        _unreachable(url, e)
    size = record.get('size')
    if not body or (isinstance(size, int) and len(body) != size):
        fail(f'the posted file read back as {len(body)} bytes, not {size}; nothing was written. Run again later.')
    return body


def page_body(canvas: Canvas, slug: str, version: int, record: dict, digest: str) -> str:
    """The page's whole content: one link to the posted file plus the facts a student's copy verifies."""
    fid, name = record['id'], f'atlas-{slug}-v{version}.zip'
    # The link is the course file's own page, which Canvas renders as a download for the holder of the
    # link; the api endpoint attribute is what Canvas's own editor writes, and what atlas-fetch.py reads.
    link = (f'<a class="instructure_file_link" title="{name}" '
            f'href="{canvas.base}/courses/{canvas.course}/files/{fid}/download?wrap=1" '
            f'data-api-endpoint="{canvas.base}/api/v1/courses/{canvas.course}/files/{fid}" '
            f'data-api-returntype="File">{name}</a>')
    return ('<p>This page is used by EduARD, the course companion that runs inside Claude Code. '
            'It tells each student\'s companion where the course\'s curriculum map is, so there is nothing '
            'to do here. If you are a student setting up the companion, follow the instructions in its '
            'folder; it picks this up by itself.</p>'
            f'<p>Curriculum map, version {version}: {link}</p>'
            f'<p><code>sha256 {digest} {name}</code></p>')


def write_page(canvas: Canvas, slug: str, version: int, record: dict, digest: str) -> dict:
    """Upsert the eduard page (part of the sanctioned write) and return Canvas's page record."""
    page = canvas.put_form(path=f'/courses/{canvas.course}/pages/{PAGE_URL}',
                           fields={'wiki_page[title]': PAGE_TITLE,
                                   'wiki_page[body]': page_body(canvas, slug, version, record, digest),
                                   'wiki_page[published]': 'true',
                                   'wiki_page[notify_of_update]': 'false'},
                           stage=f'writing the {PAGE_TITLE} page')
    return canvas.get(url=canvas.url(path=f'/courses/{canvas.course}/pages/{PAGE_URL}'),
                      stage=f'checking the {PAGE_TITLE} page')


def multipart(params: dict, file_field: str, filename: str, data: bytes) -> tuple[bytes, str]:
    """Canvas's upload form: the returned params in the order given, then the file, which must come last."""
    boundary = f'eduard-{secrets.token_hex(16)}'
    parts = []
    for key, value in params.items():
        text = '' if value is None else str(value)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{text}\r\n'.encode('utf-8'))
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
                 'Content-Type: application/zip\r\n\r\n'.encode('utf-8'))
    parts.append(data)
    parts.append(f'\r\n--{boundary}--\r\n'.encode('utf-8'))
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def upload(canvas: Canvas, name: str, data: bytes) -> dict:
    """Announce, send, confirm; returns Canvas's file record."""
    ticket = canvas.post_form(path=f'/courses/{canvas.course}/files',
                              fields={'name': name, 'size': len(data), 'content_type': 'application/zip',
                                      'parent_folder_path': FOLDER, 'on_duplicate': 'rename'},
                              stage='the upload request')
    upload_url, params = ticket.get('upload_url'), ticket.get('upload_params') or {}
    if not upload_url or not isinstance(params, dict):
        fail('Canvas did not hand back an upload address; nothing was sent. Run again later.')
    if urllib.parse.urlsplit(upload_url).scheme != 'https' and not canvas.on_base(upload_url):
        fail('Canvas handed back an upload address that is not secure; nothing was sent.')
    body, content_type = multipart(params=params, file_field=ticket.get('file_param') or 'file',
                                   filename=name, data=data)
    # No bearer here: the upload address may be a storage host, and the params carry their own authorisation.
    req = urllib.request.Request(upload_url, data=body, method='POST')
    req.add_header('Content-Type', content_type)
    status, headers, reply = _open(req, timeout=300)
    if status >= 400:
        fail(f'the upload itself was refused ({status}: {_messages(reply)}). Nothing was posted; run again later.')
    record = _json(reply) if status in (200, 201) else None
    location = headers.get('location') or (record.get('location') if isinstance(record, dict) else None)
    if location:
        if canvas.on_base(location):
            confirmed = canvas.get(url=location, stage='the upload confirmation')
        else:
            # a storage host's confirmation: fetched bare (canvas_http sends no bearer off the base URL)
            try:
                confirmed = _json(canvas_http.get_bytes(location, base=canvas.base, token=canvas._token, timeout=60)[0])
            except urllib.error.HTTPError:
                confirmed = None
            except canvas_http.NETWORK_ERRORS as e:
                _unreachable(location, e)
        if isinstance(confirmed, dict) and confirmed.get('id'):
            record = confirmed
    if not isinstance(record, dict) or not record.get('id'):
        fail(f'the upload went through but Canvas did not say which file it made. Look in the course\'s Files page, '
             f'folder {FOLDER}, before running again, so the same version is not posted twice.')
    return record


def blockers(record: dict, folder: dict | None, name: str, page: dict, fid: int) -> list[str]:
    """Reasons a student's copy could not find or open the posted file; empty when it can."""
    now, why = datetime.datetime.now(datetime.timezone.utc), []
    if record.get('display_name') != name:
        why.append(f'Canvas named it {record.get("display_name")!r} instead of {name!r}, so students\' copies '
                   'will not recognise it')
    # Students' copies find the map through the page, never by listing files, so a hidden Files page is no
    # longer a blocker; the page itself must be published and must carry the link.
    if page.get('url') != PAGE_URL or not page.get('published'):
        why.append(f'the {PAGE_TITLE} page is not published, so students\' copies cannot read where the map is')
    if f'/files/{fid}' not in str(page.get('body') or ''):
        why.append(f'the {PAGE_TITLE} page does not link the posted file')
    for what, obj in (('file', record), ('folder', folder or {})):
        if obj.get('locked'):
            why.append(f'the {what} is unpublished')
        if obj.get('hidden'):
            why.append(f'the {what} is hidden from students')
        unlock, lock = when(obj.get('unlock_at')), when(obj.get('lock_at'))
        if unlock and unlock > now:
            why.append(f'the {what} opens only at {obj["unlock_at"]}')
        if lock and lock < now:
            why.append(f'the {what} closed at {obj["lock_at"]}')
    return why


def instructor_gate() -> None:
    try:
        auth = json.loads((ROOT / 'state' / 'auth.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        fail('this copy is not connected to Canvas yet; run /course-init first.')
    except json.JSONDecodeError:
        fail('the connection record is unreadable; run /course-init to reconnect.')
    if auth.get('role') != 'instructor':
        fail('posting the curriculum map is for the course\'s instructors; this connection is not one.')


def source_gate(manifest: dict, course_id: str) -> None:
    """Refuse when the course connection is the last-year course the map was learned from (SKILL.md P4)."""
    # A missing source_kind reads as prior (docs/atlas-spec.md); a staged map may share its course's id.
    if (manifest.get('source_kind') in (None, 'prior')
            and str(manifest.get('source_course_id') or '').strip() == course_id.strip()):
        fail('the curriculum map was learned from last year\'s course, and the course connection '
             'points at that same course, where this year\'s students never look. Nothing was '
             'posted. Reconnect to this year\'s course with /course-init, or, if this is this year\'s course, '
             'record the map\'s source as this year\'s (manifest.json source_kind "staged"), then run again.')


def main(slug: str, dry_run: bool, relink: bool) -> None:
    if not SLUG_RE.fullmatch(slug):
        fail(f'--slug {slug!r} is not an atlas folder name (lowercase letters, digits and hyphens).', code=2)
    atlas = ROOT / 'atlas' / slug
    if not atlas.is_dir():
        fail(f'there is no atlas/{slug}/ on this machine; build it with /atlas-build first.', code=2)
    files, staging = collect(atlas)
    manifest = validate(slug=slug, files=files)
    if staging:
        say('graph/staging/ left out: build intermediates are never posted')

    if dry_run and relink:
        fail('--dry-run and --relink exclude each other: one packages only, the other writes the page only.', code=2)
    canvas = folder = course_id = None
    posted, posted_record = 0, None
    if not dry_run:
        instructor_gate()
        base, course_id = _connection()
        token = canvas_http.token()
        if not (base and course_id):
            fail('no Canvas course is connected on this copy (state/auth.json has no Canvas address or course); '
                 'run /course-init.', code=2)
        if not token:
            fail('no Canvas access key is stored on this computer: run /course-init.', code=2)
        source_gate(manifest=manifest, course_id=course_id)
        canvas = Canvas(base=base, course=course_id, token=token)
        folder = find_folder(canvas)
        posted, posted_record = posted_versions(canvas=canvas, slug=slug)

    if relink:
        if not posted_record:
            fail(f'no atlas-{slug}-v<N>.zip is in the course yet, so there is nothing to link; run without --relink '
                 'to post one.')
        record = canvas.get(url=canvas.url(path=f'/courses/{canvas.course}/files/{posted_record["id"]}'),
                            stage='reading the posted file')
        # The page states the zip's sha256 so a student's copy can check the download; the posted bytes are
        # read back for it (GET to the file's own url, on the base host when Canvas keeps it there).
        digest = sha256(download_posted(canvas, record))
        page = write_page(canvas, slug, posted, record, digest)
        name = f'atlas-{slug}-v{posted}.zip'
        why = blockers(record=record, folder=folder, name=name, page=page, fid=record['id'])
        say(f'the {PAGE_TITLE} page now points at version {posted} (file {record["id"]})')
        print(json.dumps({'version': posted, 'relinked': True, 'uploaded': False, 'file_id': record.get('id'),
                          'display_name': record.get('display_name'), 'sha256': digest,
                          'course_id': course_id, 'page_url': page.get('url'),
                          'page_html_url': page.get('html_url'), 'page_published': bool(page.get('published')),
                          'visible_to_students': not why, 'why_not_visible': why}))
        return

    version = max(local_version(manifest), posted) + 1
    new_manifest, manifest_bytes = next_manifest(slug=slug, manifest=manifest, version=version, files=files)
    zip_bytes = build_zip(manifest_bytes=manifest_bytes, files=files, built_at=manifest.get('built_at'))
    digest, name = sha256(zip_bytes), f'atlas-{slug}-v{version}.zip'
    (ROOT / 'dist').mkdir(exist_ok=True)
    reused = write_dist([(ROOT / 'dist' / name, zip_bytes),
                         (ROOT / 'dist' / f'{name}.sha256', f'{digest}  {name}\n'.encode('ascii'))])
    count = len(new_manifest['files']) + 1
    say(f'{"reused" if reused else "packaged"} dist/{name}: {count} files, {len(zip_bytes)} bytes')

    result = {'version': version, 'zip': f'dist/{name}', 'sha256': digest, 'size': len(zip_bytes),
              'file_count': count, 'reused_zip': reused, 'staging_left_out': staging, 'dry_run': dry_run,
              'uploaded': False, 'file_id': None}
    if dry_run:
        result['would_write'] = {k: new_manifest[k] for k in ('version', 'teaching_note', 'files')}
        result['note'] = 'version from this machine\'s manifest only; a real run also counts versions in the course'
        print(json.dumps(result))
        return

    folder_created = folder is None
    if folder_created:
        folder = canvas.post_form(path=f'/courses/{canvas.course}/folders',
                                  fields={'name': FOLDER, 'parent_folder_path': '/'},
                                  stage='creating the eduard folder')
    record = upload(canvas=canvas, name=name, data=zip_bytes)
    # Recorded as soon as Canvas holds the file, so this machine never re-offers or re-uses this version.
    write_manifest(atlas=atlas, manifest_bytes=manifest_bytes)
    say(f'posted as file {record["id"]}; this machine\'s manifest now says version {version}')
    record = canvas.get(url=canvas.url(path=f'/courses/{canvas.course}/files/{record["id"]}'),
                        stage='checking the posted file')
    size_matches = record.get('size') == len(zip_bytes)
    # The page is the last step of the same write: students' copies read it to find the file by id.
    page = write_page(canvas, slug, version, record, digest)
    why = blockers(record=record, folder=folder, name=name, page=page, fid=record['id'])
    result.update({'uploaded': True, 'file_id': record.get('id'), 'display_name': record.get('display_name'),
                   'course_id': course_id, 'folder_created': folder_created,
                   'page_url': page.get('url'), 'page_html_url': page.get('html_url'),
                   'page_published': bool(page.get('published')),
                   'size_matches': size_matches, 'visible_to_students': size_matches and not why,
                   'why_not_visible': why, 'manifest_written': True})
    print(json.dumps(result))
    if not size_matches:
        fail(f'Canvas holds {record.get("size")} bytes for {name}, not {len(zip_bytes)}. Delete that file from the '
             f'course\'s Files page (folder {FOLDER}) and run again; students\' copies would refuse it.')


if __name__ == '__main__':
    args = parser.parse_args()
    main(slug=args.slug, dry_run=args.dry_run, relink=args.relink)
