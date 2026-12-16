"""GET-only Canvas helper for /course-insights analysis scripts; by design it has no other HTTP method.

Every request goes through .eduard/tools/canvas_http.py, the shipped tools' one Canvas GET layer (the
connection settings, the bearer rule, the backoff); this file adds the instructor analytics surface,
the course check and the scrubbing of what comes back.

Imported by the short analysis script the assistant writes in the run folder (`canvas.py run-folder`), which
puts this folder on sys.path itself, so the command is the same in every shell (recipes.md, "Running a recipe").
The Canvas address and course come from state/auth.json, written by /course-init, read at call time so a
bare import never fails; CANVAS_BASE_URL and CANVAS_COURSE_ID in the environment override it (a maintainer's
testing hook, never a user-facing step). The access key comes from the operating system's secure
storage through canvas_http.token() (never printed, logged or put in an error); raw data goes to
canvas_http.scratch_dir(): CA_SCRATCH when set, else the system's per-user temporary folder, never the repo.

Gotchas:
- Every request is vetted against docs/canvas-playbook.md rules 2b and 7b before anything is sent: the
  never-list gets a specific refusal, everything else must be on the instructor analytics surface, and
  the course in the path must be the one in the connection settings. /quiz_submissions/:sid/questions names
  no course, so it is answered only for a submission id this process saw in the course's own quiz
  submissions listing. A refusal is a recipe bug to fix, never a rule to route around.
- Canvas pages some responses as objects ({"quiz_submissions": [...], "users": [...]}); pages are merged
  list by list under each key, not concatenated.
- Before the caller sees a response, contact and login fields are dropped everywhere, and text bodies and
  comments are dropped from submissions (rule 2b: student-authored prose is never read).
- `python3 .eduard/tools/canvas.py run-folder` prints where the analysis script goes (the session
  scratchpad's course-insights/ when CA_SCRATCH names one, else the system temporary folder's) and this
  folder's path, which the script puts on sys.path before `import canvas` (recipes.md R2).
- `python3 .eduard/tools/canvas.py delete-raw` removes what save_raw wrote, for cleanup
  after a script that died before its own `finally`.
"""
from __future__ import annotations

import csv
import datetime
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSIGHTS = ROOT / 'insights'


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
_connection = canvas_http.connection
MAX_PAGES = canvas_http.MAX_PAGES
MAX_ATTEMPTS = canvas_http.ATTEMPTS
RETRY_AFTER_CAP = 60.0   # an analysis can wait a little longer than a student's question
TIMEOUT = 60
FOLLOW_UP = 'For your follow-up; this is a flag, not a judgment.'

# The instructor analytics surface (playbook table "Instructor analytics surface (rule 2b)") plus the
# listings and the course header its recipes start from. `cid` must match the connected course.
ALLOWED = [re.compile(p) for p in (
    r'/users/self',
    r'/courses/(?P<cid>\d+)',
    r'/courses/(?P<cid>\d+)/users',
    r'/courses/(?P<cid>\d+)/enrollments',
    r'/courses/(?P<cid>\d+)/quizzes(/\d+)?',
    r'/courses/(?P<cid>\d+)/quizzes/\d+/(questions|statistics|submissions)',
    r'/courses/(?P<cid>\d+)/assignments(/\d+)?',
    r'/courses/(?P<cid>\d+)/assignments/\d+/submissions',
    r'/courses/(?P<cid>\d+)/analytics/student_summaries',
    r'/quiz_submissions/\d+/questions',
)]
QUIZ_SUBMISSIONS = re.compile(r'/courses/\d+/quizzes/\d+/submissions')
SUBMISSION_QUESTIONS = re.compile(r'/quiz_submissions/(\d+)/questions')
# /quiz_submissions/:sid/questions names no course, so it is answered only for a submission id that this
# process saw in the course's own quiz submissions listing (which the course check has already bound).
_LISTED_SUBMISSIONS: set[str] = set()
REFUSED_INCLUDES =frozenset({'email', 'avatar_url', 'bio', 'custom_links', 'submission_comments'})
PERSONAL_FIELDS = frozenset({'email', 'login_id', 'sis_user_id', 'sis_login_id', 'integration_id',
                             'avatar_url', 'bio', 'pronouns', 'last_login'})
PROSE_FIELDS = frozenset({'body', 'submission_comments', 'discussion_entries'})
NOT_CONNECTED = ('no Canvas course is connected on this copy (state/auth.json has no Canvas address or '
                 'course): run /course-init')


class CanvasError(RuntimeError):
    """A request could not be made or answered; the message says what to do next."""


class Refused(CanvasError):
    """A request the playbook forbids; raised before any network call."""


def _base() -> str:
    base = _connection()[0]
    if not base:
        raise CanvasError(NOT_CONNECTED)
    return base


def course_id() -> str:
    """The course in the connection settings, the only course whose data may be read."""
    cid = _connection()[1]
    if not cid:
        raise CanvasError(NOT_CONNECTED)
    return cid


def get(path: str, params: dict | None = None, optional: bool = False) -> list | dict | None:
    """Every page of one GET, merged, with forbidden fields already dropped.

    Args:
        path: an API path such as f'/courses/{cid}/quizzes' (with or without /api/v1), or an absolute
            URL on the course's Canvas address.
        params: query parameters; list values repeat the key (Canvas's include[] style).
        optional: return None instead of raising when Canvas answers 403, 404, or a 401 that refuses a
            permission rather than the key (a disabled feature such as course analytics, or data this
            role may not see), so the caller can say it was unavailable.
    """
    api, query, cid = _vet(path=path, params=params)
    _require_instructor()
    base = _base()
    if cid is not None and cid != course_id():
        raise Refused(f'course {cid} is not the course in your connection settings; only that course '
                      f'may be analysed (docs/privacy.md, "Student performance data")')
    sid = SUBMISSION_QUESTIONS.fullmatch(api)
    if sid and sid.group(1) not in _LISTED_SUBMISSIONS:
        raise Refused(f'quiz submission {sid.group(1)} was not listed by this course\'s quiz submissions in this '
                      f'script; fetch /courses/:cid/quizzes/:qid/submissions first, in the same script, and use '
                      f'its ids (docs/privacy.md, "Student performance data")')
    token = canvas_http.token()
    if not token:
        raise CanvasError('no Canvas access key is stored on this computer: run /course-init')
    if not any(k == 'per_page' for k, _ in query):
        query.append(('per_page', '100'))
    url = f'{base}/api/v1{api}?{urllib.parse.urlencode(query)}'
    merged = None
    for _ in range(MAX_PAGES):
        page, next_url = _fetch(url=url, token=token, api=api, optional=optional)
        if page is None:
            return None
        merged = _merge(acc=merged, page=page, api=api)
        if not next_url:
            result = _scrub(node=merged, drop=_drop_for(api))
            _remember_submissions(api=api, data=result)
            return result
        # Re-vetted because Canvas writes the link: it must stay on this host and this listing.
        next_api, _, _ = _vet(path=next_url, params=None)
        if next_api != api:
            raise CanvasError(f'Canvas pointed the next page of {api} at {next_api}; stopped rather than follow it')
        url = next_url
        time.sleep(0.05)
    raise CanvasError(f'{api} runs past {MAX_PAGES} pages ({MAX_PAGES * 100} rows); stopped rather than '
                      f'report a truncated count. Narrow the request (search_term, one quiz, one section)')


def save_raw(name: str, data: object) -> str:
    """Park one raw response in this run's scratch folder (the only place raw data is ever written);
    returns the file's path. Everything saved here goes when delete_raw runs."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}', name) or '..' in name:
        raise ValueError(f'save_raw name {name!r}: use letters, digits, dot, dash or underscore only')
    raw = _raw_dir()
    raw.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = raw / f'{name}.json'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    return str(path)


def delete_raw() -> int:
    """Remove everything save_raw wrote in this run; safe to call twice. Returns the files removed."""
    raw = _raw_dir()
    if not raw.is_dir():
        return 0
    removed = 0
    for p in raw.glob('*.json'):
        p.unlink()
        removed += 1
    try:
        raw.rmdir()
    except OSError:
        print(f'[canvas] {raw} holds files save_raw did not write; left them in place', file=sys.stderr)
    return removed


def write_table(slug: str, what: str, columns: list[str], rows: list[dict], flags: bool = False) -> str:
    """Write one derived table to insights/<date>-<slug>.csv, the only place analyses are kept (I3).

    The first line says what the table is and when it was computed. A flag table (named students) also
    carries the follow-up sentence there, so the file never travels without it (I4). An existing table
    is never overwritten: a same-day rerun gets -2, -3. Returns the absolute path.
    """
    if not re.fullmatch(r'[a-z0-9]+(-[a-z0-9]+)*', slug):
        raise ValueError(f'write_table slug {slug!r}: lowercase words joined by dashes, e.g. week-3-survey')
    if '\n' in what:
        raise ValueError('write_table what: one line, it becomes the README line of the table')
    now = datetime.datetime.now().astimezone()
    readme = f'# README: {what.rstrip(". ")}. Computed {now:%Y-%m-%d %H:%M %Z} from course {course_id()}.'
    if flags:
        readme = f'{readme} {FOLLOW_UP}'
    INSIGHTS.mkdir(exist_ok=True, mode=0o700)
    # mkdir's mode is masked by the umask, and an older folder may predate this rule.
    os.chmod(INSIGHTS, 0o700)
    stem = f'{now:%Y-%m-%d}-{slug}'
    path, n = INSIGHTS / f'{stem}.csv', 2
    while path.exists():
        path, n = INSIGHTS / f'{stem}-{n}.csv', n + 1
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
        f.write(f'{readme}\n')
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='raise')
        writer.writeheader()
        writer.writerows({k: _cell(v) for k, v in row.items()} for row in rows)
    return str(path)


def _vet(path: str, params: dict | None) -> tuple[str, list[tuple[str, str]], str | None]:
    """Check one request against playbook rules 2b and 7b; returns the API path, the query, and the
    course id the path names (None when it names none). Reads no environment for a bare path."""
    parts = urllib.parse.urlsplit(path)
    if parts.scheme or parts.netloc:
        base = urllib.parse.urlsplit(_base())
        if (parts.scheme, parts.netloc) != (base.scheme, base.netloc):
            raise Refused(f'{parts.netloc} is not your Canvas address; the access key is only ever sent '
                          f'to the Canvas address in the connection settings (playbook rule 5)')
        if not parts.path.startswith('/api/v1/'):
            raise Refused(f'{parts.path} is a Canvas web page, not an API path')
    api = parts.path.removeprefix('/api/v1')
    if not re.fullmatch(r'(/[A-Za-z0-9_]+)+', api):
        raise Refused(f'{api!r} is not a plain Canvas API path (letters, digits, underscores, slashes)')
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True) + _pairs(params)
    low = api.lower()
    if low.startswith('/users/') and low != '/users/self':
        raise Refused(f'{api}: nothing under /users/ except /users/self is ever requested (playbook rule '
                      f'2b); the class list comes from /courses/:id/users')
    announcements = any(k == 'only_announcements' and v.lower() in ('true', '1') for k, v in query)
    if '/discussion_topics' in low and not announcements:
        raise Refused(f'{api}: discussions are student-authored prose and are never read (playbook rule 2b)')
    if low.endswith('/reports') or '/reports/' in low:
        raise Refused(f'{api}: quiz reports are made by a write this tool cannot send (playbook rule 1); '
                      f'use /quizzes/:id/statistics for the class-level picture')
    if 'comments' in low:
        raise Refused(f'{api}: comments are student-authored prose and are never read (playbook rule 2b)')
    bad = sorted({v for k, v in query if k in ('include[]', 'include') and v in REFUSED_INCLUDES})
    if bad:
        raise Refused(f'include {", ".join(bad)}: contact details, profiles and comments are never '
                      f'requested (playbook rule 2b: names and ids only)')
    for pattern in ALLOWED:
        m = pattern.fullmatch(api)
        if m:
            return api, query, m.groupdict().get('cid')
    raise Refused(f'{api} is not on the instructor analytics surface (docs/canvas-playbook.md); tell the '
                  f'instructor plainly that this is outside what course insights can look at')


def _remember_submissions(api: str, data: object) -> None:
    if not QUIZ_SUBMISSIONS.fullmatch(api) or not isinstance(data, dict):
        return
    for row in data.get('quiz_submissions') or []:
        if isinstance(row, dict) and row.get('id') is not None:
            _LISTED_SUBMISSIONS.add(str(row['id']))


def _pairs(params: dict | None) -> list[tuple[str, str]]:
    out = []
    for k, v in (params or {}).items():
        for item in (v if isinstance(v, (list, tuple)) else [v]):
            # Canvas reads booleans as lowercase words; str(True) would be ignored.
            out.append((k, str(item).lower() if isinstance(item, bool) else str(item)))
    return out


def _require_instructor() -> None:
    try:
        role = json.loads((ROOT / 'state' / 'auth.json').read_text(encoding='utf-8')).get('role')
    except FileNotFoundError:
        raise CanvasError('no connection record on this copy: run /course-init first') from None
    except (OSError, json.JSONDecodeError) as e:
        raise CanvasError(f'the connection record could not be read ({e}); run /course-init to redo it') from None
    if role != 'instructor':
        raise Refused(f'course insights run only for an instructor, and this copy is connected as '
                      f'{role or "unknown"} (skill rule I1)')


def _raw_dir() -> Path:
    try:
        return Path(canvas_http.scratch_dir()) / 'raw'
    except ValueError as e:
        raise CanvasError(f'{e} (skill rule I3)') from None


def _fetch(url: str, token: str, api: str, optional: bool) -> tuple[object, str | None]:
    """(one page, its next link) through canvas_http: GET only, the bearer unredirected and only to the
    Canvas address, the playbook's backoff, outages retried on the same ladder."""
    try:
        data, headers = canvas_http.get_json(url, base=_base(), token=token, timeout=TIMEOUT,
                                             accept='application/json', retry_network=True,
                                             retry_cap=RETRY_AFTER_CAP)
        return data, canvas_http.next_link(headers.get('Link'))
    except urllib.error.HTTPError as e:
        if e.throttled:
            raise CanvasError(f'Canvas kept refusing {api} after {MAX_ATTEMPTS} attempts') from None
        detail = canvas_http.detail(e)
        # Canvas answers 401 both for a dead key and for a missing permission; only the first carries
        # WWW-Authenticate (playbook gotcha 5), and only the first is fixed by /course-init.
        if canvas_http.dead_key(e):
            raise CanvasError('Canvas did not accept the connection (401): the access key may have '
                              'expired or been revoked; route to /course-init') from None
        if optional and e.code in (401, 403, 404):
            print(f'[canvas] {api}: Canvas answered {e.code}; treated as unavailable', file=sys.stderr)
            return None, None
        if e.code in (401, 403):
            raise CanvasError(f'Canvas refused {api} ({e.code}: {detail or "no detail given"}): this account\'s '
                              f'role in the course is not allowed to see it. The connection itself works, '
                              f'so /course-init will not help') from None
        raise CanvasError(f'Canvas answered {e.code} for {api}: {detail or "no detail given"}') from None
    except canvas_http.NotJson:
        raise CanvasError(f'Canvas sent something other than JSON for {api}; is the Canvas address in the '
                          f'connection settings the Canvas address itself?') from None
    except canvas_http.NETWORK_ERRORS as e:
        raise CanvasError(f'Canvas unreachable for {api} ({canvas_http.reason(e)}); check the '
                          f'network and the Canvas address in the connection settings') from None


def _merge(acc: object, page: object, api: str) -> object:
    if acc is None:
        return page
    if isinstance(acc, list) and isinstance(page, list):
        return acc + page
    if isinstance(acc, dict) and isinstance(page, dict):
        for k, v in page.items():
            if isinstance(v, list) and isinstance(acc.get(k), list):
                acc[k].extend(v)
            else:
                acc.setdefault(k, v)
        return acc
    raise CanvasError(f'pages of {api} came back in different shapes; stopped rather than guess')


def _drop_for(api: str) -> frozenset[str]:
    if api.endswith('/submissions'):
        return PERSONAL_FIELDS | PROSE_FIELDS
    if api.endswith('/statistics'):
        # Statistics list the names behind every answer; names come from the roster, never from here.
        return PERSONAL_FIELDS | {'user_names'}
    return PERSONAL_FIELDS


def _scrub(node: object, drop: frozenset[str]) -> object:
    if isinstance(node, dict):
        return {k: _scrub(node=v, drop=drop) for k, v in node.items() if k not in drop}
    if isinstance(node, list):
        return [_scrub(node=v, drop=drop) for v in node]
    return node


def _cell(value: object) -> object:
    # A student chooses their own display name; one that starts like a formula would run when the
    # instructor opens the table in a spreadsheet, so text cells are defused with a leading quote.
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return f"'{value}"
    return value


if __name__ == '__main__':
    if sys.argv[1:] == ['run-folder']:
        # where the analysis script goes: <scratch>/course-insights, created private, never inside the repo
        try:
            folder = Path(canvas_http.scratch_dir()) / 'course-insights'
        except ValueError as e:
            sys.exit(str(e))
        folder.mkdir(mode=0o700, exist_ok=True)
        print(json.dumps({'run_folder': str(folder), 'tools': str(Path(__file__).resolve().parent)}))
        sys.exit(0)
    if sys.argv[1:] != ['delete-raw']:
        print('usage: python3 .eduard/tools/canvas.py run-folder | delete-raw', file=sys.stderr)
        sys.exit(2)
    try:
        print(json.dumps({'deleted': delete_raw()}))
    except CanvasError as e:
        sys.exit(str(e))
