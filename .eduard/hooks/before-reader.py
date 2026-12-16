"""EduARD before-reader hook: the PreToolUse hook on agent dispatches, run by Claude Code, never by users.

Answer first, enforced (docs/architecture.md, "Answer first, read after"). Before the reply to a
message has been sent, a reader dispatched in the foreground for a material the matcher listed to be
read after the answer (`deferred`, `read_after`, `read_ahead`) is refused, with a short reason that
sends the model to answer first. Allowed, always:
  - a dispatch for a `read_first` material, the only reading the answer waits for;
  - a dispatch whose prompt names no such material (a source-reader on a released source, R4; a
    roundtable expert; anything else);
  - a dispatch with run_in_background, which never delays the answer;
  - anything after the reply was sent (the after-reply hook stamps `replied_at`).
A dispatch that runs for a listed material is also stamped (state/reconcile/dispatched/), so its
read is timed from dispatch to result and the reading budget learns the real cost of a reader.

The lists come from the matcher's last run on this message (state/reconcile/turn.json); a turn.json
older than the message (`turn_at` in state/reconcile/reading.json) says nothing and blocks nothing.

Gotchas:
- A hook that fails must never stop a dispatch by accident: any error allows it, printing nothing.
- Registered for Claude Code only (matcher "Agent|Task"): Codex's hooks have not been checked to
  fire before an agent is spawned, so there the instruction alone holds (docs/architecture.md, "Known gaps").
- CA_ROOT points this at another copy of the folder, as for every tool and hook.
- Students may run the macOS system python3 (3.9).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys

ROOT = os.path.abspath(os.environ.get('CA_ROOT') or os.path.join(os.path.dirname(__file__), '..', '..'))
AGENT_TOOLS = ('Agent', 'Task')
KEY_RE = re.compile(r'"key"\s*:\s*"([^"]+)"')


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


def refusal(given: dict) -> str | None:
    """The reason to refuse this dispatch, or None to let it run."""
    if given.get('tool_name') not in AGENT_TOOLS:
        return None
    args = given.get('tool_input') if isinstance(given.get('tool_input'), dict) else {}
    if args.get('run_in_background'):
        return None
    turn, reading = read_json('state', 'reconcile', 'turn.json'), read_json('state', 'reconcile', 'reading.json')
    turn_at, at, replied = ts(reading.get('turn_at')), ts(turn.get('at')), ts(reading.get('replied_at'))
    if turn_at is None or at is None or at < turn_at:
        return None                      # the matcher has not run on this message
    if replied is not None and replied >= turn_at:
        return None                      # the answer is out: reading now delays nothing
    first, later = set(turn.get('read_first') or []), set(turn.get('later') or [])
    named = set(KEY_RE.findall(str(args.get('prompt') or '')))
    waiting = sorted(k for k in named if k in later and k not in first)
    if not waiting:
        return None
    return (f'Answer first: {", ".join(waiting)} is listed to be read after the answer, not before it '
            '(read_first holds everything the answer waits for). Write the answer now from the curriculum '
            'map and the released sources, then send this reader with run_in_background: true '
            '(answering guide R1, steps 4 and 5).')


def stamp_dispatch(given: dict) -> None:
    """A dispatch that runs, for a material on the matcher's reading lists: its start, so the read is
    timed end to end (reconcile.py's _record_read; the name is reconcile.py's _stamp_name)."""
    if given.get('tool_name') not in AGENT_TOOLS:
        return
    args = given.get('tool_input') if isinstance(given.get('tool_input'), dict) else {}
    turn = read_json('state', 'reconcile', 'turn.json')
    listed = set(turn.get('read_first') or []) | set(turn.get('later') or [])
    folder = os.path.join(ROOT, 'state', 'reconcile', 'dispatched')
    for key in set(KEY_RE.findall(str(args.get('prompt') or ''))) & listed:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, hashlib.sha1(key.encode('utf-8')).hexdigest()[:20]), 'w', encoding='utf-8') as fh:
            fh.write(key)


def main() -> None:
    try:
        given = json.loads(sys.stdin.buffer.read().decode('utf-8', 'replace') or '{}')
    except (OSError, ValueError):
        return
    given = given if isinstance(given, dict) else {}
    reason = refusal(given)
    if not reason:
        try:
            stamp_dispatch(given)
        except OSError:
            pass   # a missing stamp costs one end-to-end measurement, never the dispatch
    if reason:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                                 'permissionDecisionReason': reason}}))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # Deliberately broad: a broken hook must never block a dispatch.
        pass
    sys.exit(0)
