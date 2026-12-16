"""Reconcile this year's Canvas course with the curriculum map, once, and remember the result; run by the hook and the assistant, never by users.

    python3 .eduard/tools/reconcile.py check [--conversation <id>] [--new-message]
    python3 .eduard/tools/reconcile.py look [--conversation <id>]
    python3 .eduard/tools/reconcile.py settle
    python3 .eduard/tools/reconcile.py attach <scratchpad>/reconcile/<n>.json
    python3 .eduard/tools/reconcile.py attach --title-only <key>
    python3 .eduard/tools/reconcile.py attach --all [<scratchpad>/reconcile]
    python3 .eduard/tools/reconcile.py summary

The map was built from another offering, so a material's identity there is last year's title. This
tool decides, per item of this year's listing (state/snapshot/, written by sync.py), what it is to the
map, and saves the decision in state/reconcile/ledger.jsonl under this year's Canvas id with a content
stamp. A decision is never redone unless the item's stamp changes on Canvas. The posted map under
atlas/ is never written: what this copy learns lives in state/reconcile/ and resolve.py reads both.

check    is a look at Canvas due? The first message of a session, the last attempt over LOOK_HOURS old,
         or no picture at all. Computed here so the model never decides it. --new-message (the hook's
         call) also stamps the message's start, which the reading cap counts from, and attaches every
         description a background reader finished since the last message.
look     the look (sync.py), its stamp in state/reconcile/look.json, then the cheap tier, then the
         read-ahead list: new or changed pages and files of this week and next, which the matcher run
         right after the look hands out once as `read_ahead` for background readers
settle   the cheap tier alone: everything a script can settle without reading, for the whole course.
         same, renamed, moved keep last year's concept links; a material no reader opens (video, audio,
         an archive, a locate-only document, any kind but a page or a file) that has no counterpart is
         `new`, listed by title and session with no concept links. What is left is `undecided`: a page
         or file that is new, or whose size differs from its counterpart's (`why`: new, changed).
attach   the reading tier's writer: validate one description an item-describer wrote and save it
         (state/reconcile/entries.jsonl, concepts.jsonl); the ledger row becomes `changed` or `new`.
         The description file is deleted after reading either way. --title-only settles a material
         whose read failed twice, by title and session alone. --all attaches every description waiting
         in a folder (default: the one the last batch attach used), skipping a file still being
         written; the hook runs it quietly on every message, so a background reader that finished
         between messages is attached before the matcher runs. Every attach stamps how long its read
         took (state/reconcile/reads.jsonl), which is where resolve.py's reading budget comes from.
summary  counts by verdict

Which undecided items a question touches, and how many fit the reading budget, is the matcher's
answer (resolve.py: read_first, deferred, read_after, read_ahead). stdout is one JSON object; diagnostics go to stderr. Exit 0
done, 1 a description was rejected (its problems are in the JSON, for the describer's one retry) or a
look failed, 2 usage or a map that cannot be read.

Gotchas:
- A map item no ledger row claims is "not seen": dropped this year or not released yet, which a
  student account cannot tell apart. It is derived, never stored, and nothing is attached for it.
- One map item is claimed by at most one of this year's items, and an exact match is settled across
  the whole listing before any looser one, so loosening never takes an item another owns outright.
- A new concept links only outward (it builds on concepts the map already holds).
- CA_ROOT points this tool, resolve.py and the hook at another copy of the folder. CA_LOOK=staged
  (maintainers, replays) says the snapshot on disk is the look: none is ever due and sync.py never runs;
  the first check of a new session stamps look.json and lists the read-ahead, as a real look would.
- Every staleness decision uses datetime, so a frozen clock freezes it.
- A read's time runs to the moment the describer finished writing its file (the file's own
  modified time), from the reader's dispatch when the before-reader hook stamped it
  (state/reconcile/dispatched/, Claude Code) and otherwise from read_source.py's first fetch of the
  key (state/reconcile/started/), which misses the reader's start-up. Each row says which (`from`).
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import importlib.util
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get('CA_ROOT') or HERE.parents[1]).resolve()
STATE = ROOT / 'state' / 'reconcile'
NOW = datetime.datetime.now(datetime.timezone.utc)
LOOK_HOURS = 6                      # a look older than this is taken again on the next message
LOOK_TIMEOUT = 300                  # seconds for the whole listing; a hung Canvas must not hang the answer
READ_TYPES = ('page', 'file')
NO_READER_KINDS = ('video', 'audio', 'archive', 'legacy')
SETTLED = ('same', 'renamed', 'moved', 'changed', 'new')
KEEPS_LINKS = ('same', 'renamed', 'moved')
MIN_SIZE_MATCH = 1024               # bytes: below this, two unrelated files share a size too easily
MAX_NEW_CONCEPTS = 3                # a material introduces a few ideas; more would be a weave with no judgement tier
ROLES = ('primary', 'supplementary', 'assessment', 'administrative')
BLOOMS = ('remember', 'understand', 'apply', 'analyze', 'evaluate', 'create')
LIMITS = {'what_it_is': 400, 'what_it_teaches': 900, 'use_it_when': 400}
EMAIL_RE = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')
READS_KEPT = 300                    # measured reads remembered; the budget uses the most recent
START_WINDOW = 900                  # seconds: a second fetch of the same key this soon is the same read
DISPATCH_WINDOW = 3600              # a dispatch stamp older than this belongs to an abandoned read
SETTLE_SECONDS = 2                  # a description file younger than this may still be being written
PARTIAL_SECONDS = 600               # an unreadable file younger than this is left for the next sweep
READ_AHEAD_MAX = 12                 # one wave of background readers (answering guide R7)


def _load(name: str):
    """A sibling tool as a module, without leaving a __pycache__ folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(f'ca_{name}', str(HERE / f'{name}.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


keys = _load('keys')
extract = _load('extract')


class Rejected(Exception):
    def __init__(self, key: str, problems: list[str]):
        super().__init__('; '.join(problems))
        self.key, self.problems = key, problems


def die(message: str) -> None:
    print(f'reconcile: {message}', file=sys.stderr)
    sys.exit(2)


# ---- files ----

def read_jsonl(path: Path) -> list[dict]:
    try:
        with open(path, encoding='utf-8') as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def write_atomic(path: Path, text: str) -> None:
    """Readers never see a half-written file, and a crash leaves the previous one in place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(text)
    os.replace(tmp, path)


def write_jsonl(path: Path, rows: list[dict]) -> None:
    write_atomic(path, ''.join(json.dumps(r, ensure_ascii=False, separators=(',', ':')) + '\n' for r in rows))


def read_json(path: Path) -> dict:
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def reading_state() -> dict:
    """The reading tier's small state (state/reconcile/reading.json): `inbox`, the folder the last batch
    attach read; `turn_at`, when the hook saw the current message; `round`, the current blocking read
    (`started_at`, `question`, `keys`) that the wall-clock cap is counted from; `ahead`, the keys the
    last look found for reading ahead, not yet handed out."""
    return read_json(STATE / 'reading.json')


def save_reading(**changes) -> dict:
    state = reading_state()
    for k, v in changes.items():
        if v is None:
            state.pop(k, None)
        else:
            state[k] = v
    write_atomic(STATE / 'reading.json', json.dumps(state, ensure_ascii=False, indent=1))
    return state


def _stamp_name(key: str) -> str:
    """The file name of a key's timing stamps; hooks/before-reader.py builds the same name."""
    return hashlib.sha1(key.encode('utf-8')).hexdigest()[:20]


def _started_path(key: str) -> Path:
    return STATE / 'started' / _stamp_name(key)


def _dispatched_path(key: str) -> Path:
    return STATE / 'dispatched' / _stamp_name(key)


def mark_started(key: str) -> None:
    """read_source.py's stamp: when a read of this key began. A second fetch of the same key within
    START_WINDOW (a describer reading a later page range) keeps the first stamp."""
    p = _started_path(key)
    try:
        if p.exists() and time.time() - p.stat().st_mtime < START_WINDOW:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(key, encoding='utf-8')
        os.utime(p, None)
    except OSError:
        pass   # a missing stamp costs one measurement, never the read


def read_kind(row: dict) -> str:
    """What a read is timed as: a page, an image (looked at, not extracted), or any other text."""
    if row.get('type') == 'page':
        return 'page'
    return 'image' if row.get('type') == 'file' and kind_of(row) == 'image' else 'text'


def size_band(row: dict) -> str | None:
    size = row.get('size')
    if not isinstance(size, (int, float)):
        return None
    return 'small' if size < 1_000_000 else 'medium' if size < 10_000_000 else 'large'


def _stamp_time(p: Path) -> float | None:
    try:
        t = p.stat().st_mtime
        p.unlink()
        return t
    except OSError:
        return None


def _record_read(row: dict, ended: float, outcome: str) -> float | None:
    """Append one measured read to reads.jsonl: from its dispatch when that was stamped (end to end),
    else from its first fetch. Both stamps are removed."""
    dispatched, fetched = _stamp_time(_dispatched_path(row['key'])), _stamp_time(_started_path(row['key']))
    if dispatched is not None and ended - dispatched > DISPATCH_WINDOW:
        dispatched = None
    began, source = (dispatched, 'dispatch') if dispatched is not None else (fetched, 'fetch')
    seconds = round(max(0.0, ended - began), 1) if began is not None else None
    rows = read_jsonl(STATE / 'reads.jsonl')
    rows.append({'key': row['key'], 'kind': read_kind(row), 'band': size_band(row), 'size': row.get('size'),
                 'seconds': seconds, 'from': source if began is not None else None, 'outcome': outcome,
                 'at': NOW.isoformat()})
    write_jsonl(STATE / 'reads.jsonl', rows[-READS_KEPT:])
    return seconds


def measured_seconds() -> dict:
    """{'dispatch': {(kind, band) or (kind, None): median}, 'fetch': {...}, 'count': n} from the reads
    this copy has timed, split by what they were timed from (a row without `from` predates the dispatch
    stamp and counts as `fetch`). A group needs three measurements before it counts."""
    groups = {'dispatch': collections.defaultdict(list), 'fetch': collections.defaultdict(list)}
    rows = [r for r in read_jsonl(STATE / 'reads.jsonl') if isinstance(r.get('seconds'), (int, float))]
    for r in rows:
        g = groups['dispatch' if r.get('from') == 'dispatch' else 'fetch']
        g[(r.get('kind'), r.get('band'))].append(r['seconds'])
        g[(r.get('kind'), None)].append(r['seconds'])
    out = {name: {k: statistics.median(v) for k, v in g.items() if len(v) >= 3} for name, g in groups.items()}
    out['count'] = len(rows)
    return out


def active_atlas() -> str:
    """The map this copy uses: the '- atlas folder:' line in state/status.md, else the one folder under
    atlas/ holding graph/structure.jsonl. The hook resolves it the same way."""
    try:
        for line in open(ROOT / 'state' / 'status.md', encoding='utf-8', errors='replace'):
            m = re.match(r'- atlas folder: (\S+)', line.strip())
            if m:
                return m.group(1)
    except FileNotFoundError:
        pass
    try:
        cands = [d for d in sorted(os.listdir(ROOT / 'atlas'))
                 if (ROOT / 'atlas' / d / 'graph' / 'structure.jsonl').exists()]
    except FileNotFoundError:
        cands = []
    if len(cands) == 1:
        return cands[0]
    if not cands:
        sys.exit('no curriculum map under atlas/ yet: run /course-init to pick it up (instructors: /atlas-build)')
    sys.exit(f"ambiguous atlas folder ({cands}): name one in state/status.md as '- atlas folder: <name>'")


def ts(stamp) -> datetime.datetime | None:
    """A timestamp as an aware datetime; a malformed one reads as none, never as released early."""
    try:
        d = datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00')) if stamp else None
    except (ValueError, AttributeError):
        return None
    return d.replace(tzinfo=datetime.timezone.utc) if d and d.tzinfo is None else d


def load_snapshot(slug: str) -> tuple[dict, dict | None]:
    """(meta, rows by key), or ({}, None) when there is no usable picture: absent, unreadable, or taken
    for another map, whose rows describe other keys. None of those is an error here."""
    try:
        rows = {r['key']: r for r in read_jsonl(ROOT / 'state' / 'snapshot' / 'current.jsonl')}
    except (ValueError, KeyError, TypeError):
        return {}, None
    if not (ROOT / 'state' / 'snapshot' / 'current.jsonl').exists():
        return {}, None
    meta = read_json(ROOT / 'state' / 'snapshot' / 'meta.json')
    if meta.get('atlas_slug') not in (None, slug):
        return {}, None
    return meta, rows


def map_items(slug: str) -> dict[str, dict]:
    """The map's items by key, each with `folder_path`: the atlas writes the folder chain as
    container_key -> parent_key, and a folder's title ("course files/CBB/CBB 7") carries the session
    tag the file's own name often lacks."""
    rows = read_jsonl(ROOT / 'atlas' / slug / 'graph' / 'structure.jsonl')
    conts = {r['key']: r for r in rows if r.get('kind') == 'container'}
    out = {}
    for r in rows:
        if not r.get('key') or not r.get('type'):
            continue
        parts, k, walked = [], r.get('container_key'), set()
        while k in conts and k not in walked:   # deepest first; parent_key walks up to the root
            walked.add(k)
            title = conts[k].get('title') or ''
            # a folder's title may already be its full path: prepend an ancestor only when it is not
            if title and not (parts and parts[0].startswith(title)):
                parts.append(title)
            k = conts[k].get('parent_key')
        out[r['key']] = dict(r, folder_path='/'.join(reversed(parts)))
    return out


# ---- one item of this year's listing ----

def item_id(row: dict) -> str:
    """This year's identity: the Canvas id. A page Canvas named without one keeps its key."""
    cid = row.get('canvas_id')
    return f'{row.get("type")}:{cid}' if cid is not None else f'{row.get("type")}:~{row["key"].split(":", 1)[-1]}'


def stamp(row: dict) -> str:
    """What changes when the content does: a file's size and modified time, a page's edit time."""
    if row.get('type') == 'file':
        return f'{row.get("size") if row.get("size") is not None else ""}|{row.get("modified_at") or ""}'
    if row.get('type') == 'page':
        return row.get('modified_at') or ''
    return ''


def kind_of(row: dict) -> str:
    if row.get('type') != 'file':
        return row.get('type') or 'other'
    kind = extract.kind_for(row.get('title'), row.get('mime_type'))
    if kind == 'other':   # a title without its extension: the key keeps it ("...-slides-pdf")
        kind = extract.kind_for('x.' + row['key'].rsplit('-', 1)[-1])
    return kind


def readable(row: dict) -> bool:
    """A material the reading tier can open: a page or a file, never a locate-only document
    (playbook rule 2a), never a video, an audio file or an archive (no transcripts)."""
    return (row.get('type') in READ_TYPES and not keys.is_locate_only(row.get('type'), row.get('title'))
            and kind_of(row) not in NO_READER_KINDS)


def sessions_of(row: dict) -> set[str]:
    """This year's sessions for a listing row, or the map's for a map item: from its own title and the
    folders above it."""
    tags = keys.session_tags(row.get('title') or row['key'].split(':', 1)[-1])
    for part in (row.get('folder') or row.get('folder_path') or '').split('/'):
        tags |= keys.session_tags(part)
    return tags


def released(row: dict) -> bool:
    """The release gate's verdict for a listing row, the clock included: an unlock time that has
    passed since the look counts as released (read_source.py applies the same rule before any read)."""
    if row.get('state') == 'released':
        return True
    unlock = ts(row.get('unlock_at'))
    return row.get('state') == 'unreleased' and unlock is not None and unlock <= NOW


# ---- the cheap tier ----

def _yearless(k: str) -> str:
    return re.sub(r'-?20\d\d-?', '-', k).replace('--', '-').strip('-')


def _dupless(k: str) -> str:
    """Canvas appends " (1)" to a file re-uploaded under a name already in the folder, which slugs to a
    digit group just before the extension. Anchored to the extension, so it never eats a collision
    suffix, which sits after it."""
    return re.sub(r'-\d{1,2}(?=-[a-z0-9]{1,5}$)', '', k) if k.startswith('file:') else k


# Rename tolerance, loosest last. A pass matches only when it leaves exactly one unclaimed candidate.
NORMALIZERS = (_yearless, _dupless, lambda k: _yearless(_dupless(k)))


def settle(snap: dict, items: dict[str, dict], ledger: list[dict]) -> tuple[list[dict], set[str]]:
    """The ledger after the cheap tier, and the ids whose earlier decision was dropped because the
    item's stamp changed (their saved descriptions go with it). Rows already decided are returned
    untouched; `undecided` is a decision too, waiting for a reader."""
    old = {r['id']: r for r in ledger}
    kept, todo, redone = {}, [], set()
    for row in snap.values():
        if row.get('type') in (None, 'calendar_event') or row.get('state') == 'unlisted':
            continue
        rid, st = item_id(row), stamp(row)
        prev = old.get(rid)
        if prev and prev.get('stamp') == st:
            kept[rid] = dict(prev, key=row['key']) if prev.get('key') != row['key'] else prev
        else:
            if prev:
                redone.add(rid)
            todo.append((rid, st, row))
    # a decision about an item no longer listed stays on file, inert: if it comes back unchanged it is not redone
    absent = [r for rid, r in old.items() if rid not in kept and rid not in redone]
    claimed = {r['map_key'] for r in list(kept.values()) + absent if r.get('map_key')}

    matched = {}   # id -> (map key, how)

    def claim(rid, key, how):
        matched[rid] = (key, how)
        claimed.add(key)

    by_canvas_id = {(m.get('type'), str(m.get('canvas_id'))): k for k, m in items.items() if m.get('canvas_id') is not None}
    for rid, _, row in todo:       # the same Canvas id: a map built from this year's own course
        k = by_canvas_id.get((row.get('type'), str(row.get('canvas_id'))))
        if k and k not in claimed:
            claim(rid, k, 'id')
    for rid, _, row in todo:       # the same title
        if rid not in matched and row['key'] in items and row['key'] not in claimed:
            claim(rid, row['key'], 'key')
    for norm in NORMALIZERS:       # the same title but for a year or a "(1)"
        index = collections.defaultdict(list)
        for k in items:
            if k not in claimed:
                index[norm(k)].append(k)
        for rid, _, row in todo:
            cands = [k for k in index.get(norm(row['key']), []) if k not in claimed]
            if rid not in matched and len(cands) == 1:
                claim(rid, cands[0], 'title')
    # another title, the identical bytes: the one unclaimed map file of that size and kind, and the one
    # unmatched file here of that size
    by_size = collections.defaultdict(list)
    for k, m in items.items():
        if k not in claimed and m.get('type') == 'file' and (m.get('size') or 0) >= MIN_SIZE_MATCH:
            by_size[(m['size'], kind_of(m))].append(k)
    wanting = collections.Counter((row.get('size'), kind_of(row)) for rid, _, row in todo
                                  if rid not in matched and row.get('type') == 'file')
    for rid, _, row in todo:
        sig = (row.get('size'), kind_of(row))
        if rid not in matched and row.get('type') == 'file' and wanting[sig] == 1 and len(by_size.get(sig, [])) == 1:
            claim(rid, by_size[sig][0], 'size')

    when = NOW.isoformat()
    for rid, st, row in todo:
        out = {'id': rid, 'key': row['key'], 'type': row.get('type'), 'stamp': st, 'verdict': 'undecided',
               'map_key': None, 'why': None, 'by': 'script', 'decided_at': when}
        mk, how = matched.get(rid, (None, None))
        if mk is None:
            if readable(row):
                out['why'] = 'new'
            else:
                out['verdict'] = 'new'      # listed by title and session only: nothing here is read
        else:
            m = items[mk]
            out['map_key'] = mk
            sizes = (row.get('size'), m.get('size'))
            # only a material a reader can open is ever re-read; a re-recorded video keeps its links
            if readable(row) and None not in sizes and sizes[0] != sizes[1]:
                out['why'] = 'changed'
            else:
                here, there = sessions_of(row), sessions_of(m)
                if here and there and here != there:
                    out['verdict'] = 'moved'
                else:
                    out['verdict'] = 'same' if row['key'] == mk else 'renamed'
        kept[rid] = out
    return list(kept.values()) + absent, redone


def reconciled(slug: str, snap: dict | None, items: dict[str, dict] | None = None) -> list[dict]:
    """The ledger for this picture, the cheap tier run and saved first when anything in the listing is
    not yet on it. resolve.py calls this, so every matcher run reads a reconciled map."""
    ledger = read_jsonl(STATE / 'ledger.jsonl')
    if snap is None:
        return ledger
    after, redone = settle(snap, items if items is not None else map_items(slug), ledger)
    if after != ledger:
        if redone:
            _drop_entries(redone)
        write_jsonl(STATE / 'ledger.jsonl', after)
    return after


def _drop_entries(ids: set[str]) -> None:
    entries = read_jsonl(STATE / 'entries.jsonl')
    left = [e for e in entries if e.get('id') not in ids]
    if len(left) != len(entries):
        write_jsonl(STATE / 'entries.jsonl', left)
        _prune_concepts(left)


def _prune_concepts(entries: list[dict]) -> None:
    """A concept this copy added lives only while a description here teaches it."""
    taught = {k for e in entries for k in e.get('teaches') or []}
    concepts = read_jsonl(STATE / 'concepts.jsonl')
    left = [c for c in concepts if c['key'] in taught]
    if len(left) != len(concepts):
        write_jsonl(STATE / 'concepts.jsonl', left)


def counts(ledger: list[dict], snap: dict | None, items: dict[str, dict]) -> dict:
    listed = {item_id(r) for r in (snap or {}).values()}
    live = [r for r in ledger if r['id'] in listed]
    out = dict(collections.Counter(r['verdict'] for r in live))
    out['not_seen'] = len(set(items) - {r['map_key'] for r in live if r.get('map_key')}
                          - {k for k, m in items.items() if m.get('type') == 'calendar_event'})
    return out


# ---- check and look ----

def staged() -> bool:
    return os.environ.get('CA_LOOK') == 'staged'


def look_check(conversation: str | None) -> dict:
    """Whether a look at Canvas is due, and why. The rule, in order: no picture and no attempt yet in
    this session; the first message of a session; the last attempt more than LOOK_HOURS old."""
    try:
        slug = active_atlas()
    except SystemExit as e:
        return {'look_due': False, 'reason': str(e), 'age_hours': None, 'map': False}
    meta, snap = load_snapshot(slug)
    checked = ts(meta.get('checked_at'))
    age = round((NOW - checked).total_seconds() / 3600, 1) if checked else None
    last = read_json(STATE / 'look.json')
    if staged():
        if conversation and last.get('session') != conversation and snap is not None:
            # a replay's new session: the staged picture stands in for the look, read-ahead included
            write_atomic(STATE / 'look.json', json.dumps({
                'session': conversation, 'tried_at': NOW.isoformat(), 'looked_at': NOW.isoformat(),
                'ok': True, 'error': None}, indent=1))
            ahead = read_ahead(meta, snap, reconciled(slug, snap))
            save_reading(ahead={'at': NOW.isoformat(), 'keys': ahead} if ahead else None)
        return {'look_due': False, 'reason': 'the staged picture is the look', 'age_hours': age, 'map': True}
    tried = ts(last.get('tried_at'))
    same_session = bool(conversation) and last.get('session') == conversation
    since = (NOW - tried).total_seconds() / 3600 if tried else None
    if since is not None and since > LOOK_HOURS:
        due, reason = True, f'the last look was {round(since)} hours ago'
    elif conversation and not same_session:
        due, reason = True, 'this is the first message of the session'
    elif tried is None:
        due, reason = True, 'there is no picture of the course yet' if snap is None else 'no look has been recorded yet'
    elif snap is None:
        due, reason = False, 'the look failed earlier in this session, and there is no picture of the course'
    else:
        due, reason = False, 'the look is recent'
    return {'look_due': due, 'reason': reason, 'age_hours': age, 'map': True}


def cmd_check(conversation: str | None, new_message: bool = False) -> dict:
    if not new_message:
        return look_check(conversation)
    try:
        swept = attach_dir(None, sweep=True)
        save_reading(turn_at=NOW.isoformat())
    except (OSError, SystemExit):
        swept = {'attached': []}
    out = look_check(conversation)
    out['attached'] = len(swept['attached'])
    return out


def cmd_look(conversation: str | None) -> dict:
    slug = active_atlas()
    out = {'ok': True, 'error': None}
    if not staged():
        try:
            run = subprocess.run([sys.executable, str(HERE / 'sync.py')], cwd=str(ROOT), capture_output=True,
                                 text=True, encoding='utf-8', errors='replace', timeout=LOOK_TIMEOUT)
            if run.returncode != 0:
                lines = [l for l in (run.stderr or '').splitlines() if l.strip()]
                out = {'ok': False, 'error': lines[-1] if lines else f'the look stopped with code {run.returncode}'}
        except subprocess.TimeoutExpired:
            out = {'ok': False, 'error': f'Canvas did not finish answering within {LOOK_TIMEOUT} seconds'}
        last = read_json(STATE / 'look.json')
        write_atomic(STATE / 'look.json', json.dumps({
            'session': conversation or last.get('session'), 'tried_at': NOW.isoformat(),
            'looked_at': NOW.isoformat() if out['ok'] else last.get('looked_at'),
            'ok': out['ok'], 'error': out['error']}, indent=1))
    meta, snap = load_snapshot(slug)
    out['picture'] = snap is not None
    if snap is not None:
        items = map_items(slug)
        ledger = reconciled(slug, snap, items)
        out.update({'checked_at': meta.get('checked_at'), 'newly_posted': meta.get('newly_posted'),
                    'newer_map': meta.get('atlas_update_available'), 'unlisted': meta.get('unlisted') or [],
                    'reconciled': counts(ledger, snap, items)})
        ahead = read_ahead(meta, snap, ledger)
        save_reading(ahead={'at': NOW.isoformat(), 'keys': ahead} if ahead else None)
        out['read_ahead'] = len(ahead)
    return out


def this_week(meta: dict) -> int | None:
    start = ts(meta.get('course_start'))
    if start:
        return (NOW - start).days // 7 + 1 if NOW >= start else 0
    week = meta.get('current_week')
    return week if isinstance(week, int) else None


def read_ahead(meta: dict, snap: dict, ledger: list[dict]) -> list[str]:
    """Released pages and files still waiting for a reader that open in this week or next: what a
    student is most likely to ask about first. At most READ_AHEAD_MAX, this week's first. Nothing when
    the week is unknown or nothing is waiting, so a look with nothing new starts no reader."""
    week = this_week(meta)
    if week is None:
        return []
    waiting = {r['id'] for r in ledger if r.get('verdict') == 'undecided'}
    cands = []
    for row in snap.values():
        w = row.get('week_current')
        if (isinstance(w, int) and week <= w <= week + 1 and item_id(row) in waiting
                and released(row) and readable(row)):
            cands.append((w, row.get('title') or '', row['key']))
    return [k for _, _, k in sorted(cands)[:READ_AHEAD_MAX]]


def cmd_settle() -> dict:
    slug = active_atlas()
    _, snap = load_snapshot(slug)
    if snap is None:
        return {'picture': False, 'note': 'no picture of the course for this map yet: run the look first'}
    items = map_items(slug)
    return {'picture': True, 'reconciled': counts(reconciled(slug, snap, items), snap, items)}


def cmd_summary() -> dict:
    slug = active_atlas()
    _, snap = load_snapshot(slug)
    items = map_items(slug)
    return {'slug': slug, 'picture': snap is not None, 'look': read_json(STATE / 'look.json'),
            'reconciled': counts(read_jsonl(STATE / 'ledger.jsonl'), snap, items),
            'described_here': len(read_jsonl(STATE / 'entries.jsonl')),
            'concepts_added': len(read_jsonl(STATE / 'concepts.jsonl'))}


# ---- the reading tier's writer ----

def _clean(text) -> str:
    return ' '.join(str(text or '').split())


def _target(key: str) -> tuple[dict, dict, list[dict], str]:
    """(listing row, its ledger row, the ledger, the map's folder) for a material a description may be
    written for: released, a page or file a reader can open, and waiting for a reader (or already
    described here, which a second description replaces)."""
    slug = active_atlas()
    _, snap = load_snapshot(slug)
    if snap is None:
        raise Rejected(key, ['no picture of the course for this map yet'])
    row = snap.get(key)
    if row is None:
        raise Rejected(key, ['this year\'s course does not list it'])
    if not readable(row):
        raise Rejected(key, ['not a material a reader opens (pages and files only; never a locate-only document, a video or an audio file)'])
    if not released(row):
        raise Rejected(key, ['not released'])
    ledger = reconciled(slug, snap)
    mine = next((r for r in ledger if r['id'] == item_id(row)), None)
    if mine is None or not (mine['verdict'] == 'undecided' or mine.get('by') in ('reader', 'title')):
        raise Rejected(key, ['the curriculum map already describes it: nothing to read'])
    return row, mine, ledger, slug


def validate(d: dict, row: dict, slug: str, weave) -> tuple[dict, list[dict], dict]:
    """The saved description and the new concepts of one material, or Rejected with every problem."""
    problems = []
    key = row['key']
    for field, cap in LIMITS.items():
        if not isinstance(d.get(field), str) or not _clean(d.get(field)):
            problems.append(f'{field} is missing')
        elif len(_clean(d[field])) > cap:
            problems.append(f'{field} runs {len(_clean(d[field]))} characters; at most {cap}')
    if d.get('role') not in ROLES:
        problems.append(f'role {d.get("role")!r} is not one of {", ".join(ROLES)}')
    if d.get('bloom') not in BLOOMS:
        problems.append(f'bloom {d.get("bloom")!r} is not one of {", ".join(BLOOMS)}')
    conf = d.get('confidence')
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
        problems.append('confidence must be a number from 0 to 1')
        conf = 0.5
    if not isinstance(d.get('needs_review'), bool):
        problems.append('needs_review must be true or false')
    terms = d.get('key_terms') or []
    objectives = d.get('learning_objectives') or []
    if not isinstance(terms, list) or len(terms) > 15 or not all(isinstance(t, str) and len(t) <= 80 for t in terms):
        problems.append('key_terms must be a list of at most 15 short terms')
        terms = []
    if not isinstance(objectives, list) or len(objectives) > 4 or not all(isinstance(o, str) and len(o) <= 200 for o in objectives):
        problems.append('learning_objectives must be a list of at most 4 objectives')
        objectives = []
    if any(EMAIL_RE.search(str(v)) for v in d.values() if isinstance(v, (str, list))):
        problems.append('an email address appears in the description; names and contact details never belong in the map')

    # concepts: the map's own (and this copy's earlier additions) wherever one fits, new ones only for an idea it lacks
    mine = item_id(row)
    known = read_jsonl(ROOT / 'atlas' / slug / 'graph' / 'concepts.jsonl')
    added = [c for c in read_jsonl(STATE / 'concepts.jsonl') if c.get('from') != mine]
    existing = {}
    for c in known + added:
        existing[weave.norm_name(c.get('name'))] = c['key']
        for alias in c.get('aliases') or []:
            existing.setdefault(weave.norm_name(alias), c['key'])
    held = set(existing.values())
    posted = {c['key'] for c in known}

    def lookup(text, pool):
        text = _clean(text)
        k = weave.concept_key(text)
        if k in pool:
            return k
        return existing.get(weave.norm_name(text[len('concept:'):] if text.startswith('concept:') else text))

    new, reused = {}, []
    raw_new = d.get('new_concepts') or []
    if not isinstance(raw_new, list) or not all(isinstance(c, dict) for c in raw_new):
        problems.append('new_concepts must be a list of objects')
        raw_new = []
    for c in raw_new:
        name = _clean(c.get('name'))
        if not name or len(name) > 80:
            problems.append('a new concept needs a name of at most 80 characters')
            continue
        already = lookup(name, held)
        if already:
            reused.append({'name': name, 'key': already})   # the map already holds this idea under that key
            continue
        definition = _clean(c.get('definition'))
        if not definition or len(definition) > 300:
            problems.append(f'new concept {name!r} needs a definition of at most 300 characters')
        builds = []
        for v in c.get('builds_on') if isinstance(c.get('builds_on'), list) else []:
            target = lookup(v, posted)
            if target is None or target not in posted:
                problems.append(f'new concept {name!r} builds on {v!r}, which is not in the curriculum map')
            elif target not in builds:
                builds.append(target)
        new[weave.concept_key(name)] = {
            'key': weave.concept_key(name), 'name': name,
            'aliases': [_clean(a) for a in (c.get('aliases') or []) if isinstance(a, str) and _clean(a)][:5],
            'definition': definition, 'builds_on': builds, 'from': mine}
    if len(new) > MAX_NEW_CONCEPTS:
        problems.append(f'{len(new)} new concepts; at most {MAX_NEW_CONCEPTS} per material, so keep the central ones')

    def resolved(values, field, cap):
        if values is None:
            return []
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            problems.append(f'{field} must be a list of concept keys or names')
            return []
        if len(values) > cap:
            problems.append(f'{field} names {len(values)}; at most {cap}')
        out = []
        for v in values[:cap]:
            k = lookup(v, held | set(new))
            if k is None:
                problems.append(f'{field} names {v!r}, which is neither in the curriculum map nor among new_concepts')
            elif k not in out:
                out.append(k)
        return out

    teaches = resolved(d.get('teaches'), 'teaches', 8)
    teaches += [k for k in new if k not in teaches]   # a material introduces what it adds
    assumes = [k for k in resolved(d.get('assumes'), 'assumes', 8) if k not in teaches]
    related = [k for k in resolved(d.get('related_to'), 'related_to', 6) if k not in teaches]
    if d.get('role') == 'primary' and not teaches and conf > 0.3:
        problems.append('a primary material teaches at least one concept')
    if problems:
        raise Rejected(key, problems)
    entry = {'id': mine, 'key': key, 'title': _clean(row.get('title')), 'type': row['type'],
             'track': row.get('track'), 'role': d['role'], 'bloom': d['bloom'],
             'what_it_is': _clean(d['what_it_is']), 'what_it_teaches': _clean(d['what_it_teaches']),
             'use_it_when': _clean(d['use_it_when']), 'key_terms': [_clean(t) for t in terms],
             'learning_objectives': [_clean(o) for o in objectives], 'teaches': teaches, 'assumes': assumes,
             'related_to': related, 'confidence': round(float(conf), 2), 'needs_review': d['needs_review'],
             'read_at': NOW.isoformat()}
    return entry, list(new.values()), {'new_concepts': list(new), 'reused': reused}


def _decide(ledger: list[dict], mine: dict, by: str) -> str:
    verdict = 'changed' if mine.get('why') == 'changed' or mine.get('verdict') == 'changed' else 'new'
    for r in ledger:
        if r['id'] == mine['id']:
            r.update(verdict=verdict, by=by, decided_at=NOW.isoformat())
    write_jsonl(STATE / 'ledger.jsonl', ledger)
    return verdict


def attach_file(p: Path, weave=None) -> dict:
    """Validate and write one description file; the file is deleted either way."""
    try:
        ended = p.stat().st_mtime
        d = json.loads(p.read_text(encoding='utf-8'))
    except OSError:
        return {'rejected': '?', 'file': p.name, 'problems': ['the description file could not be read']}
    except ValueError as e:
        p.unlink()
        return {'rejected': '?', 'file': p.name, 'problems': [f'the description is not valid JSON ({e})']}
    p.unlink()   # transient: read once, kept nowhere (AGENTS.md rule 6)
    key = d.get('key') if isinstance(d, dict) else None
    if not isinstance(key, str):
        return {'rejected': '?', 'file': p.name, 'problems': ['the description has no key']}
    try:
        row, mine, ledger, slug = _target(key)
        entry, concepts, info = validate(d, row, slug, weave or _load('weave'))
    except Rejected as e:
        return {'rejected': e.key, 'file': p.name, 'problems': e.problems}
    entries = [e for e in read_jsonl(STATE / 'entries.jsonl') if e.get('id') != mine['id']] + [entry]
    write_jsonl(STATE / 'entries.jsonl', entries)
    kept = [c for c in read_jsonl(STATE / 'concepts.jsonl') if c.get('from') != mine['id']]
    write_jsonl(STATE / 'concepts.jsonl', kept + concepts)
    _prune_concepts(entries)
    return {'attached': key, 'verdict': _decide(ledger, mine, 'reader'), 'described': 'read',
            'teaches': entry['teaches'], 'seconds': _record_read(row, ended, 'read'), **info}


def _outside_repo(path: str) -> Path:
    p = Path(path).resolve()
    if ROOT == p or ROOT in p.parents:
        die('a description lives in the session scratchpad, never inside the repo')
    return p


def attach_dir(folder: str | None, sweep: bool = False) -> dict:
    """Attach every description waiting in a folder: {attached: [{key, teaches, seconds}], rejected:
    [{key, file, problems}], waiting: n}. A file younger than SETTLE_SECONDS may still be being
    written and waits; on a sweep (the hook's), so does an unreadable one younger than
    PARTIAL_SECONDS. A folder given here is remembered, so the hook's sweep reads the same one."""
    if folder:
        root = _outside_repo(folder)
        root.mkdir(parents=True, exist_ok=True)
        if not sweep:
            save_reading(inbox=str(root))
    else:
        inbox = reading_state().get('inbox')
        root = Path(inbox) if isinstance(inbox, str) and inbox else None
    out = {'attached': [], 'rejected': [], 'waiting': 0}
    if root is None or not root.is_dir() or ROOT == root or ROOT in root.parents:
        return out
    weave = None
    for p in sorted(root.glob('*.json')):
        try:
            age = time.time() - p.stat().st_mtime
        except OSError:
            continue
        if age < SETTLE_SECONDS:
            out['waiting'] += 1
            continue
        if sweep and age < PARTIAL_SECONDS:
            try:
                json.loads(p.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                out['waiting'] += 1
                continue
        weave = weave or _load('weave')
        r = attach_file(p, weave)
        if 'attached' in r:
            out['attached'].append({k: r.get(k) for k in ('attached', 'teaches', 'seconds')})
        else:
            out['rejected'].append(r)
    return out


def cmd_attach(path: str | None, title_only: str | None, all_in: str | None = None) -> dict:
    if all_in is not None:
        return attach_dir(all_in or None, sweep=not all_in)
    if title_only:
        try:
            row, mine, ledger, _ = _target(title_only)
        except Rejected as e:
            return {'rejected': e.key, 'problems': e.problems}
        _drop_entries({mine['id']})
        _record_read(row, time.time(), 'title')
        return {'attached': title_only, 'verdict': _decide(ledger, mine, 'title'), 'described': 'title'}
    if not path:
        die('give the description file the describer returned, --title-only <key>, or --all <folder>')
    p = _outside_repo(path)
    if not p.exists():
        die(f'{path} does not exist; give the path the describer returned')
    return attach_file(p)


parser = argparse.ArgumentParser(description="Reconcile this year's course with the curriculum map (JSON on stdout).")
sub = parser.add_subparsers(dest='command', required=True)
for name, text in (('check', 'is a look at Canvas due?'), ('look', 'look at Canvas, then the cheap tier')):
    p = sub.add_parser(name, help=text)
    p.add_argument('--conversation', help="the session's id, as the hook received it")
    if name == 'check':
        p.add_argument('--new-message', action='store_true', help="the hook's call: stamp the message, attach what finished")
sub.add_parser('settle', help='the cheap tier alone')
p_attach = sub.add_parser('attach', help='validate and save one description')
p_attach.add_argument('path', nargs='?')
p_attach.add_argument('--title-only', metavar='KEY', help='a material whose read failed twice')
p_attach.add_argument('--all', dest='all_in', nargs='?', const='', metavar='FOLDER',
                      help='every description waiting in FOLDER (default: the folder the last batch attach used)')
sub.add_parser('summary', help='counts by verdict')


def main(command: str, **kwargs) -> int:
    if command == 'check':
        out = cmd_check(kwargs.get('conversation'), kwargs.get('new_message', False))
    elif command == 'look':
        out = cmd_look(kwargs.get('conversation'))
    elif command == 'settle':
        out = cmd_settle()
    elif command == 'attach':
        out = cmd_attach(kwargs.get('path'), kwargs.get('title_only'), kwargs.get('all_in'))
    else:
        out = cmd_summary()
    print(json.dumps(out, ensure_ascii=False))
    return 1 if 'rejected' in out and not isinstance(out['rejected'], list) or out.get('ok') is False else 0


if __name__ == '__main__':
    sys.exit(main(**vars(parser.parse_args())))
