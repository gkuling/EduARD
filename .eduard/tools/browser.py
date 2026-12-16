"""The sign-in window: a Chromium browser the tools open on a profile of their own in state/browser/,
and the only file that talks to it; loaded by path, never run.

The person signs in to Canvas in that window the way they always do. From then on canvas_http.py reads
Canvas through it, as that person: no access key is made, stored or sent, and the session cookie never
leaves the browser. connect.py's `signin`, `status`, `open` and `signout` are the commands.

    browser = <load by path>('.eduard/tools/browser.py')
    browser.signin(base, seconds)   # open the window if needed, wait until Canvas answers as the person
    browser.status(base)            # {'window': bool, 'signed_in': bool}
    resp = browser.get(url, base=base, accept=None, timeout=60)   # .status .headers .read(n) .close()
    browser.show(url, base=base)    # put a Canvas page in front of the person, in a new tab
    browser.stop()                  # close the window; the Canvas session ends with it

What this file does, and nothing else:
- GET only, by construction. An address under /api/ is read by a `fetch` with no method, inside a tab that
  is on the Canvas address (`_FETCH`). Any other Canvas address, a file download, is read by the browser's
  own loader (`Network.loadNetworkResource`), which can only load. Those two are the only reads here.
- It never clicks, types, reads a form or a cookie, or moves a tab the person opened. A script runs only
  in a tab on the Canvas address, and never on a path under /login (AGENTS.md rule 1).
- `show` opens a page for the person to look at and does nothing more: no script runs in it and nothing
  on it is read. To Canvas it is a visit by the person, like any link they click.
- An address off the Canvas address is refused: canvas_http.py fetches those bare, as it always has.
- Nothing is written to disk. A file streams over the control channel into memory.

Gotchas:
- The control channel is a port on 127.0.0.1 that the browser picks (`--remote-debugging-port=0`) and
  writes to state/browser/DevToolsActivePort. Other software running as the same person could use it
  while the window is open, so the window holds nothing but Canvas.
- Chromium refuses the channel on a person's everyday profile, which is why the window has its own and
  the person signs in there. Closing the window ends the Canvas session.
- Canvas prefixes JSON with `while(1);` for a signed-in browser. `_Window.api` drops it, so every caller
  gets the same body an access key would have got.
- Each thread keeps one connection (sync.py reads in parallel). It uses a tab the person has on Canvas,
  else a hidden tab of its own on /api/v1/users/self, which is on the Canvas address signed in or not.
  Tabs on that path are this file's and are never borrowed by another process.
- The WebSocket handshake sends no Origin header, which is what lets the browser accept it.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import atexit
import base64
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
PROFILE = os.path.join(ROOT, 'state', 'browser')
PORT_FILE = os.path.join(PROFILE, 'DevToolsActivePort')
OWN_PATH = '/api/v1/users/self'     # the page of a tab this file opens for itself, and the sign-in check
START_WAIT = 30                     # seconds for a new window to open its control channel
POLL = 2                            # seconds between sign-in checks while the person signs in
CHUNK = 1 << 20                     # bytes asked of the browser per read of a file
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 127.0.0.1 never goes through a proxy

# First found wins. Any Chromium browser works; these are the ones a student laptop is likely to have.
_MAC = ['Google Chrome', 'Microsoft Edge', 'Brave Browser', 'Chromium']
_WIN = [r'Google\Chrome\Application\chrome.exe', r'Microsoft\Edge\Application\msedge.exe',
        r'BraveSoftware\Brave-Browser\Application\brave.exe', r'Chromium\Application\chrome.exe']
_LINUX = ['google-chrome', 'google-chrome-stable', 'microsoft-edge', 'brave-browser', 'chromium', 'chromium-browser']

# The one script this file runs in a page: a GET (fetch's default) of an address on the page's own site.
_FETCH = ("(async()=>{try{const r=await fetch(%s,{credentials:'same-origin',headers:{Accept:%s},"
          "signal:AbortSignal.timeout(%d)});const h={};r.headers.forEach((v,k)=>{h[k]=v});"
          "return {status:r.status,headers:h,body:await r.text()}}catch(e){return {error:String(e)}}})()")
_WHERE = "location.origin+' '+document.readyState"


class NoBrowser(Exception):
    """No Chromium browser is installed where this file looks."""


class NoWindow(Exception):
    """The sign-in window is not open, so nobody is signed in."""


class Protocol(OSError):
    """The browser refused a control-channel command, or the tab went away under it. An OSError, so a
    read that breaks half way reaches canvas_http's callers as the network error they already handle."""


def find_browser() -> str:
    """The executable of an installed Chromium browser. CA_BROWSER names one outright (a maintainer's hook)."""
    found = []
    if os.environ.get('CA_BROWSER'):
        found.append(os.environ['CA_BROWSER'])
    if sys.platform == 'darwin':
        found += [f'{root}/{app}.app/Contents/MacOS/{app}' for app in _MAC
                  for root in ('/Applications', os.path.expanduser('~/Applications'))]
    elif os.name == 'nt':
        roots = [os.environ.get(v) for v in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA')]
        found += [os.path.join(root, rel) for rel in _WIN for root in roots if root]
    else:
        found += [p for p in (shutil.which(name) for name in _LINUX) if p]
    for path in found:
        if os.path.isfile(path):
            return path
    raise NoBrowser('no Chromium browser was found (Chrome, Edge, Brave or Chromium); one of them must be installed')


# --- the control channel ---------------------------------------------------------------------------

class _WS:
    """A minimal RFC 6455 client: masked text frames out, any frames in."""

    def __init__(self, url: str, timeout: float):
        u = urllib.parse.urlsplit(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        self.f = self.sock.makefile('rb')
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f'GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n'
                           f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                           'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        if b' 101 ' not in self.f.readline():
            raise OSError('the browser refused the control channel')
        while self.f.readline() not in (b'\r\n', b''):
            pass

    def _frame(self, opcode: int, data: bytes) -> None:
        n, mask = len(data), os.urandom(4)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack('>H', n)
        else:
            head += bytes([0x80 | 127]) + struct.pack('>Q', n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def send(self, text: str) -> None:
        self._frame(0x1, text.encode('utf-8'))

    def _read(self, n: int) -> bytes:
        data = self.f.read(n)
        if len(data) != n:
            raise OSError('the control channel closed')
        return data

    def recv(self) -> str:
        parts = []
        while True:
            b1, b2 = self._read(2)
            op, fin, n = b1 & 0x0F, b1 & 0x80, b2 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self._read(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self._read(8))[0]
            payload = self._read(n)
            if op == 0x9:                   # ping: answer it
                self._frame(0xA, payload)
            elif op == 0x8:
                raise OSError('the control channel closed')
            elif op != 0xA:
                parts.append(payload)
                if fin:
                    return b''.join(parts).decode('utf-8')

    def close(self) -> None:
        try:
            self.f.close()
            self.sock.close()
        except OSError:
            pass


class _Channel:
    """One connection to the whole browser; a tab is reached through it by its session id."""

    def __init__(self, ws_url: str, timeout: float = 30):
        self.ws, self.n, self.timeout = _WS(ws_url, timeout), 0, timeout

    def call(self, method: str, params: dict | None = None, session: str | None = None,
             timeout: float | None = None) -> dict:
        self.n += 1
        msg = {'id': self.n, 'method': method, 'params': params or {}}
        if session:
            msg['sessionId'] = session
        self.ws.sock.settimeout(timeout or self.timeout)
        self.ws.send(json.dumps(msg))
        while True:
            m = json.loads(self.ws.recv())
            if m.get('id') == self.n:       # anything else is an event; this file listens for none
                if 'error' in m:
                    raise Protocol(f"{method}: {m['error'].get('message')}")
                return m.get('result', {})

    def js(self, session: str, expr: str, timeout: float | None = None):
        r = self.call('Runtime.evaluate', {'expression': expr, 'awaitPromise': True, 'returnByValue': True},
                      session, timeout)
        if r.get('exceptionDetails'):
            raise Protocol('the page script failed: ' + str(r['exceptionDetails'].get('text')))
        return r.get('result', {}).get('value')

    def close(self) -> None:
        self.ws.close()


def _channel_url() -> str | None:
    """The control channel of the window when it is open, else None. The port file outlives a closed
    window, so the port is asked who it is, and it must be the browser that wrote the file."""
    try:
        with open(PORT_FILE, encoding='utf-8') as fh:
            lines = fh.read().split()
        port, path = int(lines[0]), lines[1]
        with _LOCAL.open(f'http://127.0.0.1:{port}/json/version', timeout=2) as r:
            ws = str(json.load(r).get('webSocketDebuggerUrl') or '')
    except (OSError, ValueError, IndexError, http.client.HTTPException):
        return None
    return f'ws://127.0.0.1:{port}{path}' if ws.endswith(path) else None


def running() -> bool:
    """Whether the sign-in window is open. One read of a small file and one local request; no Canvas call."""
    return _channel_url() is not None


def _connect() -> _Channel:
    url = _channel_url()
    if not url:
        raise NoWindow('the sign-in window is not open')
    try:
        return _Channel(url)
    except OSError:
        raise NoWindow('the sign-in window is not open') from None


# --- tabs ------------------------------------------------------------------------------------------

def _site(url: str) -> tuple[str, str]:
    u = urllib.parse.urlsplit(url)
    return u.scheme, u.netloc.lower()


def _pages(ch: _Channel) -> list[dict]:
    return [t for t in ch.call('Target.getTargets').get('targetInfos', []) if t.get('type') == 'page']


def _borrowable(page: dict, base: str) -> bool:
    """A tab the person has open on the Canvas address: not this file's own, and not a sign-in page."""
    url = page.get('url') or ''
    path = urllib.parse.urlsplit(url).path
    return _site(url) == _site(base) and path != OWN_PATH and not path.startswith('/login')


def _attach(ch: _Channel, target: str) -> str:
    return ch.call('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']


def _own_tab(ch: _Channel, base: str) -> tuple[str, str]:
    """(session, target) of a hidden tab of this process's own, on the Canvas address. A browser too old
    for `hidden` opens it in the background instead; either way `_Window.close` closes it."""
    params = {'url': base + OWN_PATH, 'background': True, 'hidden': True}
    try:
        target = ch.call('Target.createTarget', params)['targetId']
    except Protocol:
        del params['hidden']
        target = ch.call('Target.createTarget', params)['targetId']
    session = _attach(ch, target)
    want, deadline = '%s://%s' % _site(base), time.time() + 15
    while time.time() < deadline:
        try:
            origin, _, ready = str(ch.js(session, _WHERE)).partition(' ')
        except Protocol:        # the page is still being swapped in
            origin, ready = '', ''
        if origin == want and ready != 'loading':
            return session, target
        time.sleep(0.1)
    try:
        ch.call('Target.closeTarget', {'targetId': target})
    except (Protocol, OSError):
        pass
    raise OSError('the window could not open the Canvas address')


class Response:
    """What `get` returns: enough of an http.client.HTTPResponse for canvas_http's callers. A file's
    bytes are pulled from the browser as they are read, so a caller's size limit is honoured."""

    def __init__(self, status: int, headers: dict, body: bytes = b'', pull=None, done=None):
        self.status = status
        self.headers = http.client.HTTPMessage()
        for name, value in headers.items():
            # the body is already decoded and unprefixed, so its transport headers no longer describe it
            if name.lower() not in ('content-length', 'content-encoding', 'transfer-encoding'):
                for line in str(value).split('\n'):
                    self.headers[name] = line.strip()
        self._buf, self._pull, self._done = bytearray(body), pull, done

    def _more(self) -> bool:
        if not self._pull:
            return False
        data, eof = self._pull()
        self._buf += data
        if eof:
            self.close()
        return True

    def read(self, n: int | None = -1) -> bytes:
        if n is None or n < 0:
            while self._more():
                pass
            n = len(self._buf)
        else:
            while len(self._buf) < n and self._more():
                pass
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def close(self) -> None:
        done, self._pull, self._done = self._done, None, None
        if done:
            done()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class _Window:
    """One connection to the window and one tab on the Canvas address, kept by a thread for its reads."""

    def __init__(self, base: str, own: bool = False):
        self.ch, self.base, self.own_target = _connect(), base, None
        try:
            page = None if own else next((p for p in _pages(self.ch) if _borrowable(p, base)), None)
            if page:
                self.session = _attach(self.ch, page['targetId'])
            else:
                self.session, self.own_target = _own_tab(self.ch, base)
        except BaseException:
            self.ch.close()
            raise

    def api(self, url: str, accept: str | None, timeout: float) -> Response:
        r = self.ch.js(self.session, _FETCH % (json.dumps(url), json.dumps(accept or 'application/json'),
                                               int(timeout * 1000)), timeout + 10)
        if not isinstance(r, dict) or 'status' not in r:
            why = str(r.get('error') if isinstance(r, dict) else r)[:120]
            raise ConnectionError(f'the window could not reach Canvas ({why})')
        body = r.get('body') or ''
        return Response(int(r['status']), r.get('headers') or {},
                        (body[9:] if body.startswith('while(1);') else body).encode('utf-8'))

    def load(self, url: str, timeout: float) -> Response:
        ch, session = self.ch, self.session
        frame = ch.call('Page.getFrameTree', None, session)['frameTree']['frame']['id']
        res = ch.call('Network.loadNetworkResource', {
            'frameId': frame, 'url': url, 'options': {'disableCache': False, 'includeCredentials': True},
        }, session, timeout + 10)['resource']
        status, handle = int(res.get('httpStatusCode') or 0), res.get('stream')

        def done() -> None:
            if handle:
                try:
                    ch.call('IO.close', {'handle': handle}, session)
                except (Protocol, OSError):
                    pass

        if not status or (not res.get('success') and status < 400):
            done()
            raise ConnectionError(f"the window could not load it ({res.get('netErrorName') or 'no answer'})")

        def pull() -> tuple[bytes, bool]:
            c = ch.call('IO.read', {'handle': handle, 'size': CHUNK}, session, timeout + 10)
            data = c.get('data') or ''
            return (base64.b64decode(data) if c.get('base64Encoded') else data.encode('utf-8')), bool(c.get('eof'))

        return Response(status, res.get('headers') or {}, pull=pull if handle else None, done=done)

    def close(self) -> None:
        if self.own_target:
            try:
                self.ch.call('Target.closeTarget', {'targetId': self.own_target}, timeout=5)
            except (Protocol, OSError):
                pass
        self.ch.close()


_THREAD = threading.local()
_OPEN: list[_Window] = []
_LOCK = threading.Lock()


def _window(base: str, own: bool = False) -> _Window:
    w = getattr(_THREAD, 'window', None)
    if w is None or w.base != base:
        w = _Window(base, own)
        _THREAD.window = w
        with _LOCK:
            _OPEN.append(w)
    return w


def _drop() -> None:
    w = getattr(_THREAD, 'window', None)
    _THREAD.window = None
    if w is not None:
        with _LOCK:
            if w in _OPEN:
                _OPEN.remove(w)
        w.close()


@atexit.register
def _close_all() -> None:
    with _LOCK:
        windows, _OPEN[:] = list(_OPEN), []
    for w in windows:
        w.close()


# --- what canvas_http.py and connect.py call ---------------------------------------------------------

def get(url: str, *, base: str, accept: str | None = None, timeout: float = 60) -> Response:
    """One GET of an address on the Canvas address, as the person signed in to the window.

    Returns the answer whatever its status; canvas_http.py turns a refusal into its HTTPError. Raises
    NoWindow when the window is not open, and an OSError when Canvas cannot be reached through it. A tab
    that went away mid-read (the person moved on from that page) is tried once more in a tab of this
    file's own.
    """
    if _site(url) != _site(base) or _site(base)[0] != 'https':
        raise PermissionError(f'refusing {urllib.parse.urlsplit(url).netloc}: the window reads only the Canvas address')
    is_api = urllib.parse.urlsplit(url).path.startswith('/api/')
    for attempt in (1, 2):
        try:
            w = _window(base, own=attempt == 2)
            return w.api(url, accept, timeout) if is_api else w.load(url, timeout)
        except (socket.timeout, TimeoutError, ConnectionError):
            _drop()     # a late answer would be read as the next call's
            raise
        except (Protocol, OSError) as e:
            _drop()
            if attempt == 2:
                raise ConnectionError(f'the sign-in window stopped answering ({str(e)[:120]})') from None
    raise AssertionError('unreachable: the loop returns or raises')


def status(base: str) -> dict:
    """{'window': bool, 'signed_in': bool}: whether the window is open and Canvas knows the person in it."""
    try:
        w = _Window(base)
    except NoWindow:
        return {'window': False, 'signed_in': False}
    except (Protocol, OSError):
        return {'window': True, 'signed_in': False}
    try:
        return {'window': True, 'signed_in': w.api(base + OWN_PATH, None, 20).status == 200}
    except (Protocol, OSError):
        return {'window': True, 'signed_in': False}
    finally:
        w.close()


def start(base: str, url: str | None = None) -> None:
    """Open the window on the Canvas address, or on `url`, a page of it. Raises NoBrowser, or OSError when
    it will not start."""
    exe = find_browser()
    os.makedirs(PROFILE, mode=0o700, exist_ok=True)
    try:
        os.remove(PORT_FILE)
    except OSError:
        pass
    # detached, so the window outlives this command: 0x8 DETACHED_PROCESS, 0x200 CREATE_NEW_PROCESS_GROUP
    detach = {'creationflags': 0x00000008 | 0x00000200} if os.name == 'nt' else {'start_new_session': True}
    subprocess.Popen([exe, f'--user-data-dir={PROFILE}', '--remote-debugging-port=0', '--no-first-run',
                      '--no-default-browser-check', url or base + '/'],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detach)
    deadline = time.time() + START_WAIT
    while time.time() < deadline:
        time.sleep(0.5)
        if running():
            return
    raise OSError(f'the browser opened no control channel in {START_WAIT} s')


def _show(base: str) -> None:
    """Put a page in front of the person to sign in on. A page already on another site is taken to be
    the sign-in in progress and is only brought forward; otherwise Canvas is opened in a new tab, which
    sends a signed-out person to their school's sign-in page."""
    ch = _connect()
    try:
        mine = [p for p in _pages(ch) if urllib.parse.urlsplit(p.get('url') or '').path != OWN_PATH]
        waiting = next((p for p in mine if (p.get('url') or '').startswith('http')
                        and (_site(p['url']) != _site(base)
                             or urllib.parse.urlsplit(p['url']).path.startswith('/login'))), None)
        if waiting:
            ch.call('Target.activateTarget', {'targetId': waiting['targetId']})
        else:
            ch.call('Target.createTarget', {'url': base + '/', 'newWindow': not mine})
    except (Protocol, OSError):
        pass
    finally:
        ch.close()


def _answering(base: str) -> bool:
    """Whether a tab the person has on the Canvas address answers as a signed-in person. Opens nothing, so
    it can be asked every few seconds while the person is on their school's sign-in page."""
    try:
        ch = _connect()
    except NoWindow:
        return False
    try:
        for page in _pages(ch):
            if _borrowable(page, base):
                r = ch.js(_attach(ch, page['targetId']), _FETCH % (json.dumps(OWN_PATH), '"application/json"', 20000), 30)
                if isinstance(r, dict) and r.get('status') == 200:
                    return True
        return False
    except (Protocol, OSError):
        return False
    finally:
        ch.close()


def signin(base: str, seconds: float = 90) -> dict:
    """Open the window when it is not open, then wait up to `seconds` for the person to be signed in.
    {'window': True, 'signed_in': bool, 'opened': bool}. Raises NoBrowser, or OSError when the window
    will not start. Signing in is the person's: this only waits and asks Canvas who it sees."""
    now = status(base)
    if now['signed_in']:
        return {'window': True, 'signed_in': True, 'opened': False}
    opened = not now['window']
    if opened:
        start(base)
    else:
        _show(base)
    deadline = time.time() + seconds
    while True:
        if _answering(base):
            return {'window': True, 'signed_in': True, 'opened': opened}
        if time.time() >= deadline:
            return {'window': running(), 'signed_in': False, 'opened': opened}
        time.sleep(POLL)


def show(url: str, *, base: str) -> dict:
    """Put a page of the Canvas address in front of the person: a new tab in the window, which is opened
    on that page when it is closed. {'started': bool, 'signed_in': bool}; a window just started counts as
    signed out, and Canvas sends the person to the page once they have signed in. Raises PermissionError
    off the Canvas address, NoBrowser, NoWindow when the window closes meanwhile, or OSError."""
    if _site(url) != _site(base) or _site(base)[0] != 'https':
        raise PermissionError(f'refusing {urllib.parse.urlsplit(url).netloc}: the window opens only https pages on the Canvas address')
    now = status(base)
    if not now['window']:
        start(base, url)
        return {'started': True, 'signed_in': False}
    ch = _connect()
    try:
        mine = [p for p in _pages(ch) if urllib.parse.urlsplit(p.get('url') or '').path != OWN_PATH]
        target = ch.call('Target.createTarget', {'url': url, 'newWindow': not mine})['targetId']
        ch.call('Target.activateTarget', {'targetId': target})
    finally:
        ch.close()
    return {'started': False, 'signed_in': now['signed_in']}


def stop() -> bool:
    """Close the window. True when one was open."""
    try:
        ch = _connect()
    except NoWindow:
        return False
    try:
        ch.call('Browser.close', timeout=5)
    except (Protocol, OSError):
        pass
    ch.close()
    return True
