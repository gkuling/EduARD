"""The one Canvas HTTP layer of the shipped tools: GET only, by construction; loaded by path, never run.

crawl.py (atlas-build), sync.py (graph-update), read_source.py (course-explain), atlas-fetch.py
(course-init), canvas.py (course-insights) and publish.py (atlas-publish) load this file with
importlib, the way they load extract.py, and build no request of their own except publish.py's
sanctioned POST and PUT, which stay in publish.py. What lives here is everything they used to
carry each in a copy: the connection settings, the TLS context, the bearer rule, the throttle
detection, the backoff, the paging loop and the Link header, so docs/canvas-playbook.md is
implemented once.

    canvas_http = <load by path>('.eduard/tools/canvas_http.py')
    base, course = canvas_http.connection()
    token = canvas_http.credential()
    body, headers = canvas_http.get_bytes(url, base=base, token=token)
    data, headers = canvas_http.get_json(url, base=base, token=token)
    for page, headers in canvas_http.pages(url, base=base, token=token): ...

Two ways in, chosen by `mode` in state/auth.json, and the same answers either way:
- `browser`: the sign-in window (browser.py beside this file). `credential()` returns WINDOW, and a read
  of the Canvas address goes through the window as the person signed in there. No access key exists.
- `token`: an access key from the operating system's secure storage, sent as a bearer. `credential()`
  returns the key. The instructor tools (crawl.py, canvas.py, publish.py) ask for `token()` outright.

Each tool keeps its own allowlist of the reads it makes (its `_vet`), because the surfaces differ
(a build's listings, an answer's four reads, the instructor analytics surface); what every tool
shares is below. The playbook rules this file enforces:
- rule 5 and gotcha 4: the bearer is attached as an unredirected header, and only to the course's
  Canvas address (`on_base`); a download address on another host is fetched bare and must be https.
  `urllib.request.Request(url, method='GET')` in `open_get` is the only request this file builds.
- backoff: 429, 5xx and a 403 whose body says Rate Limit Exceeded are retried, Retry-After first
  (seconds or an HTTP date), else 2, 4, 8, 16 s, five attempts in all. An HTTPError that escapes
  carries `throttled` (True when the throttle outlasted the retries, so a caller never reads it as
  a refusal) and `body` (its first 4000 bytes, for a detail line).
- pagination: `pages` follows `rel="next"`, stops a next link that leaves the Canvas address
  (OffBase) and stops at the 50-page cap (PageCap), each as an exception the caller turns into
  its own policy: report and keep what was read, or refuse to go on.
- gotcha 5: `dead_key` tells a refused access key (401 with WWW-Authenticate) or a signed-out
  window (SignedOut) from a missing permission. Only those two are fixed by connecting again, and
  `reconnect()` names the fix for the mode in use.
- GET only holds through the window too: browser.py offers one read, `get`, and nothing that writes.

Gotchas:
- Messages never carry a query string: a file download url holds an access verifier. `where(url)`
  is the path to name in a message.
- The token is never printed, logged or put in an exception; errors carry the url's path only.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import datetime
import email.utils
import http.client
import io
import json
import os
import importlib.util
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
ATTEMPTS = 5            # the playbook's backoff: five attempts at most
BACKOFF_CAP = 20.0      # seconds; the playbook's cap on the 2, 4, 8, 16 ladder and on Retry-After
MAX_PAGES = 50          # the playbook's pagination cap per listing
PER_PAGE = 100
DETAIL_BYTES = 4000     # of an error body: enough for Canvas's JSON errors, never a whole page
NETWORK_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError)
# urllib wraps only connect-time errors in URLError: a connection dropped mid-answer arrives bare
# (RemoteDisconnected, ConnectionResetError, IncompleteRead), which OSError and HTTPException cover.


def connection() -> tuple[str, str]:
    """(base, course) from state/auth.json, which /course-init writes. CANVAS_BASE_URL and CANVAS_COURSE_ID
    in the environment win over the file: a maintainer's testing hook, never a user-facing step."""
    try:
        with open(os.path.join(ROOT, 'state', 'auth.json'), encoding='utf-8') as fh:
            saved = json.load(fh)
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    base = os.environ.get('CANVAS_BASE_URL') or saved.get('canvas_base_url') or ''
    course = os.environ.get('CANVAS_COURSE_ID') or saved.get('course_id') or ''
    return str(base).strip().rstrip('/'), str(course).strip()


def token() -> str:
    """The person's access key: CANVAS_TOKEN when a maintainer sets it, else the operating system's secure
    storage through token_store.py beside this file. '' when neither has one: route to /course-init."""
    if os.environ.get('CANVAS_TOKEN'):
        return os.environ['CANVAS_TOKEN']
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        'ca_token_store', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'token_store.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.get()


WINDOW = '<the sign-in window>'     # credential()'s answer in browser mode; never sent anywhere
_BROWSER = None


def mode() -> str:
    """How this copy reaches Canvas, from state/auth.json: 'browser' (the sign-in window), 'token' (an
    access key), or '' before /course-init has connected. CANVAS_TOKEN in the environment means 'token'."""
    if os.environ.get('CANVAS_TOKEN'):
        return 'token'
    try:
        with open(os.path.join(ROOT, 'state', 'auth.json'), encoding='utf-8') as fh:
            saved = json.load(fh)
    except (OSError, ValueError):
        return ''
    return str(saved.get('mode') or '') if isinstance(saved, dict) else ''


def credential() -> str:
    """What to pass as `token` to every read below: WINDOW when this copy reads through the sign-in
    window, else the access key. '' when there is neither: route to /course-init."""
    return WINDOW if mode() == 'browser' else token()


def reconnect() -> str:
    """The fix to name when `dead_key` is true, for the mode in use."""
    if mode() == 'browser':
        return 'sign in again: run `connect.py signin` and ask the person to sign in to Canvas in the window it opens'
    return 'run /course-init'


def browser():
    """browser.py beside this file, loaded once and only when a read goes through the window."""
    global _BROWSER
    if _BROWSER is None:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            'ca_browser', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'browser.py'))
        _BROWSER = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_BROWSER)
    return _BROWSER


def scratch_dir(path: str | None = None) -> str:
    """The one place fetched course bytes may land for a moment (AGENTS.md rule 4): the given folder or
    CA_SCRATCH (a session scratchpad, when the program provides one), else a `eduard` folder in the
    system's per-user temporary folder, created private. Never inside this repo: ValueError then."""
    chosen = path or os.environ.get('CA_SCRATCH') or os.path.join(tempfile.gettempdir(), 'eduard')
    if not (path or os.environ.get('CA_SCRATCH')):
        os.makedirs(chosen, mode=0o700, exist_ok=True)
    real = os.path.realpath(os.path.expanduser(chosen))
    if not os.path.isdir(real):
        raise ValueError(f'the scratch folder {chosen} is not a folder')
    root = os.path.realpath(ROOT)
    try:
        inside = os.path.normcase(os.path.commonpath([real, root])) == os.path.normcase(root)
    except ValueError:      # Windows: different drives share no path, so it cannot be inside
        inside = False
    if inside:
        raise ValueError('the scratch folder is inside this repo, where fetched course content is never written '
                         '(rule 4); leave it unset to use the system temporary folder')
    return real


def tls_context() -> ssl.SSLContext:
    """A python.org build ships no certificate bundle, so every https check fails with
    CERTIFICATE_VERIFY_FAILED; the system's bundle is used then (SSL_CERT_FILE also works)."""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():
        for bundle in ('/etc/ssl/cert.pem', '/etc/ssl/certs/ca-certificates.crt', '/etc/pki/tls/certs/ca-bundle.crt'):
            if os.path.exists(bundle):
                ctx.load_verify_locations(bundle)
                break
    return ctx


urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context())))


def reason(e: BaseException) -> str:
    """A network error as one printable line, with the fix when the Python has no certificates."""
    r = str(getattr(e, 'reason', e))
    if 'CERTIFICATE_VERIFY_FAILED' in r:
        r += (" (this Python cannot check Canvas's identity: it has no certificate bundle. Run the 'Install "
              "Certificates.command' that came with it, or set SSL_CERT_FILE to the system bundle, "
              '/etc/ssl/cert.pem on a Mac)')
    return r


def where(url: str) -> str:
    """The part of a url a message may name: its path, never its query (a download verifier)."""
    return urllib.parse.urlsplit(url).path


def on_base(url: str, base: str) -> bool:
    """Whether the bearer may go with a request: same scheme and host as the course's Canvas address."""
    u, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(base)
    return (u.scheme, u.netloc.lower()) == (b.scheme, b.netloc.lower())


def api_url(base: str, path: str, params: dict | None = None) -> str:
    """`<base>/api/v1<path>` with the query encoded; list values repeat the key (Canvas's include[] style)."""
    url = f'{base}/api/v1{path}'
    return f'{url}?{urllib.parse.urlencode(params, doseq=True)}' if params else url


def next_link(link: str | None) -> str | None:
    """The rel="next" url of a Link header, or None on the last page."""
    for part in (link or '').split(','):
        if 'rel="next"' in part:
            return part[part.find('<') + 1:part.find('>')]
    return None


class SignedOut(urllib.error.HTTPError):
    """Canvas does not know the person in the sign-in window: the window is closed, or its session has
    ended. A 401 HTTPError, so a caller that already handles a refused key handles this the same way."""

    def __init__(self, url: str, headers=None, body: bytes = b''):
        super().__init__(url, 401, 'signed out', headers if headers is not None else http.client.HTTPMessage(),
                         io.BytesIO(body))


def dead_key(e: urllib.error.HTTPError) -> bool:
    """Canvas answers 401 both for a refused access key and for a missing permission; only the first
    carries WWW-Authenticate (playbook gotcha 5). That and a signed-out window are the two cases that
    connecting again fixes; `reconnect()` says how."""
    return isinstance(e, SignedOut) or (e.code == 401 and bool(e.headers.get('WWW-Authenticate')))


def throttled(e: urllib.error.HTTPError) -> bool:
    """Canvas throttles with 429, and also with 403 "Rate Limit Exceeded" (playbook, backoff): that 403
    is a pause to wait out, never a refusal. Reads the body once, into `e.body`, for a detail line."""
    if not hasattr(e, 'body'):
        try:
            e.body = e.read(DETAIL_BYTES) or b''
        except (OSError, http.client.HTTPException):
            e.body = b''
    if e.code == 429 or e.code >= 500:
        return True
    return e.code == 403 and b'rate limit' in e.body.lower()


def detail(e: urllib.error.HTTPError) -> str:
    """Canvas's own message for a refusal, from the body `throttled` read; empty when it gave none."""
    text = getattr(e, 'body', b'').decode('utf-8', 'replace')
    try:
        errors = json.loads(text).get('errors')
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            return str(errors[0].get('message', ''))[:200]
    except (ValueError, AttributeError):
        pass
    return text[:200]


def retry_after(value: str | None, attempt: int, cap: float = BACKOFF_CAP) -> float:
    """Seconds to wait before attempt + 1. Retry-After may be seconds or an HTTP date (proxies in front
    of Canvas send the date form); absent or unreadable means the playbook's 2, 4, 8, 16 s ladder
    (`attempt` counts from 1). Both are capped: a misbehaving proxy must not stall a run for hours."""
    try:
        secs = float(value)
    except (TypeError, ValueError):
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return float(min(2 ** attempt, cap))
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
        secs = (when - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    return max(0.0, min(secs, cap))


def _window_get(url: str, base: str, timeout: int, accept: str | None):
    """One GET through the sign-in window, shaped like urllib's: the answer open for reading, or the
    HTTPError urllib would have raised, so the backoff and every caller treat both ways in alike."""
    try:
        resp = browser().get(url, base=base, accept=accept, timeout=timeout)
    except browser().NoWindow:
        raise SignedOut(url) from None
    if resp.status < 400:
        return resp
    body = resp.read(DETAIL_BYTES)
    resp.close()
    if resp.status == 401 and (resp.headers.get('WWW-Authenticate') or b'"unauthenticated"' in body):
        raise SignedOut(url, resp.headers, body)
    raise urllib.error.HTTPError(url, resp.status, 'refused', resp.headers, io.BytesIO(body))


def open_get(url: str, *, base: str, token: str, timeout: int = 60, accept: str | None = None,
             retry_network: bool = False, retry_cap: float = BACKOFF_CAP) -> http.client.HTTPResponse:
    """One GET, retried per the playbook's backoff, returned open for the caller to read (a download
    streams through it). The only request this file builds; with `token` WINDOW, a read of the Canvas
    address is the one read browser.py offers instead, and no header is built at all.

    The bearer goes as an unredirected header, and only when the url is on `base`: urllib copies
    ordinary headers onto a redirect to any host (playbook gotcha 4), and a file download address may
    sit on Canvas's storage host, where it is fetched bare. An address off the base that is not https
    is refused before anything is sent.

    Raises the last urllib.error.HTTPError when Canvas refuses (with `throttled` and `body` set), or
    the network error when Canvas cannot be reached; with `retry_network`, outages are retried on the
    same ladder (a build with parallel readers wants that; a read inside a student's question does not).
    """
    parts = urllib.parse.urlsplit(url)
    auth = on_base(url, base)
    if not auth and parts.scheme != 'https':
        raise PermissionError(f'refusing {parts.netloc}{parts.path}: an address off the Canvas address must be https')
    for attempt in range(1, ATTEMPTS + 1):
        req = urllib.request.Request(url, method='GET')
        if accept:
            req.add_header('Accept', accept)
        if auth and token != WINDOW:
            # never headers= or add_header for the bearer: both travel across a redirect (gotcha 4)
            req.add_unredirected_header('Authorization', f'Bearer {token}')
        try:
            if auth and token == WINDOW:
                return _window_get(url, base, timeout, accept)
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            busy = throttled(e)
            e.throttled = busy
            if busy and attempt < ATTEMPTS:
                e.close()
                time.sleep(retry_after(e.headers.get('Retry-After'), attempt, retry_cap))
                continue
            raise
        except NETWORK_ERRORS:
            if retry_network and attempt < ATTEMPTS:
                time.sleep(retry_after(None, attempt, retry_cap))
                continue
            raise
    raise AssertionError('unreachable: the loop returns or raises')


def get_bytes(url: str, *, base: str, token: str, limit: int | None = None,
              **kw) -> tuple[bytes, http.client.HTTPMessage]:
    """(body, headers) of one GET. `limit` stops reading one byte past that size, so a caller can tell
    an oversized download by `len(body) > limit` without holding the whole of it."""
    with open_get(url, base=base, token=token, **kw) as resp:
        body = resp.read() if limit is None else resp.read(limit + 1)
        return body, resp.headers


class NotJson(Exception):
    """Canvas answered with something other than JSON: a sign-in or maintenance page, or a wrong address."""


def get_json(url: str, *, base: str, token: str, **kw) -> tuple[object, http.client.HTTPMessage]:
    """(parsed JSON, headers) of one GET; Canvas's `while(1);` guard prefix is dropped when present."""
    body, headers = get_bytes(url, base=base, token=token, **kw)
    try:
        text = body.decode('utf-8')
        return json.loads(text[9:] if text.startswith('while(1);') else text), headers
    except ValueError:
        raise NotJson(f'Canvas sent something other than JSON for {where(url)}') from None


class OffBase(Exception):
    """A next link pointed off the Canvas address; the listing stopped there (playbook rule 5)."""

    def __init__(self, url: str, netloc: str):
        super().__init__(f'Canvas pointed the next page of {where(url)} at {netloc}')
        self.netloc = netloc


class PageCap(Exception):
    """A listing ran past the playbook's cap; what was read so far is in `pages`."""

    def __init__(self, url: str, pages: int):
        super().__init__(f'{where(url)} runs past {pages} pages')
        self.pages = pages


def pages(url: str, *, base: str, token: str, max_pages: int = MAX_PAGES, pause: float = 0.05, **kw):
    """Every page of one listing as (parsed JSON, headers), following rel="next" (playbook, pagination).

    Raises OffBase when a next link leaves the Canvas address and PageCap after `max_pages` pages
    with more to come, after yielding what was read; the caller decides whether a partial listing is
    reported and kept or refused. HTTPError and NotJson pass through from the page that failed.
    """
    for _ in range(max_pages):
        data, headers = get_json(url, base=base, token=token, **kw)
        yield data, headers
        url = next_link(headers.get('Link'))
        if not url:
            return
        if not on_base(url, base):
            raise OffBase(url, urllib.parse.urlsplit(url).netloc)
        time.sleep(pause)   # a small courtesy between pages of a long listing
    raise PageCap(url, max_pages)
