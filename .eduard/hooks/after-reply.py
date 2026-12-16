"""EduARD after-reply hook: the Stop hook, run when the assistant finishes a reply, never by users.

Three deterministic steps, so none depends on the model remembering (docs/architecture.md):

  1. The read-first guard. When the last matcher run of this message still had `turn: read_first`
     (a material that may be the only released source of a matched concept was not attached), the
     reply is not treated as finished: the hook answers {"decision": "block", "reason": ...} once,
     so the assistant sends those readers, attaches them and adds a short follow-up. Never a second
     time in a row (`stop_hook_active`), never past the reading cap, never under Codex, whose Stop
     hook has not been checked to read a block the same way.
  2. The reply stamp: `replied_at` in state/reconcile/reading.json, after which the before-reader
     hook (hooks/before-reader.py) lets a read-after reader run in the foreground.
  3. The notebook recorder, for a student only: `notebook.py record-turn` writes the journal line and
     the seen marks for the question, from state/reconcile/turn.json, once. The session hook runs the
     same command before the next message, so a reply this hook missed is still recorded.

Gotchas:
- A hook that fails must cost the student nothing: anything unforeseen is swallowed, nothing is
  printed, exit 0. A failed record is simply not written; a failed guard lets the reply stand.
- CA_ROOT points this at another copy of the folder, as it does for every tool and the session hook.
- Students may run the macOS system python3 (3.9).
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.environ.get('CA_ROOT') or os.path.join(os.path.dirname(__file__), '..', '..'))
TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools')
READ_CAP_SECONDS = 180   # resolve.py's READ_CAP_SECONDS: past it nothing unread blocks
STEP_SECONDS = 12
BLOCK_REASON = ('The matcher still lists read_first: newly posted material that may be the only released source '
                'for what was asked has not been read. Send one item-describer per read_first row now, all in one '
                'message, run the matcher again with --attach, and add a short follow-up only if it changes the '
                'answer (answering guide R1).')


def read_json(*parts: str) -> dict:
    try:
        with open(os.path.join(ROOT, *parts), encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def ts(value) -> datetime.datetime | None:
    try:
        d = datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')) if value else None
    except ValueError:
        return None
    return d.replace(tzinfo=datetime.timezone.utc) if d and d.tzinfo is None else d


def hook_input() -> dict:
    try:
        data = {} if sys.stdin is None or sys.stdin.isatty() else json.loads(sys.stdin.buffer.read().decode('utf-8', 'replace') or '{}')
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def must_read_pending() -> bool:
    """The last matcher run of this message left read_first, and the reading cap has not passed."""
    turn, reading = read_json('state', 'reconcile', 'turn.json'), read_json('state', 'reconcile', 'reading.json')
    if turn.get('turn') != 'read_first' or turn.get('recorded'):
        return False
    started, at, turn_at = ts((reading.get('round') or {}).get('started_at')), ts(turn.get('at')), ts(reading.get('turn_at'))
    if at is None or (turn_at is not None and at < turn_at):
        return False   # the matcher has not run on this message: an earlier one's state says nothing here
    now = datetime.datetime.now(datetime.timezone.utc)
    return started is not None and (now - started).total_seconds() <= READ_CAP_SECONDS


def stamp_replied() -> None:
    """The reply is out: from now on the before-reader hook lets any reader run."""
    path = os.path.join(ROOT, 'state', 'reconcile', 'reading.json')
    state = read_json('state', 'reconcile', 'reading.json')
    state['replied_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def main(argv: list[str]) -> None:
    given = hook_input()
    codex = '--platform' in argv[:-1] and argv[argv.index('--platform') + 1] == 'codex'
    if not codex and not given.get('stop_hook_active') and must_read_pending():
        print(json.dumps({'decision': 'block', 'reason': BLOCK_REASON}))
        return
    if os.path.isdir(os.path.join(ROOT, 'state', 'reconcile')):
        stamp_replied()
    if read_json('state', 'auth.json').get('role') == 'instructor':
        return
    subprocess.run([sys.executable, os.path.join(TOOLS, 'notebook.py'), 'record-turn'], capture_output=True,
                   timeout=STEP_SECONDS, cwd=ROOT)


if __name__ == '__main__':
    try:
        main(sys.argv)
    except Exception:
        # Deliberately broad: whatever slips past must cost the student nothing.
        pass
    sys.exit(0)
