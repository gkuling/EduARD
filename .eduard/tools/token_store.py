"""The person's Canvas access key in the operating system's secure storage; run by the assistant, never by users.

    python .eduard/tools/token_store.py status                # {"stored": true|false, "store": "..."}
    python .eduard/tools/token_store.py store-from-clipboard  # clipboard -> secure storage, then clears the clipboard
    python .eduard/tools/token_store.py forget                # removes the stored key

canvas_http.py loads this file and calls get() whenever CANVAS_TOKEN is not set, so no command anywhere
needs shell substitution to pass the key: the same plain command works in zsh, bash, Git Bash and
PowerShell, and the key passes through no shell, no command text and no tool output (docs/auth.md).

Stores:
- macOS: the login keychain, account `eduard`, service `canvas-token`, the entry /course-init has
  always written, so a key stored before this file existed keeps working. The `security` tool is fed
  its commands on stdin (`security -i`), so the key never appears in a process listing.
- Windows: Credential Manager, a generic credential named `eduard/canvas-token`, through
  advapi32 with ctypes (stdlib). It is the user's own vault, protected by their Windows sign-in.

Gotchas:
- The key is never printed, logged or put in an error message; `status` says only whether one is stored.
- store-from-clipboard refuses anything that does not look like a Canvas access key (letters, digits
  and `~`, 20 to 200 characters), so a password copied by mistake is never stored; the clipboard is
  left as it was then, and cleared only after a successful store, so a failed store can be retried.
- Exit codes: 0 done, 1 the store or the clipboard failed, 2 usage or an unsupported system, 3 the
  clipboard holds no access key.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ACCOUNT = 'eduard'
SERVICE = 'canvas-token'
TARGET = f'{ACCOUNT}/{SERVICE}'          # the Windows Credential Manager name
KEY_RE = re.compile(r'[A-Za-z0-9~]{20,200}')
TIMEOUT = 20


class StoreError(RuntimeError):
    """The secure storage could not be read or written; the message never carries the key."""


class Unsupported(StoreError):
    """Neither macOS nor Windows: there is no secure storage this file knows."""


def store_name() -> str:
    if sys.platform == 'darwin':
        return 'macOS keychain'
    if sys.platform == 'win32':
        return 'Windows Credential Manager'
    return 'unsupported'


# ---- macOS ---------------------------------------------------------------------------------------

def _mac_get() -> str:
    done = subprocess.run(['security', 'find-generic-password', '-a', ACCOUNT, '-s', SERVICE, '-w'],
                          capture_output=True, text=True, timeout=TIMEOUT, check=False)
    return done.stdout.strip() if done.returncode == 0 else ''


def _mac_set(key: str) -> None:
    # One command on stdin first: keeps the key out of argv, where any process listing could see it.
    # Not yet proven in live use (2026-10-27), so the relay that was (the key as an argument of `security`
    # for the instant it runs) is the fallback when the read-back does not match.
    subprocess.run(['security', '-i'], input=f'add-generic-password -U -a {ACCOUNT} -s {SERVICE} -w {key}\n',
                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
    if _mac_get() == key:
        return
    subprocess.run(['security', 'add-generic-password', '-U', '-a', ACCOUNT, '-s', SERVICE, '-w', key],
                   capture_output=True, timeout=TIMEOUT, check=False)
    if _mac_get() != key:
        raise StoreError('the keychain did not accept the key (is the login keychain locked?)')


def _mac_forget() -> None:
    subprocess.run(['security', 'delete-generic-password', '-a', ACCOUNT, '-s', SERVICE],
                   capture_output=True, timeout=TIMEOUT, check=False)


def _mac_clipboard() -> str:
    return subprocess.run(['pbpaste'], capture_output=True, text=True, timeout=TIMEOUT, check=False).stdout


def _mac_clear_clipboard() -> None:
    subprocess.run(['pbcopy'], input='', text=True, timeout=TIMEOUT, check=False)


# ---- Windows -------------------------------------------------------------------------------------

def _win():
    """advapi32 / user32 / kernel32 bindings, built only on Windows (ctypes.wintypes fails to import elsewhere)."""
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD), ('TargetName', wintypes.LPWSTR),
                    ('Comment', wintypes.LPWSTR), ('LastWritten', wintypes.FILETIME),
                    ('CredentialBlobSize', wintypes.DWORD), ('CredentialBlob', ctypes.POINTER(ctypes.c_char)),
                    ('Persist', wintypes.DWORD), ('AttributeCount', wintypes.DWORD),
                    ('Attributes', ctypes.c_void_p), ('TargetAlias', wintypes.LPWSTR),
                    ('UserName', wintypes.LPWSTR)]

    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    advapi.CredReadW.restype = wintypes.BOOL
    advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
    advapi.CredWriteW.restype = wintypes.BOOL
    advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi.CredDeleteW.restype = wintypes.BOOL
    advapi.CredFree.argtypes = [ctypes.c_void_p]

    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    return ctypes, CREDENTIAL, advapi, user32, kernel32


CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CF_UNICODETEXT = 13


def _win_get() -> str:
    ctypes, CREDENTIAL, advapi, _, _ = _win()
    ptr = ctypes.POINTER(CREDENTIAL)()
    if not advapi.CredReadW(TARGET, CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
        return ''
    try:
        cred = ptr.contents
        return ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize).decode('utf-8', 'replace')
    finally:
        advapi.CredFree(ptr)


def _win_set(key: str) -> None:
    ctypes, CREDENTIAL, advapi, _, _ = _win()
    blob = key.encode('utf-8')
    cred = CREDENTIAL()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = TARGET
    cred.UserName = ACCOUNT
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(ctypes.create_string_buffer(blob, len(blob)), ctypes.POINTER(ctypes.c_char))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    if not advapi.CredWriteW(ctypes.byref(cred), 0) or _win_get() != key:
        raise StoreError(f'Credential Manager did not accept the key (error {ctypes.get_last_error()})')


def _win_forget() -> None:
    _, _, advapi, _, _ = _win()
    advapi.CredDeleteW(TARGET, CRED_TYPE_GENERIC, 0)


def _win_clipboard() -> str:
    ctypes, _, _, user32, kernel32 = _win()
    if not user32.OpenClipboard(None):
        raise StoreError('the clipboard is busy; try again in a moment')
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ''
        locked = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(locked) if locked else ''
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _win_clear_clipboard() -> None:
    _, _, _, user32, _ = _win()
    if user32.OpenClipboard(None):
        try:
            user32.EmptyClipboard()
        finally:
            user32.CloseClipboard()


# ---- the interface every tool uses ---------------------------------------------------------------

def get() -> str:
    """The stored key, or '' when none is stored or the system is unsupported. Never raises."""
    try:
        if sys.platform == 'darwin':
            return _mac_get()
        if sys.platform == 'win32':
            return _win_get()
    except (OSError, subprocess.SubprocessError):
        pass
    return ''


def _ops():
    if sys.platform == 'darwin':
        return _mac_set, _mac_forget, _mac_clipboard, _mac_clear_clipboard
    if sys.platform == 'win32':
        return _win_set, _win_forget, _win_clipboard, _win_clear_clipboard
    raise Unsupported('this system has no supported secure storage (macOS and Windows are supported)')


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) == 2 else ''
    if command not in ('status', 'store-from-clipboard', 'forget'):
        print('usage: token_store.py status | store-from-clipboard | forget', file=sys.stderr)
        return 2
    if command == 'status':
        print(json.dumps({'stored': bool(get()), 'store': store_name()}))
        return 0
    try:
        set_key, forget, read_clipboard, clear_clipboard = _ops()
        if command == 'forget':
            forget()
            print(json.dumps({'stored': bool(get()), 'store': store_name()}))
            return 0
        key = read_clipboard().strip()
        if not KEY_RE.fullmatch(key):
            print('token_store: the clipboard does not hold a Canvas access key; copy it again', file=sys.stderr)
            return 3
        set_key(key)
        clear_clipboard()
    except (StoreError, OSError, subprocess.SubprocessError) as e:
        print(f'token_store: {e}', file=sys.stderr)
        return 2 if isinstance(e, Unsupported) else 1
    print(json.dumps({'stored': True, 'store': store_name(), 'clipboard_cleared': True}))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
