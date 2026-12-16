"""Pick up the course's posted curriculum map from Canvas into atlas/<slug>/; run by /course-init, never by users.

Finds the newest visible atlas-<slug>-v<N>.zip in the current course: first through the course's
`eduard` page, which /atlas-publish writes and which links the posted file by id (a published
page and a file fetched by id are readable by any enrolled student even when the course hides its
Pages and Files navigation; only the course-wide file listing is blocked then), else through the
file listing itself for a map posted before that page existed. Downloads it with the person's own
access key into a scratch folder outside the repo, verifies every member against the sha256 map
in the zip's own manifest.json, unpacks it into a temporary folder, swaps that into atlas/<slug>/,
deletes the download, and records the folder in state/status.md (docs/packaging.md,
docs/atlas-spec.md "manifest.json").

    python3 .eduard/tools/atlas-fetch.py [--update]

(`py` or `python` on Windows. The access key comes from the operating system's secure storage through
canvas_http.py; the download goes to CA_SCRATCH when set, else the system's per-user temporary folder.)

The Canvas address and course come from state/auth.json, written by /course-init; CANVAS_BASE_URL and
CANVAS_COURSE_ID in the environment override it (a maintainer's testing hook, never a user-facing step).

--update is the same procedure, offered by /graph-update when it sees a newer version: it only ever
considers the map already on this machine, never a differently named one.

stdout: one JSON object {"slug","version","files","counts","fetched","reason"} on success, nothing
otherwise. stderr: progress and one plain line on failure. Exit codes: 0 picked up or already
current; 1 Canvas refused or unreachable, a build is in progress here, or a local write failed;
2 usage, no course connected, or missing environment; 3 no curriculum map posted yet; 4 the download failed verification
(checksum, unlisted or missing member, a file outside the map's layout, unsafe path, link, name or
version mismatch); 5 the connection works but the course has no eduard page and does not let
this account list its files (a map posted by an older /atlas-publish into a course that hides Files).

Gotchas:
- GET only (docs/canvas-playbook.md rule 1): every request goes through .eduard/tools/canvas_http.py,
  which builds nothing else and attaches the bearer header unredirected and only to the course's Canvas
  address: urllib copies ordinary headers onto a redirect to the file store (gotcha 4).
- Nothing reaches atlas/ until every member has verified, and the old folder is swapped out rather
  than overwritten, so a failure at any point leaves the previous map as it was.
- Sizes are counted from the bytes actually read, never from the zip's headers, which a damaged or
  hostile file can misstate.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
import time
import tempfile
import urllib.error
import urllib.parse
import zipfile
import zlib

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


def _load(name: str):
    """A sibling tool as a module, loaded by path without leaving a __pycache__
    folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        f'ca_{name}', os.path.join(os.path.dirname(os.path.abspath(__file__)), f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


canvas_http = _load('canvas_http')
_connection, _reason, _on_base, _next_link = (canvas_http.connection, canvas_http.reason,
                                              canvas_http.on_base, canvas_http.next_link)
NETWORK_ERRORS = canvas_http.NETWORK_ERRORS
ZIP_NAME_RE = re.compile(r'atlas-([a-z0-9][a-z0-9-]*)-v(\d+)\.zip')
SLUG_RE = re.compile(r'[a-z0-9][a-z0-9-]*')
LOCAL_SLUG_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')   # the hook's rule for the status line
SHA256_RE = re.compile(r'[0-9a-f]{64}')
PAGE_URL = 'eduard'   # the one page /atlas-publish writes; its body links the posted file by id
FILE_ID_RE = re.compile(r'/files/(\d+)')
# The only files a posted map may hold besides manifest.json (docs/atlas-spec.md "Directory layout"; the
# same pattern is in publish.py). Anything else is refused: a CLAUDE.md, AGENTS.md, .claude/, .agents/,
# .codex/ or .eduard/ folder would be read by Claude Code or Codex as instructions, and a graph/staging/
# folder would make every later update stop.
MEMBER_RE = re.compile(r'(MAP|TEACHING|timeline)\.md|graph/(structure|concepts|links)\.jsonl|weeks/\d{2,}\.md')
# The whole local atlas is a few MB. These ceilings only stop a damaged or hostile file from
# filling the disk; raise them if a real atlas ever approaches them.
MAX_DOWNLOAD = 256 * 2**20
MAX_UNPACKED = 1024 * 2**20
MAX_MEMBERS = 20000
MAX_PAGES = canvas_http.MAX_PAGES        # the playbook's pagination cap
TIMEOUT = 60
CHUNK = 2**16
# What zipfile raises on a corrupt or truncated member: a bad CRC, a broken deflate stream, a stream
# cut short, or a compression method this Python lacks. All mean "did not arrive intact".
UNREADABLE = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError)

parser = argparse.ArgumentParser(
    description='Pick up the curriculum map posted in the current Canvas course (run by /course-init).')
parser.add_argument('--update', action='store_true',
                    help='only look for a newer version of the map already on this machine')


class FetchError(Exception):
    """A failure that ends the run with `code` and one plain stderr line."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _env() -> dict[str, str]:
    base, cid = _connection()
    if not (base and cid):
        raise FetchError(2, 'no Canvas course is connected on this copy (state/auth.json has no Canvas address '
                            'or course): run /course-init')
    token = canvas_http.credential()
    if not token:
        raise FetchError(2, 'this copy is not connected to Canvas yet: run /course-init')
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != 'https' or not parts.netloc or parts.path:
        raise FetchError(2, f'the Canvas address {base!r} is not a bare https address: fix it with /course-init (the Canvas address step)')
    if not cid.isdigit():
        raise FetchError(2, f'the course {cid!r} is not a course number: fix it with /course-init (the course step)')
    # The download is course data from Canvas; it must never land inside the repo, even briefly.
    try:
        scratch = canvas_http.scratch_dir()
    except ValueError as e:
        raise FetchError(2, str(e)) from None
    return {'base': base, 'cid': cid, 'token': token, 'scratch': scratch}


def _inside(path: str, parent: str) -> bool:
    path, parent = os.path.realpath(path), os.path.realpath(parent)
    try:
        return os.path.normcase(os.path.commonpath([path, parent])) == os.path.normcase(parent)
    except ValueError:      # Windows: paths on different drives share nothing
        return False


def _open(url: str, env: dict[str, str]):
    """One GET through canvas_http, open for reading: the playbook's backoff, the key only to the Canvas
    host and never across a redirect. An HTTPError that escapes carries `throttled`, read by list_posted
    and page_posted: a throttle that outlasted the retries is no refusal."""
    return canvas_http.open_get(url, base=env['base'], token=env['token'], timeout=TIMEOUT)


def _connection_ok(env: dict[str, str]) -> bool:
    try:
        with _open(f'{env["base"]}/api/v1/users/self', env):
            return True
    except NETWORK_ERRORS:
        return False


def _course_ok(env: dict[str, str]) -> bool:
    """A course whose Files tab is hidden from students answers 404 for its file list but not for itself."""
    try:
        with _open(f'{env["base"]}/api/v1/courses/{env["cid"]}', env):
            return True
    except NETWORK_ERRORS:
        return False


def _get_json(url: str, env: dict[str, str]):
    with _open(url, env) as resp:
        return json.load(resp)


def page_posted(env: dict[str, str]) -> list[dict] | None:
    """The file records the eduard page links, or None when the course has no such page.

    A student may read a published page by its url and a file by its id whatever the course's
    navigation hides, so this needs no file listing. Each record gets `page_sha256` when the page
    states the zip's checksum beside that file's name, and download() checks the bytes against it."""
    base, cid = env['base'], env['cid']
    try:
        page = _get_json(f'{base}/api/v1/courses/{cid}/pages/{PAGE_URL}', env)
    except urllib.error.HTTPError as e:
        if getattr(e, 'throttled', False):
            raise FetchError(1, f'Canvas kept asking for a pause ({e.code}) while reading the course\'s '
                                f'{PAGE_URL} page; try again shortly') from None
        if e.code in (401, 403, 404):
            # No page, or one this account may not read (unpublished): the file listing is the fallback.
            return None
        raise FetchError(1, f'Canvas answered {e.code} while reading the course\'s {PAGE_URL} page; try again shortly') from None
    except ValueError:
        return None
    except NETWORK_ERRORS as e:
        raise FetchError(1, f'Canvas unreachable at {base} ({_reason(e)}); try again shortly') from None
    body = page.get('body') if isinstance(page, dict) else None
    if not isinstance(body, str):
        return []
    files = []
    for fid in dict.fromkeys(FILE_ID_RE.findall(body)):
        try:
            rec = _get_json(f'{base}/api/v1/courses/{cid}/files/{fid}', env)
        except urllib.error.HTTPError as e:
            # A link the page carries to a file this account cannot open is not a map it can use.
            if e.code in (401, 403, 404) and not getattr(e, 'throttled', False):
                print(f'[warn] the {PAGE_URL} page links file {fid}, which this account cannot open', file=sys.stderr)
                continue
            raise FetchError(1, f'Canvas answered {e.code} for a file the {PAGE_URL} page links; try again shortly') from None
        except ValueError:
            continue
        except NETWORK_ERRORS as e:
            raise FetchError(1, f'Canvas unreachable at {base} ({_reason(e)}); try again shortly') from None
        if not isinstance(rec, dict):
            continue
        name = rec.get('display_name') or rec.get('filename') or ''
        m = re.search(rf'([0-9a-f]{{64}})\s+{re.escape(name)}\b', body) if name else None
        if m:
            rec['page_sha256'] = m.group(1)
        files.append(rec)
    return files


def list_posted(env: dict[str, str]) -> list[dict]:
    """Every course file whose name contains atlas-, across pages."""
    url = canvas_http.api_url(env['base'], f'/courses/{env["cid"]}/files',
                              {'search_term': 'atlas-', 'per_page': canvas_http.PER_PAGE})
    files = []
    try:
        for page, _ in canvas_http.pages(url, base=env['base'], token=env['token'], timeout=TIMEOUT, pause=0):
            if not isinstance(page, list):
                raise FetchError(1, 'Canvas sent something other than a file listing: check the connection with /course-init')
            files.extend(f for f in page if isinstance(f, dict))
        return files
    except canvas_http.PageCap:
        print(f'[warn] file listing stopped at the {MAX_PAGES}-page cap', file=sys.stderr)
        return files
    except canvas_http.OffBase:
        raise FetchError(1, 'Canvas pointed the next page of files at another address; stopped there') from None
    except urllib.error.HTTPError as e:
        if getattr(e, 'throttled', False):
            raise FetchError(1, f'Canvas kept asking for a pause ({e.code}) while listing the course files; '
                                'try again shortly') from None
        if e.code in (401, 403):
            if _connection_ok(env):
                raise FetchError(5, "Canvas does not let this account list the course's files, so a posted "
                                    'map cannot be found') from None
            raise FetchError(1, f'Canvas refused the connection: {canvas_http.reconnect()}') from None
        if e.code == 404:
            # Canvas answers 404 both for a course this account cannot see and for a course that
            # hides its Files from students; the course itself answering tells the two apart.
            if _course_ok(env):
                raise FetchError(5, "Canvas does not let this account list the course's files, so a posted "
                                    'map cannot be found') from None
            raise FetchError(1, f'Canvas has no course {env["cid"]} for this account: check the course chosen '
                                'in /course-init') from None
        raise FetchError(1, f'Canvas answered {e.code} while listing the course files; try again shortly') from None
    except canvas_http.NotJson:
        raise FetchError(1, 'Canvas sent something other than a file listing: check the connection with /course-init') from None
    except NETWORK_ERRORS as e:
        raise FetchError(1, f'Canvas unreachable at {env["base"]} ({_reason(e)}); try again shortly') from None


def _ts(value) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    # Comparing a naive stamp with an aware clock raises; Canvas stamps without an offset are UTC.
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)


def _visible(f: dict, now: datetime.datetime) -> bool:
    # The playbook's gate on the file record, as sync.py's gate() applies it, so both tools agree on
    # which posted copy students can open. sync.py also applies the folder's state; this listing need
    # not, since a student's own file listing already leaves out what a hidden or unpublished folder holds.
    if f.get('hidden') or f.get('hidden_for_user') or f.get('locked_for_user'):
        return False
    unlock, lock = _ts(f.get('unlock_at')), _ts(f.get('lock_at'))
    # A file's `locked` is Canvas's unpublished flag, so no unlock date opens it (sync.py reads it the
    # same way): an instructor's listing shows unpublished files that no student can open.
    if f.get('locked'):
        return False
    if unlock and unlock > now:
        return False
    if lock and lock < now:
        return False
    return True


def pick(files: list[dict], active: str | None, update: bool) -> tuple[str, int, dict] | None:
    """The newest visible posted map: this machine's own slug when it is posted, else the latest posted."""
    now = datetime.datetime.now(datetime.timezone.utc)
    posted = []
    for f in files:
        names = [n for n in (f.get('display_name'), f.get('filename')) if isinstance(n, str)]
        m = next((ZIP_NAME_RE.fullmatch(n) for n in names if ZIP_NAME_RE.fullmatch(n)), None)
        if m and f.get('url') and _visible(f, now):
            posted.append((m.group(1), int(m.group(2)), f))
    mine = [p for p in posted if p[0] == active]
    if mine or (update and active):
        posted = mine
    if not posted:
        return None
    best = {}
    for slug, n, f in posted:
        if slug not in best or (n, f.get('id') or 0) > (best[slug][1], best[slug][2].get('id') or 0):
            best[slug] = (slug, n, f)
    if len(best) > 1:
        # Two differently named maps in one course: the instructor's most recent post is the one meant.
        print(f'[warn] several maps posted ({sorted(best)}); taking the most recently posted', file=sys.stderr)
    return max(best.values(), key=lambda p: p[2].get('created_at') or '')


def active_slug() -> str | None:
    """The map this machine uses, resolved the way sync.py and the session hook resolve it."""
    try:
        with open(os.path.join(ROOT, 'state', 'status.md'), encoding='utf-8', errors='replace') as fh:
            for line in fh:
                m = re.match(r'- atlas folder: (\S+)', line.strip())
                if m and LOCAL_SLUG_RE.fullmatch(m.group(1)) and '..' not in m.group(1):
                    return m.group(1)
    except FileNotFoundError:
        pass
    try:
        cands = [d for d in sorted(os.listdir(os.path.join(ROOT, 'atlas')))
                 if os.path.exists(os.path.join(ROOT, 'atlas', d, 'graph', 'structure.jsonl'))]
    except FileNotFoundError:
        cands = []
    return cands[0] if len(cands) == 1 else None


def local_manifest(slug: str | None) -> dict | None:
    """None when there is no map folder by that name; {} when the folder has no readable manifest."""
    if not slug or not os.path.isdir(os.path.join(ROOT, 'atlas', slug)):
        return None
    try:
        with open(os.path.join(ROOT, 'atlas', slug, 'manifest.json'), encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _version(manifest: dict) -> int:
    v = manifest.get('version')
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def skip_reason(local: dict, posted_version: int, posted_file: dict) -> str | None:
    have = _version(local)
    if have == posted_version:
        return 'already_current'
    if have > posted_version:
        return 'local_is_newer'
    built, created = _ts(local.get('built_at')), _ts(posted_file.get('created_at'))
    # A local build made after the posted copy was uploaded is newer work, whatever version it carries:
    # a rebuild keeps the version of the map it started from (weave.py render leaves it alone), so an
    # older posted copy must never replace it (sync.py applies the same rule before offering an update).
    if built and created and created < built:
        return 'local_build_is_newer'
    return None


def download(f: dict, env: dict[str, str], into: str) -> str:
    path = os.path.join(into, 'atlas.zip')
    try:
        resp = _open(f['url'], env)
    except urllib.error.HTTPError as e:
        raise FetchError(1, f'Canvas answered {e.code} for the curriculum map download; try again shortly') from None
    except NETWORK_ERRORS as e:
        raise FetchError(1, f'Canvas unreachable during the download ({_reason(e)}); try again shortly') from None
    total = 0
    with resp, open(path, 'wb') as out:
        while True:
            try:
                chunk = resp.read(CHUNK)
            except NETWORK_ERRORS:
                raise FetchError(1, 'the download was interrupted; try again shortly') from None
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD:
                raise FetchError(4, f'the posted file is larger than {MAX_DOWNLOAD // 2**20} MB, far beyond any curriculum map')
            out.write(chunk)
    size = f.get('size')
    if isinstance(size, int) and size != total:
        raise FetchError(4, f'the download arrived incomplete ({total} of {size} bytes); try again')
    expected = f.get('page_sha256')
    if expected:
        digest = hashlib.sha256()
        with open(path, 'rb') as fh:
            for chunk in iter(lambda: fh.read(CHUNK), b''):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise FetchError(4, 'the downloaded file does not match the checksum the course\'s '
                                f'{PAGE_URL} page states for it; nothing was changed')
    print(f'[fetch] {f.get("display_name")}: {total} bytes', file=sys.stderr)
    return path


def _unsafe(name: str) -> str | None:
    if '\x00' in name or '\\' in name:
        return 'a backslash or NUL in its name'
    if name.startswith('/') or re.match(r'[A-Za-z]:', name):
        return 'an absolute path'
    if any(part in ('..', '.') for part in name.rstrip('/').split('/')):
        return 'a parent-folder step'
    if '//' in name.rstrip('/'):
        return 'an empty path segment'
    return None


def verify_and_extract(zip_path: str, into: str, expect_slug: str | None = None,
                       expect_version: int | None = None) -> tuple[dict, int]:
    """Unpack zip_path into the empty folder `into` only as far as every member verifies.

    Returns (manifest, files written, manifest.json included). Raises FetchError(4) on anything
    unverifiable, after which `into` may hold partial output: the caller deletes it, never uses it.
    """
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise FetchError(4, 'the download is not a readable zip') from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise FetchError(4, f'the zip holds {len(infos)} entries, far beyond any curriculum map')
        for info in infos:
            why = _unsafe(info.filename)
            if why:
                raise FetchError(4, f'refused: member {info.filename!r} has {why}')
            kind = stat.S_IFMT(info.external_attr >> 16)
            if kind == stat.S_IFLNK:
                raise FetchError(4, f'refused: member {info.filename!r} is a link')
            if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
                raise FetchError(4, f'refused: member {info.filename!r} is not a plain file or folder')
            if info.flag_bits & 0x1:
                raise FetchError(4, f'refused: member {info.filename!r} is encrypted')
        members = [i for i in infos if not i.is_dir()]

        # The manifest marks the atlas root, so the zip may hold the files bare or under one folder.
        found = [i for i in members if i.filename.rsplit('/', 1)[-1] == 'manifest.json']
        if not found:
            raise FetchError(4, 'the zip has no manifest.json, so nothing in it can be verified')
        depth = min(i.filename.count('/') for i in found)
        top = [i for i in found if i.filename.count('/') == depth]
        if len(top) > 1:
            raise FetchError(4, 'the zip holds more than one top-level manifest.json')
        manifest_info = top[0]
        prefix = manifest_info.filename[:-len('manifest.json')]
        for info in infos:
            if not (info.filename.startswith(prefix) or (info.is_dir() and prefix.startswith(info.filename))):
                raise FetchError(4, f'refused: member {info.filename!r} sits outside the map folder')

        if manifest_info.file_size > 16 * 2**20:
            raise FetchError(4, 'manifest.json is implausibly large')
        try:
            manifest_bytes = zf.read(manifest_info)
            manifest = json.loads(manifest_bytes)
        except UNREADABLE + (ValueError,):
            raise FetchError(4, 'manifest.json is damaged or not valid JSON') from None
        if not isinstance(manifest, dict):
            raise FetchError(4, 'manifest.json is not an object')
        slug = manifest.get('course_slug')
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
            raise FetchError(4, f'manifest.json names no usable course_slug ({slug!r})')
        if expect_slug is not None and slug != expect_slug:
            raise FetchError(4, f'the file is named for {expect_slug!r} but its manifest says {slug!r}')
        if expect_version is not None and _version(manifest) != expect_version:
            raise FetchError(4, f'the file is named version {expect_version} but its manifest says '
                                f'{manifest.get("version")!r}')
        listed = manifest.get('files')
        if not isinstance(listed, dict) or not listed:
            raise FetchError(4, 'manifest.json carries no checksums, so the map cannot be verified')
        want = {}
        for rel, digest in listed.items():
            if not (isinstance(rel, str) and isinstance(digest, str) and SHA256_RE.fullmatch(digest.lower())):
                raise FetchError(4, f'manifest.json has a malformed checksum entry for {rel!r}')
            if not MEMBER_RE.fullmatch(rel):
                raise FetchError(4, f'refused: {rel!r} is not part of a curriculum map')
            want[rel] = digest.lower()
        if 'graph/structure.jsonl' not in want:
            raise FetchError(4, 'the posted file holds no curriculum map (graph/structure.jsonl is not listed)')

        plan, seen = [], set()
        for info in members:
            if info is manifest_info:
                continue
            rel = info.filename[len(prefix):]
            if rel not in want:
                raise FetchError(4, f'refused: {rel!r} is in the zip but not in its manifest')
            # APFS and NTFS fold case by default: two names differing only in case would overwrite.
            if rel.casefold() in seen:
                raise FetchError(4, f'refused: {rel!r} appears twice')
            seen.add(rel.casefold())
            plan.append((info, rel))
        absent = sorted(set(want) - {rel for _, rel in plan})
        if absent:
            raise FetchError(4, f'{len(absent)} file(s) the manifest lists are missing from the zip, '
                                f'first {absent[0]!r}')
        folders = set()
        for _, rel in plan:
            parts = rel.casefold().split('/')
            folders.update('/'.join(parts[:k]) for k in range(1, len(parts)))
        clash = sorted(rel for _, rel in plan if rel.casefold() in folders)
        if clash:
            raise FetchError(4, f'refused: {clash[0]!r} is both a file and a folder')

        root = os.path.realpath(into)
        unpacked = 0
        for info, rel in plan:
            target = os.path.join(root, *rel.split('/'))
            if not _inside(os.path.dirname(target), root):
                raise FetchError(4, f'refused: {rel!r} resolves outside the map folder')
            os.makedirs(os.path.dirname(target), exist_ok=True)
            digest = hashlib.sha256()
            try:
                with zf.open(info) as src, open(target, 'wb') as out:
                    while True:
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        unpacked += len(chunk)
                        if unpacked > MAX_UNPACKED:
                            raise FetchError(4, f'the map unpacks to more than {MAX_UNPACKED // 2**20} MB, '
                                                'far beyond any curriculum map')
                        digest.update(chunk)
                        out.write(chunk)
            except UNREADABLE:
                raise FetchError(4, f'{rel!r} is damaged inside the zip') from None
            if digest.hexdigest() != want[rel]:
                raise FetchError(4, f'checksum mismatch on {rel!r}: the map did not arrive intact')
        with open(os.path.join(root, 'manifest.json'), 'wb') as out:
            out.write(manifest_bytes)
    print(f'[verify] {len(plan)} files match the manifest checksums', file=sys.stderr)
    return manifest, len(plan) + 1


def _rename(src: str, dst: str) -> None:
    """os.rename, retried briefly on Windows, where a folder cannot be renamed while any program (an
    antivirus scan, a search indexer, the session hook) holds a file inside it open."""
    for attempt in range(5):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if sys.platform != 'win32' or attempt == 4:
                raise
            time.sleep(0.5 * (attempt + 1))


def install(extracted: str, slug: str) -> None:
    """Swap the verified folder into atlas/<slug>/; the old map stays until the new one is in place."""
    atlas_root = os.path.join(ROOT, 'atlas')
    os.makedirs(atlas_root, exist_ok=True)
    dest = os.path.join(atlas_root, slug)
    incoming = os.path.join(atlas_root, f'.{slug}.incoming-{os.getpid()}')
    old = os.path.join(atlas_root, f'.{slug}.old-{os.getpid()}')
    # The scratchpad may be on another volume, where rename cannot reach; copying beside the
    # destination first keeps the swap itself to two renames on one volume.
    shutil.rmtree(incoming, ignore_errors=True)
    shutil.move(extracted, incoming)
    try:
        if os.path.isdir(dest):
            _rename(dest, old)
        try:
            _rename(incoming, dest)
        except OSError:
            if os.path.isdir(old):
                _rename(old, dest)
            raise
    finally:
        shutil.rmtree(incoming, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)


def record_status(slug: str, manifest: dict) -> None:
    """Point state/status.md at this map; every other line is left for sync.py to own."""
    path = os.path.join(ROOT, 'state', 'status.md')
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    # Same wording as sync.py's map line, so the banner reads the same whichever tool wrote last.
    source = manifest.get('term') or manifest.get('source_run')
    bits = [f'built from the {source} offering' if source else 'present']
    weeks = (manifest.get('counts') or {}).get('weeks')
    if weeks:
        bits.append(f'{weeks} release weeks')
    if _version(manifest):
        bits.append(f'version {_version(manifest)}')
    fresh = [f'- atlas folder: {slug}', f'- curriculum map: {", ".join(bits)}']
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        lines = ['# EduARD status', '']
    out, placed = [], False
    for line in lines:
        s = line.strip()
        # The "newer map posted" line describes the map just replaced; the next sync rewrites it if still true.
        # The session hook's offer comes from meta.json instead, and its version check against this
        # manifest keeps it quiet until that sync rewrites the field.
        if s.startswith(('- atlas folder:', '- curriculum map:', '- newer curriculum map posted')):
            if not placed:
                out += fresh
                placed = True
            continue
        out.append(line)
    if not placed:
        at = next((i + 1 for i, line in enumerate(out) if line.strip().startswith('- course:')), None)
        if at is None:
            at = next((i for i, line in enumerate(out) if line.strip().startswith('- ')), len(out))
        out[at:at] = fresh
    with open(f'{path}.tmp', 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(out).rstrip('\n') + '\n')
    os.replace(f'{path}.tmp', path)


def _count_files(folder: str) -> int:
    return sum(len(names) for _, _, names in os.walk(folder))


def main(update: bool) -> int:
    env = _env()
    active = active_slug()
    local = local_manifest(active)
    files = page_posted(env)
    if not files:
        try:
            files = list_posted(env)
        except FetchError as e:
            # The page exists but points at nothing this account can open, and the listing is refused:
            # the map is not reachable yet, which to the student is the same as not posted.
            if e.code == 5 and files is not None:
                raise FetchError(3, f'the course\'s {PAGE_URL} page does not point at a curriculum map this account '
                                    'can open yet') from None
            raise
    choice = pick(files, active, update)
    if choice is None:
        if local is not None:
            reason = 'no_newer_version' if update else 'none_posted'
            record_status(active, local)
            print(json.dumps({'slug': active, 'version': _version(local),
                              'files': _count_files(os.path.join(ROOT, 'atlas', active)),
                              'counts': local.get('counts') or {}, 'fetched': False, 'reason': reason}))
            return 0
        raise FetchError(3, 'no curriculum map is posted in this course yet')
    slug, version, posted_file = choice
    print(f'[posted] {slug} version {version}', file=sys.stderr)
    here = local if slug == active else local_manifest(slug)
    if here is not None:
        reason = skip_reason(here, version, posted_file)
        if reason:
            record_status(slug, here)
            print(json.dumps({'slug': slug, 'version': _version(here),
                              'files': _count_files(os.path.join(ROOT, 'atlas', slug)),
                              'counts': here.get('counts') or {}, 'fetched': False, 'reason': reason}))
            return 0
    if os.path.isdir(os.path.join(ROOT, 'atlas', slug, 'graph', 'staging')):
        raise FetchError(1, 'a curriculum map build is in progress in this folder: finish or finalize it with '
                            '/atlas-build before picking up the posted copy')
    work = tempfile.mkdtemp(prefix='ca-atlas-', dir=env['scratch'])
    try:
        zip_path = download(posted_file, env, work)
        extracted = os.path.join(work, 'map')
        os.mkdir(extracted)
        manifest, count = verify_and_extract(zip_path, extracted, expect_slug=slug, expect_version=version)
        os.remove(zip_path)
        install(extracted, slug)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    record_status(slug, manifest)
    print(f'[done] atlas/{slug}/ now holds version {version}', file=sys.stderr)
    print(json.dumps({'slug': slug, 'version': version, 'files': count,
                      'counts': manifest.get('counts') or {}, 'fetched': True, 'reason': None}))
    return 0


if __name__ == '__main__':
    args = parser.parse_args()
    try:
        sys.exit(main(update=args.update))
    except FetchError as e:
        print(f'atlas-fetch: {e}', file=sys.stderr)
        sys.exit(e.code)
    except OSError as e:
        print(f'atlas-fetch: a local write failed ({e}); the previous map, if any, is unchanged', file=sys.stderr)
        sys.exit(1)
