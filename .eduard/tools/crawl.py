"""Crawl one Canvas course into the skeleton of an atlas for /atlas-build; run by Claude, never by users.

    CANVAS_TOKEN="$(security find-generic-password -a eduard -s canvas-token -w)" \\
      python3 .eduard/tools/crawl.py --slug <slug> --source-run 2025 [--course <id>]

Four steps, each skipped when its artifact already exists, so a killed run resumes where it stopped:
  1. crawl    graph/structure.jsonl, plus staging/crawl.json (the step's marker, written last) and
              staging/structure-diff.json when a previous structure.jsonl was replaced
  2. extract  staging/text/<key>.txt, staging/extract-report.json (resumes from extract-progress.jsonl);
              the text comes from .eduard/tools/extract.py, the extractor the answering side shares
  3. shells   staging/shells-wNN.md, staging/shells.json
  4. batches  staging/batch-<id>.txt (one key per line), staging/batches.json
The Canvas address and the default course come from state/auth.json, written by /course-init;
CANVAS_BASE_URL and CANVAS_COURSE_ID in the environment override it (a maintainer's testing hook, never a
user-facing step), and --course overrides both for the course. All paths are under atlas/<slug>/. --metadata-only stops after step 1.
Every step needs only the stdlib: extract.py reads PDFs through PDFKit, pdftotext or pypdf, whichever
this machine has (none means the readers look at the pages themselves), and Office documents through zipfile.
stdout: one scope-summary JSON object. stderr: progress. Exit 0 done, 1 Canvas refused or unreachable
(progress kept), 2 usage, configuration or a staging folder holding another run's crawl.

Gotchas:
- GET only by construction: every request goes through .eduard/tools/canvas_http.py, which builds
  nothing but GET requests; _vet() lets through only the reads a build makes (_ALLOWED_PATHS,
  _ALLOWED_INCLUDES, file downloads, the base URL's host) and refuses everything else before sending
  (docs/canvas-playbook.md rules 2a, 5, 7a).
- The token travels as an unredirected header, so a file download that Canvas redirects to its storage
  host never carries it there (playbook gotcha 4). Printed messages name paths, never query strings,
  because file download urls carry an access verifier.
- slug, key_for, resolve_collisions, the track rule and the locate-only rule come from
  .eduard/tools/keys.py, the one copy, which .eduard/tools/sync.py (it also rebuilds module links,
  the external_url rows, with the same identity rule) and the resolver load too. Keys must match
  exactly or every sync misfiles the course; --selftest-keys re-derives the local atlas's keys offline.
- Fetched course text lands only in staging/text/, which /atlas-build deletes at finalize. Binaries
  are read in memory and never touch disk (extract.py hands them to its engines on standard input).
  Nothing fetched is ever printed. Staged text carries each unit under its label ("[slide 14]",
  "[page 3]"), so the readers can point inside a material.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import datetime
import glob
import hashlib
import http.client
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


def _load(name: str):
    """A sibling tool as a module: extract.py (the one text extractor, so a material
    reads the same at build time and at answer time), canvas_http.py (the one Canvas GET layer) and
    keys.py (the one identity rule). Loaded by path, without leaving a __pycache__ folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        f'ca_{name}', os.path.join(os.path.dirname(os.path.abspath(__file__)), f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXTRACTOR = _load('extract')
canvas_http = _load('canvas_http')
keys = _load('keys')
html_to_text = EXTRACTOR.html_to_text


BASE, CONNECTED_COURSE = canvas_http.connection()
TOKEN = canvas_http.token()
NOW = datetime.datetime.now(datetime.timezone.utc)

RETRY_AFTER_CAP = 300           # honour Retry-After, but a misbehaving proxy must not stall a build for hours
DOWNLOAD_CAP = 60 * 1024 * 1024
WORKERS = 4                     # parallel reads; the 429 backoff absorbs Canvas's rate limit
TIMEOUT = 90
BATCH_TARGET, BATCH_MAX = 70_000, 80_000
NO_TEXT_WEIGHT = {'image': 6000}    # what an item the reader must open itself costs a batch
NO_TEXT_DEFAULT = 1500
READ_TYPES = ('page', 'file', 'assignment', 'external_url')
CONTENT_TYPES = ('page', 'file', 'assignment', 'quiz', 'external_url')

# docs/canvas-playbook.md rules 2a and 7a, enforced before a request leaves the machine. An allowlist of
# exactly the reads a build makes, because no list of forbidden paths can name every student surface
# Canvas has: a new read fails loudly here until it is added on purpose, after checking it against the
# playbook. Paths are below /api/v1; announcements are the bare listing with only_announcements=true.
_ALLOWED_PATHS = [re.compile(p) for p in (
    r'/courses/\d+',
    r'/courses/\d+/(?:tabs|folders|files|pages|assignments|quizzes|modules)',
    r'/courses/\d+/(?:pages|assignments)/\d+',
    r'/courses/\d+/modules/\d+/items',
    r'/folders/\d+/files',
    r'/calendar_events',
)]
_ANNOUNCEMENTS_PATH = re.compile(r'/courses/\d+/discussion_topics')
_ALLOWED_INCLUDES = {'term', 'syllabus_body', 'submission_types', 'rubric', 'items', 'content_details'}
_DOWNLOAD_PATH = re.compile(r'(?:/courses/\d+)?/files/\d+/download')

# Files of student personal data are recorded by existence and purpose only (playbook rule 2a,
# locate-only): never downloaded, never described. The title rule is keys.LOCATE_ONLY_RE, which the
# resolver applies at answer time to rows written before the flag existed.
LOCATE_ONLY_RE = keys.LOCATE_ONLY_RE

_REPORT = {'warnings': [], 'truncated': []}


# ---- stable keys and tracks: keys.py, the one copy ----
# sync.py self-tests the same functions against the structure.jsonl this file writes and refuses to
# sync on drift, so a change to keys.py lands with a rebuild, never alone.
slug, key_for, resolve_collisions, track_for = keys.slug, keys.key_for, keys.resolve_collisions, keys.track_for
# sync.py leaves the companion's own delivery files out of the course; so must the crawl, or a staged
# source course would describe its own atlas zip and the two tools would disagree on the item set.
ATLAS_ZIP_RE = keys.ATLAS_ZIP_RE


# ---- time ----

ts, _latest, _earliest = keys.ts, keys.latest, keys.earliest


def course_start(course: dict) -> tuple[datetime.datetime | None, str | None]:
    """The same fallback chain as sync.py, so the map's weeks and this year's weeks count alike."""
    start = ts(course.get('start_at'))
    if start:
        return start, 'course'
    start = ts((course.get('term') or {}).get('start_at'))
    if start:
        return start, 'term'
    # some instances embed the dates in the course name: "... - 08/10/2026 - 11/06/2026"
    m = re.search(r'(\d{2})/(\d{2})/(\d{4})', course.get('name') or '')
    if m:
        mo, dy, yr = map(int, m.groups())
        return datetime.datetime(yr, mo, dy, tzinfo=datetime.timezone.utc), 'name'
    return None, None


def week_of(dt: datetime.datetime | None, start: datetime.datetime | None) -> int | None:
    """Week 1 is the course's first seven days, 0 is anything earlier: sync.py's arithmetic exactly."""
    if not dt or not start:
        return None
    return (dt - start).days // 7 + 1 if dt >= start else 0


def resolve_release(*, hidden: bool, locked: bool, unlock_at: str | None,
                    fallback: str | None) -> str | None:
    """Release timestamp by the playbook's gate order (gotcha 3); None means never released."""
    if hidden:
        return None
    if locked:
        # Unpublished content never opens on its own. A future unlock date means the course is being
        # staged ahead (a "staged" build source), so that date is the release; a past one on an item
        # still unpublished means students never saw it.
        return unlock_at if unlock_at and ts(unlock_at) > NOW else None
    # lock_at only ever ends availability, so it cannot date a release: the created date stands.
    return unlock_at or fallback


# ---- the network: one GET, vetted, retried ----

class CanvasError(Exception):
    """Canvas refused or failed a request. The message is safe to print: a path, never a query."""

    def __init__(self, message: str, status: int | None = None, auth: bool = False):
        super().__init__(message)
        self.status = status    # None: unreachable after every retry
        self.auth = auth        # the token itself was rejected


def _vet(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    base = urllib.parse.urlsplit(BASE)
    if (parts.scheme, parts.netloc) != (base.scheme, base.netloc):
        raise PermissionError(f'refusing a request to {parts.netloc}: the token only ever goes to '
                              f'{base.netloc} (docs/canvas-playbook.md rule 5)')
    if _DOWNLOAD_PATH.fullmatch(parts.path):
        return
    if not parts.path.startswith('/api/v1/'):
        raise PermissionError(f'refusing {parts.path}: the build reads only the API and file downloads')
    api = parts.path.removeprefix('/api/v1')
    query = urllib.parse.parse_qs(parts.query)
    if not (any(p.fullmatch(api) for p in _ALLOWED_PATHS)
            or (_ANNOUNCEMENTS_PATH.fullmatch(api) and query.get('only_announcements') == ['true'])):
        raise PermissionError(f'refusing {parts.path}: not one of the reads a build makes (crawl.py '
                              f'_ALLOWED_PATHS; docs/canvas-playbook.md rules 2a and 7a)')
    extra = set(query.get('include[]', []) + query.get('include', [])) - _ALLOWED_INCLUDES
    if extra:
        raise PermissionError(f'refusing {parts.path}: include {sorted(extra)} is outside what a build '
                              f'may read (docs/canvas-playbook.md rules 2a and 7a)')


def _canvas_error(e: Exception, where: str) -> CanvasError:
    """canvas_http's failure as this file's CanvasError. A throttle that outlasted the retries, an outage
    and a non-JSON answer carry no status: every later request would fail the same way, so they stop
    the crawl; a plain refusal carries its status, and whether the token itself was rejected."""
    if isinstance(e, urllib.error.HTTPError):
        if e.throttled:
            return CanvasError(f'Canvas answered {e.code} for {where} after {canvas_http.ATTEMPTS} attempts')
        return CanvasError(f'Canvas answered {e.code} for {where}', status=e.code, auth=canvas_http.dead_key(e))
    if isinstance(e, canvas_http.NotJson):
        return CanvasError(str(e))
    return CanvasError(f'Canvas unreachable ({type(e).__name__}: {canvas_http.reason(e)}) for {where} '
                       f'after {canvas_http.ATTEMPTS} attempts')


_FAILURES = (urllib.error.HTTPError, canvas_http.NotJson) + canvas_http.NETWORK_ERRORS


def _get(url: str, limit: int | None = None) -> tuple[bytes, http.client.HTTPMessage]:
    """One vetted GET through canvas_http, which retries throttles and, for a build, outages too (with
    WORKERS reading in parallel, a dropped connection would otherwise lose an item). `limit` stops
    reading a download one byte past that size."""
    _vet(url)
    try:
        return canvas_http.get_bytes(url, base=BASE, token=TOKEN, limit=limit, timeout=TIMEOUT,
                                     retry_network=True, retry_cap=RETRY_AFTER_CAP)
    except _FAILURES as e:
        raise _canvas_error(e, canvas_http.where(url)) from None


def _api(path: str, params: dict | None = None) -> str:
    return canvas_http.api_url(BASE, path, params)


def _json(url: str) -> tuple[object, http.client.HTTPMessage]:
    body, headers = _get(url)
    try:
        text = body.decode('utf-8')
        return json.loads(text[9:] if text.startswith('while(1);') else text), headers
    except ValueError:
        raise CanvasError(f'Canvas sent something other than JSON for {canvas_http.where(url)}') from None


def listing(path: str, params: dict | None = None) -> list[dict]:
    """Every page of one listing (per_page=100, Link rel=next, 50-page cap reported).

    A refusal of the listing itself degrades to what was read so far and is reported; a rejected token
    or an unreachable Canvas raises, because every later listing would fail the same way."""
    url = _api(path, {**(params or {}), 'per_page': canvas_http.PER_PAGE})
    _vet(url)
    out: list[dict] = []
    try:
        for data, _ in canvas_http.pages(url, base=BASE, token=TOKEN, timeout=TIMEOUT,
                                         retry_network=True, retry_cap=RETRY_AFTER_CAP):
            out.extend(data if isinstance(data, list) else [data])
    except canvas_http.PageCap:
        _REPORT['truncated'].append(path)
        _say(f'[warn] {path}: stopped at the {canvas_http.MAX_PAGES}-page cap; the listing is incomplete')
    except canvas_http.OffBase as e:
        raise PermissionError(f'refusing a request to {e.netloc}: the token only ever goes to '
                              f'{urllib.parse.urlsplit(BASE).netloc} (docs/canvas-playbook.md rule 5)') from None
    except _FAILURES as e:
        err = _canvas_error(e, path)
        if err.auth or err.status is None:
            raise err from None
        _REPORT['warnings'].append(f'{path}: Canvas answered {err.status}; left out of the crawl')
        _say(f'[warn] {path}: Canvas answered {err.status}; carrying on without it')
    return out


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# ---- step 1: crawl ----

def _item(typ: str, title: str, canvas_id, source_run: str, *, url: str | None, published: bool,
          hidden: bool, locked: bool, unlock_at: str | None, lock_at: str | None, fallback: str | None,
          due_at: str | None = None, container_key: str | None = None, mime_type: str | None = None,
          size: int | None = None, folder_path: str | None = None, updated_at: str | None = None,
          **extras) -> dict:
    title = (title or '').strip()
    row = {'kind': 'item', 'key': key_for(typ, title), 'canvas_id': canvas_id, 'type': typ,
           'title': title, 'container_key': container_key, 'released_at': None, 'week': None,
           'published': published, 'due_at': due_at, 'unlock_at': unlock_at, 'lock_at': lock_at,
           'hidden': hidden, 'url': url, 'mime_type': mime_type, 'size': size,
           'track': track_for(title, folder_path), 'module_keys': [], 'updated_at': updated_at,
           **extras, 'source_run': source_run,
           '_locked': locked, '_fallback': fallback, '_module_unlocks': [], '_open_modules': []}
    if typ in ('file', 'page') and LOCATE_ONLY_RE.search(slug(title)):
        row['locate_only'] = True
    return row


# keys.folder_states: what each folder passes down to its files; sync.py gates a file by the same call.
_folder_states = keys.folder_states


def file_kind(mime: str | None, name: str) -> str:
    """extract.py's kind for a file (pdf, pptx, docx, image, video...), the one table both sides use."""
    return EXTRACTOR.kind_for(name, mime)


def detect_backbone(items: list[dict], n_folders: int, tabs: list[str] | None) -> tuple[str, dict]:
    """How the teaching team actually uses Canvas, judged over what students were shown."""
    content = [r for r in items if r['type'] in CONTENT_TYPES and r['week'] is not None]
    if not content:
        return 'time_only', {'content_items': 0}
    n = len(content)
    in_modules = sum(1 for r in content if r['module_keys']) / n
    files = sum(1 for r in content if r['type'] == 'file') / n
    pages = sum(1 for r in content if r['type'] == 'page') / n
    evidence = {'content_items': n, 'in_modules': round(in_modules, 2), 'files': round(files, 2),
                'pages': round(pages, 2), 'folders': n_folders}
    if in_modules >= 0.6 and (tabs is None or 'modules' in tabs):
        return 'modules', evidence
    if files >= 0.5 and n_folders >= 5:
        return 'files_tree', evidence
    if pages >= 0.3:
        return 'pages_wiki', evidence
    if in_modules >= 0.25 or (files >= 0.2 and pages >= 0.2):
        return 'mixed', evidence
    return 'time_only', evidence


def crawl(course_id: str, source_run: str) -> tuple[list[dict], dict[str, dict], dict]:
    """Every content object, deduplicated to its underlying Canvas object, keyed and dated.

    Returns (structure rows, fetch refs by key for step 2, facts for the summary)."""
    course, _ = _json(_api(f'/courses/{course_id}', {'include[]': ['term']}))
    start, basis = course_start(course)
    _say(f'[crawl] course start {start.date() if start else "unknown"} (from {basis or "nothing"})')
    tabs = sorted(t['id'] for t in listing(f'/courses/{course_id}/tabs') if t.get('id')
                  and not t.get('hidden') and t.get('visibility') in ('public', 'members')) or None

    folders = {f['id']: f for f in listing(f'/courses/{course_id}/folders')}
    excluded = {fid for fid, f in folders.items()
                if (f.get('full_name') or '').split('/')[1:2] == ['eduard']}
    for fid in excluded:
        folders.pop(fid)
    folder_rows = [{'kind': 'container', 'container_type': 'folder',
                    'key': key_for('folder', f.get('full_name') or f.get('name') or ''),
                    'canvas_id': fid, 'title': f.get('full_name') or f.get('name') or '',
                    'position': f.get('position'), 'parent_key': None,
                    'items_count': f.get('files_count')} for fid, f in folders.items()]
    resolve_collisions(folder_rows)
    folder_key = {r['canvas_id']: r['key'] for r in folder_rows}
    for r in folder_rows:
        r['parent_key'] = folder_key.get(folders[r['canvas_id']].get('parent_folder_id'))
    states = _folder_states(folders)
    _say(f'[crawl] folders {len(folders)}')

    files = {f['id']: f for f in listing(f'/courses/{course_id}/files')}
    attached = collections.Counter(f.get('folder_id') for f in files.values())
    walked = 0
    for fid, f in folders.items():
        # the flat listing is the fast path; a folder holding more files than it returned is walked
        # directly, the folder-tree counterpart of the module-items fallback
        if (f.get('files_count') or 0) > attached[fid]:
            walked += 1
            for extra in listing(f'/folders/{fid}/files'):
                files.setdefault(extra['id'], extra)
    _say(f'[crawl] files {len(files)} ({walked} folders walked directly)')

    items: list[dict] = []
    fetch_ref: dict[int, dict] = {}     # id(row) -> what step 2 needs to read it
    by_object: dict[tuple[str, object], dict] = {}

    for p in listing(f'/courses/{course_id}/pages'):
        if p.get('url') == 'eduard':
            continue   # the companion's own pointer page (written by /atlas-publish) is not course material
        row = _item('page', p.get('title'), p.get('page_id'), source_run, url=p.get('html_url'),
                    published=bool(p.get('published')),
                    hidden=bool(p.get('hide_from_students')),
                    locked=not p.get('published') or bool(p.get('locked_for_user')),
                    unlock_at=p.get('publish_at'), lock_at=None, fallback=p.get('created_at'),
                    updated_at=p.get('updated_at'))
        items.append(row)
        fetch_ref[id(row)] = {'kind': 'page', 'id': p.get('page_id')}
        by_object[('Page', p.get('page_id'))] = row
        by_object[('PageUrl', p.get('url'))] = row

    for f in files.values():
        names = [n for n in (f.get('display_name'), f.get('filename')) if n]
        if f.get('folder_id') in excluded or any(ATLAS_ZIP_RE.fullmatch(n) for n in names):
            continue
        state = states.get(f.get('folder_id'), {})
        mime = f.get('content-type')
        title = f.get('display_name') or f.get('filename') or ''
        row = _item('file', title, f.get('id'), source_run,
                    url=f'{BASE}/courses/{course_id}/files/{f.get("id")}',
                    published=not (f.get('locked') or state.get('locked')),
                    hidden=bool(f.get('hidden') or f.get('hidden_for_user') or state.get('hidden')),
                    locked=bool(f.get('locked') or f.get('locked_for_user') or state.get('locked')),
                    unlock_at=_latest(f.get('unlock_at'), state.get('unlock_at')),
                    lock_at=_earliest(f.get('lock_at'), state.get('lock_at')),
                    fallback=f.get('created_at'), container_key=folder_key.get(f.get('folder_id')),
                    mime_type=mime, size=f.get('size'),
                    folder_path=(folders.get(f.get('folder_id')) or {}).get('full_name'),
                    updated_at=f.get('updated_at'), filename=f.get('filename'))
        items.append(row)
        fetch_ref[id(row)] = {'kind': 'file', 'url': f.get('url'), 'size': f.get('size'),
                              'file_kind': file_kind(mime, f.get('filename') or title)}
        by_object[('File', f.get('id'))] = row

    quiz_created: dict[int, str] = {}   # a classic quiz has no created_at; its assignment twin does
    quiz_of_assignment: dict[int, int] = {}
    for a in listing(f'/courses/{course_id}/assignments',
                     {'include[]': ['submission_types', 'rubric']}):
        if a.get('is_quiz_assignment'):
            # the quiz row is the object students open; a second row would sit "missing" in every
            # sync, since sync.py skips quiz assignments too
            if a.get('quiz_id'):
                quiz_created[a['quiz_id']] = a.get('created_at')
                quiz_of_assignment[a['id']] = a['quiz_id']
            continue
        text_len = len(html_to_text(a.get('description') or ''))
        row = _item('assignment', a.get('name'), a.get('id'), source_run, url=a.get('html_url'),
                    published=bool(a.get('published')), hidden=False,
                    locked=not a.get('published'), unlock_at=a.get('unlock_at'),
                    lock_at=a.get('lock_at'), fallback=a.get('created_at'), due_at=a.get('due_at'),
                    updated_at=a.get('updated_at'), points=a.get('points_possible'),
                    submission_types=a.get('submission_types') or [],
                    # under 40 characters of instructions ("see attached") there is nothing to describe
                    has_description=text_len >= 40, has_rubric=bool(a.get('rubric')))
        items.append(row)
        fetch_ref[id(row)] = {'kind': 'assignment', 'id': a.get('id')}
        by_object[('Assignment', a.get('id'))] = row

    for q in listing(f'/courses/{course_id}/quizzes'):
        dates = q.get('all_dates') or []
        row = _item('quiz', q.get('title'), q.get('id'), source_run, url=q.get('html_url'),
                    published=bool(q.get('published')), hidden=False,
                    locked=not q.get('published'),
                    unlock_at=q.get('unlock_at') or _earliest(*(d.get('unlock_at') for d in dates)),
                    lock_at=q.get('lock_at'), fallback=quiz_created.get(q.get('id')),
                    due_at=q.get('due_at') or _earliest(*(d.get('due_at') for d in dates)),
                    points=q.get('points_possible'), question_count=q.get('question_count'),
                    time_limit=q.get('time_limit'), quiz_type=q.get('quiz_type'))
        items.append(row)
        by_object[('Quiz', q.get('id'))] = row

    # the playbook's one permitted discussion surface; bodies and authors are never kept
    for d in listing(f'/courses/{course_id}/discussion_topics', {'only_announcements': 'true'}):
        items.append(_item('discussion_announcement', d.get('title'), d.get('id'), source_run,
                           url=d.get('html_url'), published=d.get('published') is not False,
                           hidden=False, locked=d.get('published') is False,
                           unlock_at=d.get('delayed_post_at'), lock_at=None,
                           fallback=d.get('posted_at')))

    # sync.py's window, anchored on this offering's start, so both tools see the same events
    anchor = start or NOW
    window = {'type': 'event', 'context_codes[]': f'course_{course_id}',
              'start_date': (anchor - datetime.timedelta(days=60)).date().isoformat(),
              'end_date': (anchor + datetime.timedelta(days=365)).date().isoformat()}
    for e in listing('/calendar_events', window):
        if e.get('workflow_state') == 'deleted':
            continue
        # an event is dated by when it happens, as sync.py dates it, not by when it was entered
        items.append(_item('calendar_event', e.get('title'), e.get('id'), source_run,
                           url=e.get('html_url'), published=True, hidden=False, locked=False,
                           unlock_at=None, lock_at=None, fallback=e.get('start_at'),
                           start_at=e.get('start_at'), end_at=e.get('end_at'),
                           location=e.get('location_name') or None))

    modules = sorted(listing(f'/courses/{course_id}/modules', {'include[]': ['items', 'content_details']}),
                     key=lambda m: m.get('position') or 0)
    module_rows = [{'kind': 'container', 'container_type': 'module', 'key': key_for('module', m.get('name') or ''),
                    'canvas_id': m.get('id'), 'title': (m.get('name') or '').strip(),
                    'position': m.get('position'), 'parent_key': None, 'items_count': m.get('items_count'),
                    'unlock_at': m.get('unlock_at'), 'published': m.get('published')} for m in modules]
    resolve_collisions(module_rows)
    skipped = collections.Counter()
    fallbacks = 0
    externals: dict[tuple, dict] = {}
    for m, mrow in zip(modules, module_rows):
        entries = m.get('items')
        if entries is None or (m.get('items_count') or 0) > len(entries):
            fallbacks += 1     # gotcha 1: large modules silently drop their embedded items
            entries = listing(f'/courses/{course_id}/modules/{m.get("id")}/items',
                              {'include[]': ['content_details']})
        for it in entries:
            kind = it.get('type')
            if kind == 'SubHeader':
                skipped['subheaders'] += 1
                continue
            if kind == 'Discussion':
                skipped['discussions'] += 1     # student-authored surface: never recorded (rule 2a)
                continue
            if kind in ('ExternalUrl', 'ExternalTool'):
                # .eduard/tools/sync.py rebuilds these rows from this year's modules with this same
                # identity and first-occurrence id, so change the two together
                ident = (kind, slug(it.get('title') or ''), it.get('external_url') or it.get('content_id'))
                row = externals.get(ident)
                if row is None:
                    row = _item('external_url', it.get('title'), it.get('id'), source_run,
                                url=it.get('html_url'), published=it.get('published') is not False,
                                hidden=False, locked=it.get('published') is False, unlock_at=None,
                                lock_at=None, fallback=None, container_key=mrow['key'],
                                link_kind='tool' if kind == 'ExternalTool' else 'url',
                                link_host=urllib.parse.urlsplit(it.get('external_url') or '').netloc or None)
                    externals[ident] = row
                    items.append(row)
            else:
                cid = it.get('content_id')
                if kind == 'Assignment' and cid in quiz_of_assignment:
                    kind, cid = 'Quiz', quiz_of_assignment[cid]
                row = by_object.get(('PageUrl', it.get('page_url'))) if kind == 'Page' else None
                row = row or by_object.get((kind, cid))
                if row is None:
                    skipped['unresolved'] += 1
                    continue
            if mrow['key'] not in row['module_keys']:
                row['module_keys'].append(mrow['key'])
            # a module's schedule gates everything in it, but only while module and item are published
            # (sync.py's MODULE_OPENS applies the same rule; change them together)
            if m.get('published') is not False and it.get('published') is not False:
                row['_open_modules'].append(mrow['key'])
                if m.get('unlock_at'):
                    row['_module_unlocks'].append(m['unlock_at'])
            if row['container_key'] is None and row['type'] != 'file':
                row['container_key'] = mrow['key']
    _say(f'[crawl] modules {len(modules)} ({fallbacks} fetched item by item)')

    undated_links = {}
    for row in items:
        locked, fallback, module_unlocks = row.pop('_locked'), row.pop('_fallback'), row.pop('_module_unlocks')
        open_modules = row.pop('_open_modules')
        if row['type'] == 'calendar_event':
            row['released_at'] = fallback
        else:
            # an item opens when its own date and its module's have both passed; any one of the
            # modules holding it is enough, hence the earliest module date
            row['unlock_at'] = _latest(row['unlock_at'], _earliest(*module_unlocks))
            row['released_at'] = resolve_release(hidden=row['hidden'], locked=locked,
                                                 unlock_at=row['unlock_at'], fallback=fallback)
            if row['type'] == 'external_url' and row['released_at'] is None and not locked and open_modules:
                undated_links[id(row)] = (row, set(open_modules))
        row['week'] = week_of(ts(row['released_at']), start)
    # Canvas gives a module's outside link no date of its own, so an open link in an ungated module
    # would read as never released and never reach the map. It opened with its module: date it by the
    # earliest release among the other items in its open modules, else the course start (atlas-spec).
    dated_by = {}
    for key, (row, open_modules) in undated_links.items():
        siblings = [r['released_at'] for r in items
                    if id(r) not in undated_links and open_modules & set(r['module_keys'])]
        dated_by[key] = _earliest(*siblings) or (start.isoformat() if start else None)
    for key, (row, _) in undated_links.items():
        row['released_at'] = dated_by[key]
        row['week'] = week_of(ts(row['released_at']), start)
    resolve_collisions(items)
    fetch = {row['key']: fetch_ref[id(row)] for row in items if id(row) in fetch_ref}

    backbone, evidence = detect_backbone(items, len(folders), tabs)
    course_row = {'kind': 'course',
                  'key': key_for('course', course.get('course_code') or course.get('name') or course_id),
                  'canvas_id': course.get('id'), 'name': course.get('name'),
                  'course_code': course.get('course_code'), 'term': (course.get('term') or {}).get('name'),
                  'start_at': start.isoformat() if start else None, 'start_basis': basis,
                  'end_at': course.get('end_at'), 'backbone': backbone, 'tabs': tabs,
                  'source_run': source_run}
    rows = ([course_row] + sorted(folder_rows, key=lambda r: r['title'])
            + module_rows + sorted(items, key=lambda r: r['key']))
    facts = {'backbone_evidence': evidence, 'folders_walked': walked, 'module_fallbacks': fallbacks,
             'skipped_module_items': dict(skipped), 'warnings': _REPORT['warnings'],
             'truncated_listings': _REPORT['truncated']}
    return rows, fetch, facts


def diff_structure(previous: list[dict], current: list[dict]) -> dict:
    """What a scoped re-run must push through the readers: items added, removed or changed by key."""
    old = {r['key']: r for r in previous if r.get('kind') == 'item'}
    new = {r['key']: r for r in current if r.get('kind') == 'item'}
    changed = []
    for key in sorted(old.keys() & new.keys()):
        a, b = old[key], new[key]
        fields = ['title', 'week', 'size', 'due_at', 'unlock_at', 'mime_type']
        if a.get('updated_at') and b.get('updated_at'):
            fields.append('updated_at')
        if any(a.get(f) != b.get(f) for f in fields):
            changed.append(key)
    return {'previous_source_run': next((r.get('source_run') for r in previous
                                         if r.get('kind') == 'course'), None),
            'added': sorted(new.keys() - old.keys()), 'removed': sorted(old.keys() - new.keys()),
            'changed': changed}


# ---- step 2: extract ----

# html_to_text is extract.py's (loaded above): moved there so the answering side reads pages the same way.


def _rubric_text(rubric: list[dict] | None) -> str:
    lines = []
    for crit in rubric or []:
        lines.append(f'- {crit.get("description") or ""} {crit.get("long_description") or ""}'.rstrip())
        for rating in crit.get('ratings') or []:
            lines.append(f'  - {rating.get("description") or ""} {rating.get("long_description") or ""}'.rstrip())
    return '\n\nRubric:\n' + '\n'.join(lines) if lines else ''


NO_TEXT_KINDS = ('image', 'video', 'audio', 'archive', 'legacy', 'other')


def _units_text(result: dict, max_units: int) -> tuple[str, dict]:
    """extract.py's units as one staged text, each under its label so the readers can point at
    'slides 14 to 18', with the sampled note the summarizer reports for a long document."""
    if result['status'] != 'ok':
        reason = {'scanned': 'no text layer (scanned)'}.get(result.get('reason'), result.get('reason'))
        return '', {'status': 'not_readable', 'reason': reason or result['status']}
    text = '\n\n'.join(f'[{u["label"]}]\n{u["text"]}' for u in result['units'])
    total = result.get('units_total')
    if result['kind'] not in ('pdf', 'pptx', 'odp') or not total:
        return text, {}
    noun = 'pages' if result['kind'] == 'pdf' else 'slides'
    if total > max_units:
        text += f'\n\n[sampled: the first {max_units} of {total} {noun}]'
    return text, {'pages_total': total, 'pages_read': result['units_read']}


def _read_one(course_id: str, ref: dict, max_pages: int) -> tuple[str, dict]:
    """(text, info) for one item. Runs in a worker thread; never writes or prints anything."""
    if ref['kind'] == 'page':
        data, _ = _json(_api(f'/courses/{course_id}/pages/{ref["id"]}'))
        return html_to_text(data.get('body') or ''), {}
    if ref['kind'] == 'assignment':
        data, _ = _json(_api(f'/courses/{course_id}/assignments/{ref["id"]}'))
        return html_to_text(data.get('description') or '') + _rubric_text(data.get('rubric')), {}
    kind = ref['file_kind']
    if kind in NO_TEXT_KINDS:
        return '', {'status': 'not_readable', 'reason': kind}
    if (ref.get('size') or 0) > DOWNLOAD_CAP or not ref.get('url'):
        return '', {'status': 'not_readable', 'reason': 'too large' if ref.get('url') else 'no download link'}
    body, _ = _get(ref['url'], limit=DOWNLOAD_CAP)
    if len(body) > DOWNLOAD_CAP:
        return '', {'status': 'not_readable', 'reason': 'too large'}
    if kind in ('html', 'text'):   # staged whole, as the build always has; the cap comes later
        text = body.decode('utf-8', errors='replace')
        return (html_to_text(text) if kind == 'html' else text), {}
    # max_pages caps pages and slides alike; max_chars is applied by the caller, so none here
    result = EXTRACTOR.extract(body, kind=kind, units=(1, max_pages), max_chars=10**9)
    return _units_text(result, max_pages)


def _text_name(key: str) -> str:
    # keys are [a-z0-9:-] already; only an extreme title can outgrow a filename
    return key if len(key) <= 200 else f'{key[:180]}-{hashlib.sha1(key.encode()).hexdigest()[:12]}'


def to_read(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get('kind') == 'item' and r['week'] is not None
            and r['type'] in READ_TYPES and shell_kind(r) is None]


def extract(rows: list[dict], fetch: dict[str, dict], course_id: str, staging: str,
            max_chars: int, max_pages: int) -> dict:
    """Step 2: text for every item a reader will describe, resumable item by item."""
    text_dir = f'{staging}/text'
    os.makedirs(text_dir, exist_ok=True)
    progress_path = f'{staging}/extract-progress.jsonl'
    done = {e['key']: e for e in _jsonl(progress_path)} if os.path.exists(progress_path) else {}
    todo = [r for r in to_read(rows) if r['key'] not in done]

    def record(entry: dict, text: str | None) -> None:
        if text is not None:
            with open(f'{text_dir}/{_text_name(entry["key"])}.txt', 'w', encoding='utf-8') as fh:
                fh.write(text)
        with open(progress_path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry) + '\n')
        done[entry['key']] = entry

    for r in todo:
        if r['type'] == 'external_url':     # rule 5: never followed off the course's Canvas
            record({'key': r['key'], 'status': 'not_readable', 'reason': 'outside link'}, None)
    todo = [r for r in todo if r['key'] not in done]
    _say(f'[extract] {len(todo)} to read, {len(done)} already done')
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(_read_one, course_id, fetch[r['key']], max_pages): r
                   for r in todo if r['key'] in fetch}
        for n, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
            r = futures[fut]
            try:
                text, info = fut.result()
            except CanvasError as e:
                if e.auth or e.status is None:
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
                record({'key': r['key'], 'status': 'failed', 'reason': f'Canvas answered {e.status}'}, None)
                continue
            except PermissionError:
                record({'key': r['key'], 'status': 'failed',
                        'reason': "download link outside the course's Canvas"}, None)
                continue
            text = text.strip()
            entry = {'key': r['key'], **info}
            if 'status' in entry:
                record(entry, None)
                continue
            if not text:
                record({**entry, 'status': 'empty', 'chars': 0}, None)
                continue
            if len(text) > max_chars:
                cut = text.rfind(' ', 0, max_chars)
                text = text[:cut if cut > max_chars * 0.9 else max_chars] + f'\n\n[truncated at {max_chars} characters]'
                entry['status'] = 'truncated'
            else:
                entry['status'] = 'sampled' if 'pages_total' in info and info['pages_total'] > max_pages else 'ok'
            entry['chars'] = len(text)
            entry['text'] = f'text/{_text_name(r["key"])}.txt'
            record(entry, text)
            if n % 50 == 0:
                _say(f'[extract] {n}/{len(futures)}')

    course, _ = _json(_api(f'/courses/{course_id}', {'include[]': ['syllabus_body']}))
    syllabus = html_to_text(course.get('syllabus_body') or '')[:max_chars]
    if syllabus:     # for MAP.md and the teaching-note conversation; it is no item, so no batch holds it
        with open(f'{text_dir}/syllabus.txt', 'w', encoding='utf-8') as fh:
            fh.write(syllabus)
    report = {'generated_at': NOW.isoformat(), 'max_chars': max_chars, 'max_pages': max_pages,
              'syllabus_chars': len(syllabus), 'items': done,
              'counts': dict(collections.Counter(e['status'] for e in done.values()))}
    _write_json(f'{staging}/extract-report.json', report)
    return report


# ---- step 3: shells ----

def shell_kind(row: dict) -> str | None:
    """The items whose entry is filled from Canvas metadata alone, with no model involved."""
    if row.get('kind') != 'item' or row['week'] is None:
        return None
    t = row['type']
    if t == 'quiz':
        return 'quiz'
    if t == 'calendar_event':
        return 'calendar'
    if t == 'discussion_announcement':
        return 'announcement'
    if t in ('file', 'page') and row.get('locate_only'):
        return 'locate_only'
    if t == 'assignment' and not (row.get('has_description') or row.get('has_rubric')):
        return 'wrapper'
    return None


_HOW = {'online_upload': 'as an upload', 'online_text_entry': 'as text in Canvas',
        'online_quiz': 'as a Canvas quiz', 'external_tool': 'through an outside tool',
        'on_paper': 'on paper', 'online_url': 'as a link', 'media_recording': 'as a recording',
        'discussion_topic': 'as a discussion post'}
_QUIZ_KIND = {'practice_quiz': 'A practice quiz', 'survey': 'An ungraded survey',
              'graded_survey': 'A graded survey', 'assignment': 'A graded quiz'}


def _day(stamp: str | None) -> str | None:
    return stamp[:10] if stamp else None


def _points(value) -> str | None:
    if not value:
        return None
    return f'{value:g} point' + ('' if value == 1 else 's')


def render_shell(row: dict, kind: str, source_run: str) -> str:
    due = f', due {_day(row["due_at"])}' if row.get('due_at') else ''
    role = 'administrative'
    if kind == 'quiz':
        parts = [_QUIZ_KIND.get(row.get('quiz_type'), 'A quiz')]
        if row.get('question_count'):
            parts.append(f' with {row["question_count"]} questions')
        if _points(row.get('points')):
            parts.append(f', worth {_points(row.get("points"))}')
        what = ''.join(parts) + due + '.'
        teaches = 'Not described: an assessment is recorded by what it is, never by its questions.'
        use = ('Use it when the course asks for this survey.' if row.get('quiz_type') == 'survey'
               else 'Open it when ready to test yourself on the material it follows.')
        role = 'assessment'
    elif kind == 'wrapper':
        worth = _points(row.get('points'))
        how = [_HOW[s] for s in row.get('submission_types') or [] if s in _HOW]
        what = (f'A graded item worth {worth}' if worth else 'An ungraded course task') + due
        what += f', submitted {" or ".join(how)}.' if how else '.'
        teaches = 'Not described: it carries no instructions to read, so it is recorded by what it is.'
        use = 'Check it for what is being asked and when it is due.'
        role = 'assessment' if worth else 'administrative'
    elif kind == 'calendar':
        where = f', in {row["location"]}' if row.get('location') else ''
        what = f'A scheduled course event on {_day(row.get("start_at") or row["released_at"])}{where}.'
        teaches = 'Not described: a calendar entry is recorded by when and where it happens.'
        use = 'Use it to know when and where this session happens.'
    elif kind == 'announcement':
        what = f'A course announcement posted {_day(row["released_at"])}.'
        teaches = 'Not described: announcements are recorded by title and date only.'
        use = 'Point to it for course logistics announced at the time.'
    else:
        what = 'A logistics document assigning students to groups, tables, rooms or partners.'
        teaches = 'Not described: it holds student personal data, so its contents are never read (locate-only).'
        use = 'Point a student to it to find their own placement; never read, summarise or quote it.'
    lines = [f'### {row["title"]}', f'- key: {row["key"]}', f'- type: {row["type"]}',
             f'- role: {role}', f'- week: {row["week"]}']
    if row.get('track'):
        lines.append(f'- track: {row["track"]}')
    lines += ['- what_it_is: >', f'    {what}', '- what_it_teaches: >', f'    {teaches}',
              '- use_it_when: >', f'    {use}', '- key_terms: []', '- learning_objectives: []',
              '- bloom: remember', '- teaches: []', '- assumes: []', '- confidence: 1.0',
              '- needs_review: false', f'- source_run: {json.dumps(source_run)}']
    return '\n'.join(lines)


def build_shells(rows: list[dict], staging: str, source_run: str) -> dict:
    """Step 3: templated entries, one fragment file per release week, merged later by week-describer."""
    by_week: dict[int, list[dict]] = collections.defaultdict(list)
    counts = collections.Counter()
    for r in rows:
        kind = shell_kind(r)
        if kind:
            by_week[r['week']].append((r, kind))
            counts[kind] += 1
    for stale in glob.glob(f'{staging}/shells-w*.md'):
        os.remove(stale)
    weeks = {}
    for week, entries in sorted(by_week.items()):
        entries.sort(key=lambda e: e[0]['key'])
        _write(f'{staging}/shells-w{week:02d}.md',
               '\n\n'.join(render_shell(r, kind, source_run) for r, kind in entries) + '\n')
        weeks[f'{week:02d}'] = [r['key'] for r, _ in entries]
    index = {'counts': dict(counts), 'weeks': weeks}
    _write_json(f'{staging}/shells.json', index)
    return index


# ---- step 4: batches ----

def build_batches(rows: list[dict], report: dict, fetch: dict[str, dict], staging: str) -> list[dict]:
    """Step 4: reader batches by text size, not item count; a giant file is a batch of one.

    Items are packed in release order, discipline and folder within a week, so a reader sees a
    session's materials together."""
    def weight(r: dict) -> int:
        entry = report['items'].get(r['key']) or {}
        if entry.get('chars'):
            return entry['chars']
        return NO_TEXT_WEIGHT.get((fetch.get(r['key']) or {}).get('file_kind'), NO_TEXT_DEFAULT)

    ordered = sorted(to_read(rows), key=lambda r: (r['week'], r.get('track') or '',
                                                   r.get('container_key') or '', r['key']))
    batches, cur, size = [], [], 0
    for r in ordered:
        w = weight(r)
        if cur and size + w > BATCH_MAX:
            batches.append((cur, size))
            cur, size = [], 0
        cur.append(r)
        size += w
        if size >= BATCH_TARGET:
            batches.append((cur, size))
            cur, size = [], 0
    if cur:
        batches.append((cur, size))
    for stale in glob.glob(f'{staging}/batch-*.txt'):
        os.remove(stale)
    index = []
    for n, (members, chars) in enumerate(batches, start=1):
        bid = f'{n:03d}'
        _write(f'{staging}/batch-{bid}.txt', ''.join(f'{r["key"]}\n' for r in members))
        index.append({'id': bid, 'keys': [r['key'] for r in members], 'chars': chars,
                      'weeks': sorted({r['week'] for r in members})})
    _write_json(f'{staging}/batches.json', index)
    return index


# ---- files ----

def _jsonl(path: str) -> list[dict]:
    with open(path, encoding='utf-8') as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _write(path: str, text: str) -> None:
    # write-then-rename, so a killed run never leaves a half file that looks like a finished artifact
    with open(f'{path}.tmp', 'w', encoding='utf-8') as fh:
        fh.write(text)
    os.replace(f'{path}.tmp', path)


def _write_json(path: str, obj) -> None:
    _write(path, json.dumps(obj, indent=1) + '\n')


def _clear_derived(staging: str) -> None:
    """A fresh crawl invalidates everything built from the last one, text included."""
    for pattern in ('extract-report.json', 'extract-progress.jsonl', 'shells.json', 'shells-w*.md',
                    'batches.json', 'batch-*.txt', 'structure-diff.json', 'text/*.txt'):
        for path in glob.glob(f'{staging}/{pattern}'):
            os.remove(path)


# ---- summary and self-test ----

def summarize(rows: list[dict], atlas_slug: str, source_run: str, course_id: str, facts: dict,
              steps: dict, report: dict | None, batches: list[dict] | None, diff: dict | None) -> dict:
    course = next(r for r in rows if r.get('kind') == 'course')
    items = [r for r in rows if r.get('kind') == 'item']
    dated = [r for r in items if r['week'] is not None]
    per_week = collections.Counter(f'{r["week"]:02d}' for r in dated)
    plan = collections.Counter(shell_kind(r) or ('read' if r['type'] in READ_TYPES else 'unplaced')
                               for r in dated)
    unreadable = []
    if report:
        titles = {r['key']: r['title'] for r in items}
        unreadable = [{'key': k, 'title': titles.get(k), 'reason': e.get('reason')}
                      for k, e in sorted(report['items'].items()) if e['status'] in ('not_readable', 'failed')]
    return {
        'slug': atlas_slug, 'source_run': source_run, 'course_id': course_id,
        'course': {k: course.get(k) for k in ('name', 'term', 'start_at', 'start_basis', 'backbone', 'tabs')}
                  | {'backbone_evidence': facts.get('backbone_evidence')},
        'steps': steps,
        'items': {'total': len(items), 'by_type': dict(collections.Counter(r['type'] for r in items)),
                  'with_release_week': len(dated),
                  'never_released': dict(collections.Counter(r['type'] for r in items if r['week'] is None)),
                  'locate_only': sum(1 for r in items if r.get('locate_only'))},
        'containers': {'folders': sum(1 for r in rows if r.get('container_type') == 'folder'),
                       'modules': sum(1 for r in rows if r.get('container_type') == 'module'),
                       'folders_walked': facts.get('folders_walked'),
                       'module_fallbacks': facts.get('module_fallbacks')},
        'weeks': {'count': len(per_week), 'first': min(per_week, default=None),
                  'last': max(per_week, default=None), 'items_per_week': dict(sorted(per_week.items()))},
        'tracks': dict(collections.Counter(r.get('track') or 'unknown' for r in dated).most_common()),
        'plan': dict(plan),
        'extract': ({'counts': report['counts'],
                     'text_chars': sum(e.get('chars') or 0 for e in report['items'].values()),
                     'syllabus_chars': report.get('syllabus_chars')} if report else None),
        'unreadable_count': len(unreadable), 'unreadable': unreadable[:60],
        'batches': ({'count': len(batches), 'chars': sum(b['chars'] for b in batches)} if batches else None),
        'skipped_module_items': facts.get('skipped_module_items'),
        'diff_vs_previous': ({k: (len(v) if isinstance(v, list) else v) for k, v in diff.items()}
                             if diff else None),
        'truncated_listings': facts.get('truncated_listings'), 'warnings': facts.get('warnings'),
    }


def _active_atlas() -> str | None:
    try:
        with open(f'{ROOT}/state/status.md', encoding='utf-8') as fh:
            for line in fh:
                m = re.match(r'- atlas folder: (\S+)', line.strip())
                if m:
                    return m.group(1)
    except FileNotFoundError:
        pass
    found = [d for d in os.listdir(f'{ROOT}/atlas')
             if os.path.exists(f'{ROOT}/atlas/{d}/graph/structure.jsonl')] if os.path.isdir(f'{ROOT}/atlas') else []
    return found[0] if len(found) == 1 else None


def run_selftest(atlas_slug: str) -> int:
    """Offline: re-derive every key, week and track in an existing structure.jsonl with this file's
    rules, and report how many agree. Nothing is written and nothing leaves the machine."""
    path = f'{ROOT}/atlas/{atlas_slug}/graph/structure.jsonl'
    try:
        rows = _jsonl(path)
    except FileNotFoundError:
        print(f'no structure at {path}: pass --slug for an atlas folder that exists', file=sys.stderr)
        return 2
    conts = {r['key']: r for r in rows if r.get('kind') == 'container'}
    items = [{'key': key_for(r['type'], r['title']), 'title': r['title'], 'canvas_id': r.get('canvas_id'),
              '_want': r['key'], '_row': r} for r in rows if r.get('kind') == 'item' and r.get('title')]
    resolve_collisions(items)
    containers = collections.defaultdict(list)
    for r in rows:
        if r.get('kind') == 'container':
            containers[r['container_type']].append({'key': key_for(r['container_type'], r['title']),
                                                    'title': r['title'], 'canvas_id': r.get('canvas_id'),
                                                    '_want': r['key']})
    for group in containers.values():
        resolve_collisions(group)
    course = next((r for r in rows if r.get('kind') == 'course'), {})
    start = ts(course.get('start_at'))
    weeks_ok = sum(1 for it in items if week_of(ts(it['_row'].get('released_at')), start) == it['_row'].get('week'))
    tracks = collections.Counter()
    for it in items:
        row = it['_row']
        folder = conts.get(row.get('container_key')) or {}
        path_ = folder.get('title') if folder.get('container_type') == 'folder' else None
        tracks[track_for(row['title'], path_) or 'unknown'] += 1
    mismatches = [{'want': it['_want'], 'got': it['key']} for it in items if it['key'] != it['_want']]
    for group in containers.values():
        mismatches += [{'want': c['_want'], 'got': c['key']} for c in group if c['key'] != c['_want']]
    result = {
        'atlas': atlas_slug,
        'item_keys': {'tested': len(items), 'matched': sum(1 for it in items if it['key'] == it['_want'])},
        'container_keys': {kind: {'tested': len(g), 'matched': sum(1 for c in g if c['key'] == c['_want'])}
                           for kind, g in sorted(containers.items())},
        'weeks': {'tested': len(items), 'matched': weeks_ok, 'course_start': course.get('start_at')},
        'tracks': dict(tracks.most_common()),
        'locate_only': sorted(it['_want'] for it in items
                              if it['_row']['type'] in ('file', 'page')
                              and LOCATE_ONLY_RE.search(slug(it['title']))),
        'mismatches': mismatches[:20],
    }
    print(json.dumps(result))
    item_miss = result['item_keys']['tested'] - result['item_keys']['matched']
    return 1 if item_miss > 0.02 * max(1, result['item_keys']['tested']) else 0


# ---- main ----

def main(atlas_slug: str | None, source_run: str | None, course: str | None, metadata_only: bool,
         max_chars: int, max_pages: int, selftest_keys: bool) -> int:
    if selftest_keys:
        target = atlas_slug or _active_atlas()
        if not target:
            print('name the atlas folder with --slug', file=sys.stderr)
            return 2
        return run_selftest(target)
    # the same grammar publish.py and atlas-fetch.py enforce, so a map built here can always be posted
    if not atlas_slug or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', atlas_slug):
        print('--slug is required: lowercase letters, digits and hyphens, starting with a letter or digit',
              file=sys.stderr)
        return 2
    if not source_run:
        print('--source-run is required (the provenance label, e.g. 2025)', file=sys.stderr)
        return 2
    if max_chars < 1000 or max_pages < 1:
        print('--max-chars must be at least 1000 and --max-pages at least 1', file=sys.stderr)
        return 2
    course_id = (course or CONNECTED_COURSE).strip()
    if not (BASE and course_id):
        print('no Canvas course is connected on this copy (state/auth.json has no Canvas address or course): '
              'run /course-init', file=sys.stderr)
        return 2
    if not course_id.isdigit():
        print(f'the course {course_id!r} is not a course number: pass --course <number>', file=sys.stderr)
        return 2
    if not TOKEN:
        print('no Canvas access key is stored on this computer: run /course-init', file=sys.stderr)
        return 2

    graph = f'{ROOT}/atlas/{atlas_slug}/graph'
    staging = f'{graph}/staging'
    structure_path, crawl_path = f'{graph}/structure.jsonl', f'{staging}/crawl.json'
    steps: dict[str, str] = {}
    report = batches = diff = None
    try:
        os.makedirs(staging, exist_ok=True)
        if os.path.exists(crawl_path) and os.path.exists(structure_path):
            with open(crawl_path, encoding='utf-8') as fh:
                saved = json.load(fh)
            if (saved.get('source_run'), str(saved.get('course_id'))) != (source_run, course_id):
                print(f'staging already holds the crawl of course {saved.get("course_id")} for source '
                      f'run {saved.get("source_run")!r}: finish that build, or delete {staging} to '
                      'start over', file=sys.stderr)
                return 2
            rows, fetch, facts, diff = _jsonl(structure_path), saved['fetch'], saved['facts'], saved.get('diff')
            steps['crawl'] = 'reused'
        else:
            _clear_derived(staging)
            previous = _jsonl(structure_path) if os.path.exists(structure_path) else None
            rows, fetch, facts = crawl(course_id, source_run)
            if previous is not None:
                diff = diff_structure(previous, rows)
                _write_json(f'{staging}/structure-diff.json', diff)
            _write(structure_path, ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
            _write_json(crawl_path, {'source_run': source_run, 'course_id': course_id,
                                     'crawled_at': NOW.isoformat(), 'facts': facts, 'fetch': fetch,
                                     'diff': diff})
            steps['crawl'] = 'ran'
        _say(f'[crawl] {sum(1 for r in rows if r.get("kind") == "item")} items')

        if not metadata_only:
            report_path = f'{staging}/extract-report.json'
            if os.path.exists(report_path):
                with open(report_path, encoding='utf-8') as fh:
                    report = json.load(fh)
                steps['extract'] = 'reused'
            else:
                report = extract(rows, fetch, course_id, staging, max_chars, max_pages)
                steps['extract'] = 'ran'
            if os.path.exists(f'{staging}/shells.json'):
                steps['shells'] = 'reused'
            else:
                build_shells(rows, staging, source_run)
                steps['shells'] = 'ran'
            batches_path = f'{staging}/batches.json'
            if os.path.exists(batches_path):
                with open(batches_path, encoding='utf-8') as fh:
                    batches = json.load(fh)
                steps['batches'] = 'reused'
            else:
                batches = build_batches(rows, report, fetch, staging)
                steps['batches'] = 'ran'
    except CanvasError as e:
        hint = ' (the connection has expired or was revoked: run /course-init)' if e.auth else ''
        print(f'{e}{hint}; finished steps are kept, so re-running resumes here', file=sys.stderr)
        return 1
    except PermissionError as e:
        print(f'{e}', file=sys.stderr)
        return 1
    except ImportError as e:
        print(f'{e}', file=sys.stderr)
        return 2
    except OSError as e:
        print(f'could not write under atlas/{atlas_slug}/ ({e.strerror}): check the folder and free space',
              file=sys.stderr)
        return 1
    print(json.dumps(summarize(rows, atlas_slug, source_run, course_id, facts, steps, report, batches, diff)))
    return 0


parser = argparse.ArgumentParser(
    description='Crawl a Canvas course into atlas/<slug>/ for /atlas-build (GET only, resumable).')
parser.add_argument('--slug', dest='atlas_slug', help='atlas folder name under atlas/')
parser.add_argument('--source-run', help='provenance label stamped on every row, e.g. 2025')
parser.add_argument('--course', help='source course id; overrides the connected course')
parser.add_argument('--metadata-only', action='store_true',
                    help='step 1 only: the structure, no course content read')
parser.add_argument('--max-chars', type=int, default=40000, help='text kept per item (default 40000)')
parser.add_argument('--max-pages', type=int, default=20, help='PDF pages or slides read per file (default 20)')
parser.add_argument('--selftest-keys', action='store_true', help=argparse.SUPPRESS)

if __name__ == '__main__':
    sys.exit(main(**vars(parser.parse_args())))
