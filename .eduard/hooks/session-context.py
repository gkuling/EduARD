"""EduARD session context: the UserPromptSubmit hook, run on every turn, never by users.

Prints at most eight "[EduARD]" lines into the model's context: who is asking
(role), which course and curriculum map are active, how old the picture of the
course is, what the instructor's teaching note asks for, what the notebook has
noticed, and how to route a course question. Then it starts the answer's own
sequence, so the model never decides any of it (docs/architecture.md):

  0. For a student, `notebook.py record-turn`: the previous question's journal line
     and seen marks, if the after-reply hook (hooks/after-reply.py) missed them.
  1. `reconcile.py check --new-message`: stamps the message's start (the reading
     cap counts from it), attaches every description a background reader finished
     since the last message, and answers whether a look at Canvas is due (first
     message of the session, last attempt over six hours old, no picture). If so,
     one line tells the model to run the look, then the matcher. The look itself is
     a network call of unmeasured length and never runs here, where a timeout would
     lose everything.
  2. Otherwise `resolve.py "<the message>"`, which runs the cheap tier first. Its
     complete output goes into the context, or, past INLINE_CHARS (both programs
     cut a hook's output short: Claude Code at 10,000 characters, Codex near
     2,500 tokens), into state/reconcile/match.json for the model to read whole.

The message and the session id come from the JSON the program writes to standard
input (`prompt`, `session_id`, under Claude Code and Codex alike). No network:
in browser mode it knocks once on the sign-in window's local port, which never
leaves this computer.

Gotchas:
- A hook that fails must never block or clutter the prompt. Every reader
  degrades to None on a missing or malformed file; anything still unforeseen is
  swallowed at the bottom, printing nothing and exiting 0.
- The atlas folder is resolved the way resolve.py resolves it (the
  "- atlas folder:" line in state/status.md, else the single folder under
  atlas/ holding graph/structure.jsonl), so the hook and the resolver never
  disagree about which map is active.
- Students may run the macOS system python3 (3.9): no match statements, and
  timestamps are parsed without the leniency fromisoformat gained in 3.11.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import socket
import subprocess
import sys

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


# CA_ROOT (optional, maintainers only) points at another copy of the folder, as it does for
# resolve.py and notebook.py, so a simulation reads one state/, atlas/ and notebook/ throughout.
ROOT = os.path.abspath(os.environ.get('CA_ROOT') or os.path.join(os.path.dirname(__file__), '..', '..'))
PREFIX = '[EduARD]'
MAX_LINES = 8
INLINE_CHARS = 6000    # a longer matcher output goes to MATCH_FILE: the programs truncate a hook's output
STEP_SECONDS = 12      # per tool run; the hook's own limit is 30 (scripts/sync_platforms.py)
PROMPT_CHARS = 2000    # a pasted document is not a question: its opening is enough to match on
MATCH_FILE = ('state', 'reconcile', 'match.json')
TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools')
NOTE_CHARS = 140       # per teaching-note excerpt
RENEW_DAYS = 7         # warn this far ahead of the connection's expiry
SHAKY_SHOWN = 3
NOT_CONNECTED = f'{PREFIX} not connected yet: if the user asks anything about a course, run /course-init first.'
SLUG_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
STATUS_LINE_RE = re.compile(r'- ([a-z ]+): (.+)')
TONE_HEADING = '## tone with students'
STRICT_HEADING = '## how strict about topics not yet reached'
NOW = datetime.datetime.now(datetime.timezone.utc)


def _path(*parts: str) -> str:
    return os.path.join(ROOT, *parts)


def read_text(*parts: str) -> str | None:
    try:
        with open(_path(*parts), encoding='utf-8') as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def read_json(*parts: str) -> dict | None:
    text = read_text(*parts)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def parse_ts(value) -> datetime.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    # 3.9 rejects "Z" and fractions that are not 3 or 6 digits; whole seconds are plenty here.
    text = re.sub(r'\.\d+', '', value.strip()).replace('Z', '+00:00')
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.timezone.utc)


def clip(text: str, limit: int) -> str:
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + '...'


def status_fields(text: str | None) -> dict[str, str]:
    fields = {}
    for line in (text or '').splitlines():
        m = STATUS_LINE_RE.match(line.strip())
        if m and m.group(1) not in fields:
            fields[m.group(1)] = m.group(2).strip()
    return fields


def active_atlas(status_text: str | None) -> tuple[str | None, list[str]]:
    """Returns (slug, candidates); slug is None when no map, or several and none named."""
    for line in (status_text or '').splitlines():
        m = re.match(r'- atlas folder: (\S+)', line.strip())
        if m:
            # The slug becomes a path component, so anything but a plain folder name is ignored.
            return (m.group(1), []) if SLUG_RE.fullmatch(m.group(1)) else (None, [])
    try:
        names = sorted(os.listdir(_path('atlas')))
    except OSError:
        return None, []
    cands = [d for d in names if os.path.exists(_path('atlas', d, 'graph', 'structure.jsonl'))]
    return (cands[0], cands) if len(cands) == 1 else (None, cands)


def map_part(slug: str | None, cands: list[str], instructor: bool) -> str:
    if slug is None and len(cands) > 1:
        return f'map: several on this machine and none chosen ({", ".join(cands[:4])}); the next look records the active one'
    if not slug or not os.path.exists(_path('atlas', slug, 'graph', 'structure.jsonl')):
        fix = '/atlas-build creates it' if instructor else '/course-init fetches it once the instructor has posted it'
        return f'map: none on this machine yet ({fix})'
    manifest = read_json('atlas', slug, 'manifest.json') or {}
    counts = manifest.get('counts') if isinstance(manifest.get('counts'), dict) else {}
    bits = []
    if isinstance(manifest.get('version'), int):
        bits.append(f'v{manifest["version"]}')
    if manifest.get('source_run'):
        bits.append(f'built from {clip(str(manifest["source_run"]), 30)}')
    if isinstance(counts.get('concepts'), int):
        bits.append(f'{counts["concepts"]} concepts')
    return 'map: ' + (', '.join(bits) if bits else slug)


def freshness_part(meta: dict | None, slug: str | None, local_version: int) -> str:
    stamp = parse_ts(meta.get('checked_at')) if meta else None
    if stamp is None:
        return 'no picture of the course yet'
    if slug and meta.get('atlas_slug') and meta['atlas_slug'] != slug:
        return 'picture of the course was taken for a different map'
    hours = max(0.0, (NOW - stamp).total_seconds() / 3600)
    age = 'under an hour' if hours < 1 else f'{round(hours)} h' if hours < 48 else f'{round(hours / 24)} days'
    part = f'picture of the course: {age} old'
    # The week is counted against today's clock, as the matcher counts it, never the one stored at the look.
    start = parse_ts(meta.get('course_start'))
    week = (((NOW - start).days // 7 + 1) if NOW >= start else 0) if start else meta.get('current_week')
    if isinstance(week, int):
        part += f', week {week} of this offering'
    # The offer was recorded at the look; a map picked up since (course-init --update) already answers it.
    update = meta.get('atlas_update_available')
    if isinstance(update, dict) and isinstance(update.get('version'), int) and update['version'] > local_version:
        part += f' · a newer curriculum map (v{update["version"]}) is posted: offer the update once'
    return part


def window_open() -> bool:
    """Whether the sign-in window is open: something answers on the port it wrote to its profile.
    Says nothing about being signed in, which only Canvas knows; a read finds that out."""
    try:
        port = int((read_text('state', 'browser', 'DevToolsActivePort') or '').split()[0])
        socket.create_connection(('127.0.0.1', port), timeout=0.2).close()
        return True
    except (OSError, ValueError, IndexError):
        return False


def connection_part(auth: dict) -> str:
    if auth.get('mode') == 'browser':
        if window_open():
            return 'connection: sign-in window open'
        return ('connection: sign-in window closed (before anything that reads Canvas, run '
                '`python3 .eduard/tools/connect.py signin` and ask the person to sign in there)')
    expires = parse_ts(auth.get('expires_at'))
    if expires is None:
        return 'connection: expiry not recorded'
    day = expires.date().isoformat()
    days_left = (expires - NOW).total_seconds() / 86400
    if days_left <= 0:
        return f'connection expired {day}: run /course-init before anything that reads Canvas'
    if days_left <= RENEW_DAYS:
        left = 'less than a day' if days_left < 1 else f'{int(days_left)} days'
        return f'connection valid to {day} ({left} left: offer /course-init to renew)'
    return f'connection valid to {day}'


def first_line_under(text: str, heading: str) -> str | None:
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith('## '):
            inside = line.lower().startswith(heading)
            continue
        if not inside or not line or line.startswith(('#', '<!--')):
            continue
        line = line.lstrip('-*> ').strip()
        if line:
            return clip(line, NOTE_CHARS)
    return None


def teaching_line(slug: str | None) -> str | None:
    text = read_text('atlas', slug, 'TEACHING.md') if slug else None
    if text is None:
        return None
    tone = first_line_under(text, TONE_HEADING)
    strict = first_line_under(text, STRICT_HEADING)
    bits = [f'tone "{tone}"'] if tone else []
    if strict:
        bits.append(f'strictness "{strict}"')
    summary = ' · '.join(bits) if bits else 'present, no tone or strictness set'
    return f'{PREFIX} teaching note: {summary} (read atlas/{slug}/TEACHING.md before composing)'


def notebook_line(instructor: bool) -> str | None:
    text = read_text('notebook', 'understanding.jsonl')
    if text is None:
        if instructor:
            return None
        started = os.path.isdir(_path('notebook'))
        return f'{PREFIX} notebook: ' + ('nothing noticed yet' if started else 'not started yet (the first recorded note starts it)')
    latest = {}
    for raw in text.splitlines():
        try:
            row = json.loads(raw) if raw.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('status') in ('seen', 'shaky', 'solid'):
            # One line per concept is the contract; if a line repeats, the later one is newer.
            latest[row.get('concept') or len(latest)] = row
    if not latest:
        return None if instructor else f'{PREFIX} notebook: nothing noticed yet'
    counts = {'solid': 0, 'shaky': 0, 'seen': 0}
    for row in latest.values():
        counts[row['status']] += 1
    epoch = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    shaky = sorted((r for r in latest.values() if r['status'] == 'shaky'),
                   key=lambda r: parse_ts(r.get('updated')) or epoch, reverse=True)
    names = [clip(str(r.get('name') or r.get('concept') or '?').replace('concept:', ''), 40) for r in shaky[:SHAKY_SHOWN]]
    shaky_part = f'{counts["shaky"]} shaky'
    if names:
        shaky_part += f' ({", ".join(names)}{", ..." if len(shaky) > SHAKY_SHOWN else ""})'
    return f'{PREFIX} notebook: {counts["solid"]} solid · {shaky_part} · {counts["seen"]} seen'


# The one routing rule (AGENTS.md, "Answering a student"): every course question goes through a skill, whatever
# the matcher output below already shows; only a message about nothing in the course is answered directly.
ROUTING_RULE = ('every message about the course goes through a skill before you answer, even when the matcher '
                'output below already shows the answer: /course-lookup for dates, deadlines, places, files and what '
                'a session covered, and whenever unsure; /course-explain for understanding a topic and for any '
                'request to write, draft or rewrite work; /study-coach for practice, quizzes, flashcards and study '
                'plans; /course-notebook for what the companion has noticed and corrections to it. Answer directly '
                'only a message about nothing in the course (a greeting, thanks, how the companion works). '
                'Read docs/answering-guide.md once per session.')


def routing_line(instructor: bool) -> str:
    if instructor:
        return (f'{PREFIX} routing: {ROUTING_RULE} Course questions show the student view (G1). Instructor '
                "requests about the class's data route to /course-insights; building or rebuilding the map routes "
                'to /atlas-build.')
    return f'{PREFIX} routing: {ROUTING_RULE} Instructor-only skills: /atlas-build, /atlas-publish, /course-insights.'


def hook_input() -> dict:
    """What the program handed the hook on standard input; {} when run by hand or handed nothing usable."""
    try:
        data = {} if sys.stdin is None or sys.stdin.isatty() else json.loads(sys.stdin.buffer.read().decode('utf-8', 'replace') or '{}')
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def tool(name: str, *args: str) -> str:
    """One tool's standard output. CA_ROOT, CA_LOOK and the clock travel with the environment."""
    run = subprocess.run([sys.executable, os.path.join(TOOLS, name), *args], capture_output=True, text=True,
                         encoding='utf-8', errors='replace', timeout=STEP_SECONDS, cwd=ROOT)
    if run.returncode != 0:
        raise RuntimeError(name)
    return run.stdout.strip()


MATCHER_BY_HAND = ('run `python3 .eduard/tools/resolve.py "<the question>"` and read its output whole, '
                   'never piped, filtered or redirected')


def answer_lines(given: dict, instructor: bool) -> list[str]:
    """The sequence's start: the look instruction when one is due, else the matcher's complete output."""
    prompt = ' '.join(str(given.get('prompt') or '').split())[:PROMPT_CHARS]
    session = given.get('session_id') if isinstance(given.get('session_id'), str) else None
    if not instructor:
        try:
            tool('notebook.py', 'record-turn')
        except Exception:
            pass   # a missed record costs one journal line, never the answer
    try:
        check = json.loads(tool('reconcile.py', 'check', '--new-message',
                                *(['--conversation', session] if session else [])))
        if not check.get('map'):
            return []
        if check.get('look_due'):
            where = f' --conversation {session}' if session and SLUG_RE.fullmatch(session) else ''
            return [f'{PREFIX} look at Canvas: due ({check.get("reason")}). For a course question say one short line '
                    f'to the person, run `python3 .eduard/tools/reconcile.py look{where}`, then {MATCHER_BY_HAND}.']
        if not prompt:
            return []
        text = tool('resolve.py', '--', prompt)
        out = json.loads(text)
    except Exception:
        # Deliberately broad, like the bottom of this file: whatever stops the hook's run, the model can still make it.
        return [f'{PREFIX} the matcher did not run before this message: for a course question, {MATCHER_BY_HAND}.']
    sources = out.get('sources') or {}
    if not (out.get('concepts') or out.get('read_first') or any(sources.values()) or out.get('graded')):
        return [f'{PREFIX} matcher: nothing in the curriculum map matched this message (turn: {out.get("turn")}).']
    rule = ('run the matcher again only with --attach after the read_first readers return, or to re-aim it with '
            '--session or --concept')
    lines = []
    if out.get('turn') == 'read_first':
        lines.append(f'{PREFIX} read_first: send its readers and wait for them before answering (answering guide R1); '
                     'read_after, deferred and read_ahead never wait.')
    elif out.get('read_after') or out.get('deferred') or out.get('read_ahead'):
        lines.append(f'{PREFIX} nothing to read first: write the answer now, from the curriculum map and the released '
                     'sources, before any reader for read_after, deferred or read_ahead; send those only after the '
                     'answer, with run_in_background (answering guide R1).')
    if len(text) <= INLINE_CHARS:
        return lines + [f'{PREFIX} matcher output for this message, complete; {rule}:\n{text}']
    os.makedirs(_path(*MATCH_FILE[:-1]), exist_ok=True)
    with open(_path(*MATCH_FILE), 'w', encoding='utf-8') as fh:
        fh.write(text + '\n')
    return lines + [f'{PREFIX} matcher output for this message: {"/".join(MATCH_FILE)} ({text.count(chr(10)) + 1} lines, turn: '
            f'{out.get("turn")}). Read that file whole with the file reader before answering, never through a shell '
            f'command; {rule}.']


def build_lines() -> list[str]:
    auth = read_json('state', 'auth.json')
    # /course-init step 1 writes the Canvas address before anyone has signed in; no mode means not connected.
    if auth is None or not auth.get('mode'):
        return [NOT_CONNECTED]
    role = auth.get('role')
    instructor = role == 'instructor'
    # Anything but an explicit instructor record gets the student view and the gated skills stay shut.
    who = 'instructor' if instructor else 'student' if role == 'student' else 'student (role not recorded; /course-init detects it)'
    if isinstance(auth.get('user_name'), str) and auth['user_name'].strip():
        who += f', {clip(auth["user_name"], 60)}'
    status_text = read_text('state', 'status.md')
    course = status_fields(status_text).get('course')
    if not course and isinstance(auth.get('course_name'), str) and auth['course_name'].strip():
        course = auth['course_name']
    slug, cands = active_atlas(status_text)
    first = [f'role: {who}']
    if course:
        first.append(f'course: {clip(course, 100)}')
    first.append(map_part(slug=slug, cands=cands, instructor=instructor))
    manifest = (read_json('atlas', slug, 'manifest.json') or {}) if slug else {}
    local_version = manifest.get('version') if isinstance(manifest.get('version'), int) else 0
    lines = [
        f'{PREFIX} ' + ' · '.join(first),
        f'{PREFIX} ' + freshness_part(meta=read_json('state', 'snapshot', 'meta.json'), slug=slug,
                                      local_version=local_version)
        + ' · ' + connection_part(auth),
        teaching_line(slug),
        notebook_line(instructor),
        routing_line(instructor),
    ]
    return [line for line in lines if line][:MAX_LINES] + answer_lines(hook_input(), instructor)


SKILL_NAME_RE = re.compile(r'(?<![\w/])/(course-init|course-lookup|course-explain|study-coach|course-notebook|'
                           r'graph-update|atlas-build|atlas-publish|course-insights)\b')


def for_platform(text: str, argv: list[str]) -> str:
    """Claude Code names a skill /course-init; Codex names it $course-init. `--platform codex` is passed by
    .codex/hooks.json; Claude Code's registration passes nothing, so the slash form is the default."""
    if '--platform' in argv[:-1] and argv[argv.index('--platform') + 1] == 'codex':
        return SKILL_NAME_RE.sub(r'$\1', text)
    return text


def platform_line(argv: list[str]) -> str:
    """AGENTS.md keeps what every turn needs; what differs under Codex and on Windows is read only there."""
    notes = []
    if '--platform' in argv[:-1] and argv[argv.index('--platform') + 1] == 'codex':
        notes.append('this is Codex: read docs/codex.md once per session')
    if sys.platform == 'win32':
        notes.append('this is Windows: read docs/windows.md once per session')
    return f'\n{PREFIX} ' + ' · '.join(notes) if notes else ''


if __name__ == '__main__':
    try:
        print(for_platform('\n'.join(build_lines()), sys.argv) + platform_line(sys.argv))
    except Exception:
        # Deliberately broad: the readers already degrade narrowly, and whatever slips past them
        # must cost the student nothing. A hook error would otherwise surface on every single turn.
        pass
    sys.exit(0)
