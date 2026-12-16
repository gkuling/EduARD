"""The Canvas checks and connection settings of /course-init; run by the assistant, never by users.

    python .eduard/tools/connect.py check-address <address>   # is it Canvas? saves it when it is
    python .eduard/tools/connect.py signin [seconds]          # open the sign-in window, wait for the person
    python .eduard/tools/connect.py status                    # is the window open, is the person signed in
    python .eduard/tools/connect.py open <address>            # show the person a Canvas page, in that window
    python .eduard/tools/connect.py signout                   # close the window; its Canvas session ends
    python .eduard/tools/connect.py whoami                    # does the connection work, and as whom
    python .eduard/tools/connect.py courses [completed]       # the person's active (or completed) courses
    python .eduard/tools/connect.py course                    # the chosen course and the person's own role types
    python .eduard/tools/connect.py save key=value key:=json  # merge fields into state/auth.json
    python .eduard/tools/connect.py scratch                   # the scratchpad folder, when the program names none

(`py` or `python` in place of python3 on Windows: whichever /course-init found and saved as `python`.)

One plain command per check, the same in zsh, Git Bash and PowerShell. Every request goes through
canvas_http.py (GET only). In browser mode the reads go through the sign-in window (browser.py), where the
person signs in themselves and no key exists; in token mode the key comes from the operating system's
secure storage, goes only to the Canvas address and is never printed.
Output is one JSON object on stdout; only the fields named below ever leave Canvas's answer, so no other
enrollment or profile field enters the conversation.

Exit codes: 0 answered (check the JSON), 2 usage or nothing configured yet.
- check-address: {"canvas": bool, "address": "<normalized>"}; saved into state/auth.json only when true.
- signin: waits up to `seconds` (90 when not given, which fits inside a command's two-minute limit) and
  answers {"signed_in": true, "id", "name"} after saving `mode: "browser"`, or {"signed_in": false,
  "window": "open"|"closed", "opened": bool}: the person is still signing in, so ask them to finish and run
  it again. {"signed_in": false, "error": "no_browser"|"no_window", "detail"} when no window could open.
  It only opens the window and waits. The person does the signing in (AGENTS.md rule 1).
- status: {"mode", "window": "open"|"closed", "signed_in": bool}. Opens nothing.
- open: {"opened": true, "started": bool, "signed_in": bool}: the page is in a new tab of the window, for
  the person to look at; `started` says the window was closed and has just opened on that page, and
  `signed_in: false` that Canvas will ask them to sign in before it shows it. {"opened": false, "error":
  "off_canvas"|"no_browser"|"no_window", "detail"} otherwise: only an https address on the saved Canvas
  address is opened, so anything else is given as a link. Nothing on the page is read (AGENTS.md rule 1).
- signout: {"closed": bool}.
- whoami: {"connected": true, "id", "name"} or {"connected": false, "reason":
  "no_key"|"signed_out"|"refused"|"unreachable"}.
- courses: {"courses": [{"id", "name", "start_at", "end_at", "term"}]} or {"error": "<plain reason>"}.
- course: {"id", "name", "enrollment_types": [...]} or {"error": "<plain reason>"}.
- scratch: {"scratch": "<absolute path>"}: CA_SCRATCH when set, else `eduard` in the system's per-user
  temporary folder, created private; never inside the repo (AGENTS.md, "Scratchpad").
- save: {"saved": [<field names>]}; `key=value` stores a string, `key:=value` stores JSON (a number, true, null).

Gotchas:
- state/ is created private (0700) and auth.json written 0600; on Windows the per-user profile folder is
  the protection and chmod changes only the read-only bit, which is left alone.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.error
import urllib.parse

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
STATE = os.path.join(ROOT, 'state')
AUTH = os.path.join(STATE, 'auth.json')
TIMEOUT = 30


def _load(name: str):
    """A sibling tool as a module, without leaving a __pycache__ folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(f'ca_{name}', os.path.join(HERE, f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


canvas_http = _load('canvas_http')


def _out(obj: dict) -> int:
    print(json.dumps(obj, ensure_ascii=False))
    return 0


def _read_auth() -> dict:
    try:
        with open(AUTH, encoding='utf-8') as fh:
            saved = json.load(fh)
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def save(fields: dict) -> None:
    """Merge into state/auth.json, every other field kept; written whole through a temporary file."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    data = _read_auth()
    data.update(fields)
    tmp = f'{AUTH}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    os.replace(tmp, AUTH)
    if sys.platform != 'win32':
        os.chmod(STATE, 0o700)
        os.chmod(AUTH, 0o600)


def normalize(address: str) -> str:
    """`canvas.school.edu/courses/12?x` -> `https://canvas.school.edu`: https, host only."""
    address = address.strip()
    if '://' not in address:
        address = f'https://{address}'
    parts = urllib.parse.urlsplit(address)
    return f'https://{parts.netloc.lower()}' if parts.netloc else ''


def check_address(address: str) -> int:
    base = normalize(address)
    if not base:
        return _out({'canvas': False, 'address': address})
    # Unauthenticated, so nothing secret is sent: Canvas answers 401 with a JSON body that has "errors".
    try:
        canvas_http.get_json(canvas_http.api_url(base, '/users/self'), base='', token='', timeout=TIMEOUT)
        is_canvas = False       # a 200 for an anonymous caller is not Canvas
    except urllib.error.HTTPError as e:
        try:
            body = json.loads((e.read() or b'{}').decode('utf-8', 'replace'))
        except ValueError:
            body = {}
        is_canvas = e.code == 401 and isinstance(body, dict) and 'errors' in body
    except (canvas_http.NotJson, PermissionError, *canvas_http.NETWORK_ERRORS):
        is_canvas = False
    if is_canvas:
        save({'canvas_base_url': base})
    return _out({'canvas': is_canvas, 'address': base})


def _base_and_key() -> tuple[str, str]:
    base, _ = canvas_http.connection()
    return base, canvas_http.credential()


def _me(base: str, key: str) -> dict:
    """{"connected": true, "id", "name"}, or why not; the only fields of /users/self that ever leave."""
    try:
        me, _ = canvas_http.get_json(canvas_http.api_url(base, '/users/self'), base=base, token=key, timeout=TIMEOUT)
    except canvas_http.SignedOut:
        return {'connected': False, 'reason': 'signed_out'}
    except urllib.error.HTTPError:
        return {'connected': False, 'reason': 'refused'}
    except (canvas_http.NotJson, *canvas_http.NETWORK_ERRORS):
        return {'connected': False, 'reason': 'unreachable'}
    me = me if isinstance(me, dict) else {}
    return {'connected': True, 'id': me.get('id'), 'name': me.get('name')}


def signin(seconds: float) -> int:
    base, _ = canvas_http.connection()
    if not base:
        print('connect: no Canvas address is saved yet (check-address first)', file=sys.stderr)
        return 2
    browser = canvas_http.browser()
    try:
        state = browser.signin(base, seconds)
    except browser.NoBrowser as e:
        return _out({'signed_in': False, 'error': 'no_browser', 'detail': str(e)})
    except OSError as e:
        return _out({'signed_in': False, 'error': 'no_window', 'detail': str(e)})
    if state['signed_in']:
        me = _me(base, canvas_http.WINDOW)
        if me['connected']:
            save({'mode': 'browser'})
            return _out({'signed_in': True, 'id': me['id'], 'name': me['name']})
    return _out({'signed_in': False, 'window': 'open' if state['window'] else 'closed', 'opened': state['opened']})


def status() -> int:
    base, _ = canvas_http.connection()
    if not base:
        print('connect: no Canvas address is saved yet (check-address first)', file=sys.stderr)
        return 2
    state = canvas_http.browser().status(base)
    return _out({'mode': canvas_http.mode(), 'window': 'open' if state['window'] else 'closed',
                 'signed_in': state['signed_in']})


def open_page(url: str) -> int:
    base, _ = canvas_http.connection()
    if not base:
        print('connect: no Canvas address is saved yet (check-address first)', file=sys.stderr)
        return 2
    browser = canvas_http.browser()
    try:
        state = browser.show(url, base=base)
    except PermissionError as e:
        return _out({'opened': False, 'error': 'off_canvas', 'detail': str(e)})
    except browser.NoBrowser as e:
        return _out({'opened': False, 'error': 'no_browser', 'detail': str(e)})
    except (browser.NoWindow, OSError) as e:
        return _out({'opened': False, 'error': 'no_window', 'detail': str(e)})
    return _out({'opened': True, 'started': state['started'], 'signed_in': state['signed_in']})


def signout() -> int:
    return _out({'closed': canvas_http.browser().stop()})


def whoami() -> int:
    base, key = _base_and_key()
    if not base:
        print('connect: no Canvas address is saved yet (check-address first)', file=sys.stderr)
        return 2
    if not key:
        return _out({'connected': False, 'reason': 'no_key'})
    return _out(_me(base, key))


def courses(state: str = 'active') -> int:
    base, key = _base_and_key()
    if not (base and key):
        return _out({'error': 'not connected yet'})
    rows = []
    try:
        url = canvas_http.api_url(base, '/courses', {'enrollment_state': state, 'include[]': ['term'],
                                                     'per_page': canvas_http.PER_PAGE})
        for page, _ in canvas_http.pages(url, base=base, token=key, timeout=TIMEOUT):
            for c in page if isinstance(page, list) else []:
                if isinstance(c, dict) and c.get('name'):
                    term = c.get('term') if isinstance(c.get('term'), dict) else {}
                    rows.append({'id': c.get('id'), 'name': c.get('name'), 'start_at': c.get('start_at'),
                                 'end_at': c.get('end_at'), 'term': term.get('name')})
    except (urllib.error.HTTPError, canvas_http.NotJson, canvas_http.OffBase, canvas_http.PageCap,
            *canvas_http.NETWORK_ERRORS) as e:
        return _out({'error': canvas_http.reason(e)})
    return _out({'courses': rows})


def course() -> int:
    base, cid = canvas_http.connection()
    key = canvas_http.credential()
    if not (base and cid and key):
        return _out({'error': 'no course chosen yet, or not connected'})
    try:
        c, _ = canvas_http.get_json(canvas_http.api_url(base, f'/courses/{cid}', {'include[]': ['term']}),
                                    base=base, token=key, timeout=TIMEOUT)
    except (urllib.error.HTTPError, canvas_http.NotJson, *canvas_http.NETWORK_ERRORS) as e:
        return _out({'error': canvas_http.reason(e)})
    c = c if isinstance(c, dict) else {}
    types = sorted({e.get('type') for e in c.get('enrollments') or [] if isinstance(e, dict) and e.get('type')})
    return _out({'id': c.get('id'), 'name': c.get('name'), 'enrollment_types': types})


def main(argv: list[str]) -> int:
    command, args = (argv[1], argv[2:]) if len(argv) > 1 else ('', [])
    if command == 'check-address' and len(args) == 1:
        return check_address(args[0])
    if command == 'scratch' and not args:
        try:
            return _out({'scratch': canvas_http.scratch_dir()})
        except ValueError as e:
            print(f'connect: {e}', file=sys.stderr)
            return 2
    if command == 'courses' and args in ([], ['active'], ['completed']):
        return courses(*args)
    if command in ('whoami', 'course', 'status', 'signout') and not args:
        return {'whoami': whoami, 'course': course, 'status': status, 'signout': signout}[command]()
    if command == 'open' and len(args) == 1:
        return open_page(args[0])
    if command == 'signin' and (not args or (len(args) == 1 and args[0].isdigit())):
        return signin(float(args[0]) if args else 90)
    if command == 'save' and args and all('=' in a and a.split('=', 1)[0].rstrip(':') for a in args):
        fields = {}
        try:
            for a in args:
                k, v = a.split('=', 1)
                fields[k.rstrip(':')] = json.loads(v) if k.endswith(':') else v
        except ValueError:
            print(f'connect: {a} is not valid JSON after :=', file=sys.stderr)
            return 2
        save(fields)
        return _out({'saved': sorted(fields)})
    print(__doc__.split('\n\n')[1], file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
