"""Fetch one released course material by its stable key and return its text; run by Claude, never by users.

    python3 .eduard/tools/read_source.py '<key>' [--scratch '<session scratchpad>'] [--units 14-18]

(`py` or `python` in place of python3 on Windows: the interpreter /course-init recorded in state/auth.json.)
It reads as the person: through the sign-in window, or with an access key from the operating system's
secure storage, whichever this copy uses (canvas_http.py decides, from `mode` in state/auth.json).

The whole of source-reader's fetch in one call, used by source-reader, item-describer, the answering
skills' direct read (docs/answering-guide.md R4) and, with --from-map, /atlas-build's readers:
  1. the key is this year's own, looked up in this year's listing (state/snapshot/current.jsonl), or with
     --from-map in the map's own skeleton (atlas/<slug>/graph/structure.jsonl), the build's source course;
  2. the release gate (answering guide G1, an unlock date that has passed counting as released) and the
     refusals: an outside link, a calendar event, a locate-only document (playbook rule 2a);
  3. one GET per the playbook (a page, an assignment's or quiz's description, an announcement, a file
     downloaded fresh from its id), held in memory and turned into text by extract.py beside this file;
  4. one JSON object on stdout:
       {"key", "read": true, "title", "type", "url", "extract": <extract.py's result>}
       {"key", "read": false, "error": "<plain reason>"}
     When the material has no text to extract (an image, a scanned PDF), extract's status is
     needs_read_tool and the bytes are written once, to "read_tool_file" in the scratch folder, for the
     model's file reader; whoever reads it deletes it at once.

The Canvas address and course come from state/auth.json, written by /course-init; CANVAS_BASE_URL and
CANVAS_COURSE_ID in the environment override it (a maintainer's testing hook, never a user-facing step).
With --from-map the course is the map's source_course_id, from atlas/<slug>/manifest.json.
Exit 0 with the JSON (read true or false), 2 on a usage or configuration error.

Gotchas:
- GET only, by construction: every request goes through canvas_http.py beside this file, which builds
  nothing but GETs, and _vet() lets through only the four reads above and Canvas's own file-download
  address. An access key goes as an unredirected header to the course's Canvas address only, so a
  download Canvas redirects to its storage host never carries it; through the sign-in window nothing
  is carried at all, the browser reads as the person signed in.
- Nothing fetched is written except the read_tool_file, and only inside --scratch, which must be outside
  the repo. The one other write is a timestamp with no content, state/reconcile/started/<hash>, the
  start of a read that reconcile.py attach turns into a measured read time. Printed messages name paths, never query strings: a download url carries an access verifier.
- A file whose download turns out to be a web page (an expired link, a sign-in page) is refused,
  never read as if it were the material.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.parse

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT = 90


def _load(name: str):
    """A sibling tool as a module, without leaving a __pycache__ folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


extract = _load('extract')
resolve = _load('resolve')
canvas_http = _load('canvas_http')
_connection = canvas_http.connection


class Refused(Exception):
    """The read does not happen; the message is the plain reason returned to the caller."""


# The reads this tool makes, and nothing else (playbook rules 2a and 7a): no listing, no
# submissions, no discussions beyond the announcements endpoint, no quiz questions.
_ALLOWED = [re.compile(p) for p in (
    r'/api/v1/courses/\d+/(?:pages|assignments|quizzes|files)/\d+',
    r'/api/v1/announcements',
    r'(?:/courses/\d+)?/files/\d+/download',
)]


def _vet(url: str, base: str) -> None:
    """The four reads above, on the course's Canvas address. A download address Canvas's own file record
    names may sit on another host (its storage); canvas_http fetches that one bare, and nothing else."""
    parts = urllib.parse.urlsplit(url)
    if not canvas_http.on_base(url, base):
        if parts.scheme != 'https':
            raise Refused('the download address is not https')
        return
    if not any(p.fullmatch(parts.path) for p in _ALLOWED):
        raise PermissionError(f'refusing {parts.path}: not one of the reads this tool makes')
    if parts.path == '/api/v1/announcements' and 'context_codes' not in parts.query:
        raise PermissionError('refusing an announcements read without its course')


def _get(url: str, base: str, token: str, limit: int | None = None) -> tuple[bytes, str]:
    """(body, content type) of one GET through canvas_http, retried per the playbook's backoff; a
    refusal or an outage becomes the plain reason the caller returns. Outages are not retried: this
    read runs inside a student's question."""
    _vet(url, base)
    where = canvas_http.where(url)
    try:
        body, headers = canvas_http.get_bytes(url, base=base, token=token, limit=limit, timeout=TIMEOUT)
        return body, headers.get('Content-Type') or ''
    except urllib.error.HTTPError as e:
        if e.throttled:
            raise Refused(f'Canvas was busy for {where} after {canvas_http.ATTEMPTS} attempts') from None
        if canvas_http.dead_key(e):
            raise Refused(f'the Canvas connection was refused: {canvas_http.reconnect()}') from None
        if e.code in (401, 403):
            raise Refused('Canvas would not open it for this account') from None
        if e.code == 404:
            raise Refused('Canvas says it no longer exists') from None
        raise Refused(f'Canvas answered {e.code} for {where}') from None
    except canvas_http.NETWORK_ERRORS as e:
        raise Refused(f'Canvas could not be reached ({type(e).__name__})') from None


def _json(url: str, base: str, token: str):
    body, _ = _get(url, base, token)
    try:
        return json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise Refused('Canvas sent something other than JSON (a sign-in or maintenance page?)') from None


def _jsonl(path: str) -> list[dict]:
    with open(path, encoding='utf-8') as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _atlas() -> str | None:
    try:
        return resolve._active_atlas()
    except SystemExit:
        return None


def _map_row(key: str, atlas: str | None, row: dict | None = None) -> dict:
    """The map's row for a key. For one of this year's listing rows it is the map item the ledger says
    it is (a renamed roster is still a roster: the locate-only flag must follow it), else the same key."""
    if not atlas:
        return {}
    try:
        if row is not None:
            mine = resolve.reconcile.item_id(row)
            key = next((r.get('map_key') for r in resolve.reconcile.read_jsonl(resolve.reconcile.STATE / 'ledger.jsonl')
                        if r.get('id') == mine and r.get('map_key')), key)
        return next((r for r in _jsonl(os.path.join(ROOT, 'atlas', atlas, 'graph', 'structure.jsonl'))
                     if r.get('key') == key), {})
    except (OSError, ValueError):
        return {}


def find(key: str, from_map: bool) -> tuple[dict, str]:
    """(the row to fetch from, its course), after the release gate and the refusals."""
    atlas = _atlas()
    if from_map:
        row = struct = _map_row(key, atlas)
        if not row:
            raise Refused('key not in the curriculum map')
        try:
            with open(os.path.join(ROOT, 'atlas', atlas, 'manifest.json'), encoding='utf-8') as fh:
                course = str(json.load(fh).get('source_course_id') or '')
        except (OSError, ValueError):
            course = ''
        if not course:
            raise Refused('the map names no source course (manifest.json source_course_id)')
        if row.get('week') is None:
            raise Refused('not released in the course the map was built from')
    else:
        try:
            row = next((r for r in _jsonl(os.path.join(ROOT, 'state', 'snapshot', 'current.jsonl'))
                        if r.get('key') == key), None)
        except (OSError, ValueError):
            row = None
        if row is None:
            raise Refused('key not in snapshot')
        course = _connection()[1]
        struct = _map_row(key, atlas, row)
        # the release gate: released, or an unlock time that has passed since the look; nothing else is read
        if not resolve.reconcile.released(row):
            raise Refused('not released')
    typ = row.get('type')
    if typ == 'external_url':
        raise Refused('outside link')
    if typ not in ('page', 'assignment', 'quiz', 'file', 'discussion_announcement'):
        raise Refused('not a material I can open')
    if resolve.is_locate_only(typ, row.get('title'), struct.get('title'), struct_row=struct):
        raise Refused('locate-only')
    if not str(row.get('canvas_id') or '').isdigit():
        raise Refused('no Canvas id to fetch it by')
    return row, course


def fetch(row: dict, course: str, base: str, token: str, units, max_chars: int, scratch: str) -> dict:
    """The extract of one material, per the playbook's endpoint surface."""
    typ, cid = row['type'], row['canvas_id']
    api = f'{base}/api/v1'
    if typ in ('page', 'assignment', 'quiz'):
        plural = {'page': 'pages', 'assignment': 'assignments', 'quiz': 'quizzes'}[typ]
        record = _json(f'{api}/courses/{course}/{plural}/{cid}', base, token)
        if typ == 'page' and record.get('locked_for_user'):
            raise Refused('not released')
        # a quiz is read for its description only; its questions are never fetched (playbook 7a)
        markup = record.get('body' if typ == 'page' else 'description') or ''
        return extract.extract(markup.encode('utf-8'), kind='html', units=units, max_chars=max_chars)
    if typ == 'discussion_announcement':
        day = resolve.ts(row.get('released_at'))
        if not day:
            raise Refused('no posting date to find the announcement by')
        query = urllib.parse.urlencode({'context_codes[]': f'course_{course}',
                                        'start_date': day.date().isoformat(),
                                        'end_date': (day + datetime.timedelta(days=1)).date().isoformat()})
        found = next((a for a in _json(f'{api}/announcements?{query}', base, token) or []
                      if str(a.get('id')) == str(cid)), None)
        if not found:
            raise Refused('Canvas no longer lists that announcement')
        return extract.extract((found.get('message') or '').encode('utf-8'), kind='html', units=units,
                               max_chars=max_chars)
    record = _json(f'{api}/courses/{course}/files/{cid}', base, token)
    if record.get('locked_for_user') or record.get('hidden_for_user'):
        raise Refused('not released')
    name = record.get('display_name') or record.get('filename') or row.get('title') or ''
    if (record.get('size') or 0) > extract.MAX_INPUT:
        raise Refused('too large to read safely')
    link = record.get('url')
    if not link:
        raise Refused('Canvas gave no download address for it')
    data, ctype = _get(link, base, token, limit=extract.MAX_INPUT)
    if len(data) > extract.MAX_INPUT:
        raise Refused('too large to read safely')
    named = extract.kind_for(name, record.get('content-type'))
    if extract.sniff(data) == 'html' and named != 'html':
        raise Refused('the download came back as a web page, not the file (an expired link or a sign-in page)')
    result = extract.extract(data, name=name, mime=record.get('content-type') or ctype, units=units,
                             max_chars=max_chars)
    if result['status'] == 'needs_read_tool':
        result['read_tool_file'] = _hand_over(data, row['key'], result['kind'], name, scratch)
    return result


_IMAGE_EXT = ((b'\x89PNG', '.png'), (b'\xff\xd8\xff', '.jpg'), (b'GIF8', '.gif'))


def _hand_over(data: bytes, key: str, kind: str, name: str, scratch: str) -> str:
    """The one write: the bytes the model's file reader must look at, in the scratchpad only. The
    extension is what the file reader goes by, so it comes from the bytes where they declare one."""
    ext = '.pdf' if kind == 'pdf' else next((e for magic, e in _IMAGE_EXT if data.startswith(magic)),
                                            os.path.splitext(name.lower())[1])
    ext = ext if re.fullmatch(r'\.[a-z0-9]{1,5}', ext or '') else '.bin'
    path = os.path.join(scratch, f'ca-{re.sub(r"[^a-z0-9-]", "-", key.lower())[:120]}{ext}')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as fh:
        fh.write(data)
    return path


def _scratch_dir(path: str | None) -> str:
    """--scratch, else CA_SCRATCH, else the system's per-user temporary folder; never inside the repo."""
    return canvas_http.scratch_dir(path)


parser = argparse.ArgumentParser(description='Read one released course material by its stable key (JSON on stdout).')
parser.add_argument('key', help='the stable key, exactly as the resolver or the snapshot gives it')
parser.add_argument('--scratch', help='the session scratchpad when the program gives one; default: the system temporary folder')
parser.add_argument('--units', help='pages, slides or sections, e.g. 14-18 (default: from the start, up to --max-chars)')
parser.add_argument('--max-chars', type=int, default=extract.DEFAULT_MAX_CHARS)
parser.add_argument('--from-map', action='store_true',
                    help="/atlas-build only: the key from the map's skeleton, read from the map's source course")


def main(key: str, scratch: str, units: str | None, max_chars: int, from_map: bool) -> int:
    try:
        scratch = _scratch_dir(scratch)
        rng = extract.parse_units(units)
    except ValueError as e:
        print(f'read_source: {e}', file=sys.stderr)
        return 2
    base, _ = _connection()
    token = canvas_http.credential()
    if not base:
        print('read_source: no Canvas address is saved on this copy (state/auth.json): run /course-init', file=sys.stderr)
        return 2
    if not token:
        print('read_source: this copy is not connected to Canvas yet: run /course-init', file=sys.stderr)
        return 2
    try:
        row, course = find(key, from_map)
        if not course:
            raise Refused('no course is connected on this copy: run /course-init')
        if not from_map:
            resolve.reconcile.mark_started(key)   # the read's start, for the reading budget's measured times
        result = fetch(row, course, base, token, rng, max_chars, scratch)
    except (Refused, PermissionError) as e:
        print(json.dumps({'key': key, 'read': False, 'error': str(e)}))
        return 0
    if result['status'] in ('not_readable', 'failed'):
        # nothing to read in it (a video, an empty page, a damaged file): the caller's read: false
        print(json.dumps({'key': key, 'read': False, 'error': result.get('reason') or result['status'],
                          'title': row.get('title'), 'type': row.get('type'), 'url': row.get('url')}))
        return 0
    out = {'key': key, 'read': True, 'title': row.get('title'), 'type': row.get('type'), 'url': row.get('url'),
           'extract': {k: v for k, v in result.items() if k != 'read_tool_file'}}
    if result.get('read_tool_file'):
        out['read_tool_file'] = result['read_tool_file']
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    args = parser.parse_args()
    sys.exit(main(key=args.key, scratch=args.scratch, units=args.units, max_chars=args.max_chars,
                  from_map=args.from_map))
