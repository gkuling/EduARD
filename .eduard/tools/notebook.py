"""The student's notebook: the only writer of notebook/ and the skills' only way to read it (the session hook and the resolver read it directly, and /course-notebook reads the files only to show a student everything they ask to see, docs/notebook.md), run by the answering skills, never by users.

    python3 .eduard/tools/notebook.py <subcommand> ...
    init | summary | seen K[,K] | note K up|down|neutral practice|conversation "line"
    correct K seen|shaky|solid "words" | journal "line" | concepts --for K[,K] | record-turn [--journal-only]
    practice new SLUG JSON | practice attempt PATH N "text" OUTCOME | practice list [--open]
    practice recent-stems K | practice show PATH

Every subcommand prints one JSON object on stdout. Exit 0 success, 2 usage error
(bad arguments, unknown concept, item out of range), 1 when the notebook itself is
damaged or cannot be written; a JSON {"error"} is printed either way, never a traceback.

Gotchas:
- Status is replayed from the whole evidence history on every write (rules in
  compute_status), so the stored "status" is a cache and the evidence is the truth.
- A correction's stated status rides in its direction (solid=up, shaky=down,
  seen=neutral), which keeps the evidence shape fixed and the replay self-contained.
- Writing subcommands create the notebook if it is missing, so silent recording
  never fails because /course-init was skipped; summary and the other reads never create it.
- Concept names come from the active atlas (the "- atlas folder:" line in
  state/status.md, else the single folder under atlas/). Without a readable map,
  keys are accepted and named from their slug.
- record-turn is the after-reply recorder's (hooks/after-reply.py, and the session hook as a
  fallback): it writes the journal line and the seen marks for the last question from
  state/reconcile/turn.json, which the matcher writes, once. No model call decides it.
- CA_ROOT (optional, maintainers only) points at another copy of the folder: its
  notebook/, atlas/, state/, as it does for resolve.py and the session hook.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import tempfile

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ROOT = os.path.abspath(os.environ.get('CA_ROOT') or os.path.join(os.path.dirname(__file__), '..', '..'))
NOTEBOOK = os.path.join(ROOT, 'notebook')
PRACTICE = os.path.join(NOTEBOOK, 'practice')
UNDERSTANDING = os.path.join(NOTEBOOK, 'understanding.jsonl')
JOURNAL = os.path.join(NOTEBOOK, 'journal.md')

KEY_RE = re.compile(r'concept:[a-z0-9][a-z0-9-]*')
NOTE_MAX = 200
RECENT_LIMIT = 10
STEM_WINDOW_DAYS = 60
CORRECTION_DIRECTION = {'seen': 'neutral', 'shaky': 'down', 'solid': 'up'}
CORRECTION_STATUS = {v: k for k, v in CORRECTION_DIRECTION.items()}
ATTEMPT_DIRECTION = {'correct': 'up', 'incorrect': 'down', 'partial': 'neutral'}
ITEM_FIELDS = ('format', 'bloom', 'concepts', 'stem', 'options', 'answer', 'why',
               'source', 'student_attempts', 'outcome')
FRONT_FIELDS = ('topic', 'concepts', 'sources', 'formats', 'created', 'roundtable')


class UsageError(Exception):
    """The caller asked for something malformed; exit 2."""


class NotebookDamaged(Exception):
    """A notebook file cannot be parsed or written; exit 1 rather than overwrite what is there."""


class _Parser(argparse.ArgumentParser):
    # argparse's own error path prints prose and exits 2; the skills parse stdout, so they get JSON.
    def error(self, message):
        raise UsageError(message)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _today() -> datetime.date:
    # Local date, because the journal headings and practice filenames are read by the student.
    return datetime.datetime.now().date()


def _one_line(text: str, limit: int = NOTE_MAX) -> str:
    flat = ' '.join(text.split())
    return flat if len(flat) <= limit else flat[:limit - 3].rstrip() + '...'


def _rel(path: str) -> str:
    return os.path.relpath(path, ROOT)


def _keys(arg: str) -> list[str]:
    keys = list(dict.fromkeys(k.strip() for k in arg.split(',') if k.strip()))
    if not keys:
        raise UsageError('no concept key given; pass keys like concept:renal-acid-handling')
    bad = [k for k in keys if not KEY_RE.fullmatch(k)]
    if bad:
        raise UsageError(f'not a concept key: {", ".join(bad)} (expected concept:<slug>, as the resolver returns)')
    return keys


def _atlas_dir() -> str | None:
    try:
        with open(os.path.join(ROOT, 'state', 'status.md'), encoding='utf-8') as f:
            for line in f:
                m = re.match(r'- atlas folder: ([A-Za-z0-9][A-Za-z0-9._-]*)$', line.strip())
                if m:
                    return os.path.join(ROOT, 'atlas', m.group(1))
    except FileNotFoundError:
        pass
    try:
        cands = [d for d in os.listdir(os.path.join(ROOT, 'atlas'))
                 if os.path.exists(os.path.join(ROOT, 'atlas', d, 'graph', 'structure.jsonl'))]
    except FileNotFoundError:
        return None
    return os.path.join(ROOT, 'atlas', cands[0]) if len(cands) == 1 else None


def _concept_names() -> dict[str, str] | None:
    atlas = _atlas_dir()
    if atlas is None:
        return None
    names = {}
    try:
        with open(os.path.join(atlas, 'graph', 'concepts.jsonl'), encoding='utf-8') as f:
            for line in f:
                if line.strip():
                    row = json.loads(line)
                    names[row['key']] = row.get('name') or row['key']
    except (FileNotFoundError, json.JSONDecodeError, KeyError) as e:
        print(f'curriculum map concepts unreadable ({e}); naming concepts from their keys', file=sys.stderr)
        return None
    return names


def _fallback_name(key: str) -> str:
    return key.split(':', 1)[1].replace('-', ' ').capitalize()


def _atomic_write(path: str, text: str) -> None:
    # Temp file in the same folder then os.replace: a crash mid-write leaves the old file whole.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.tmp-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _ensure_notebook() -> list[str]:
    created = []
    for folder in (NOTEBOOK, PRACTICE):
        if not os.path.isdir(folder):
            os.makedirs(folder)
            created.append(_rel(folder) + '/')
    os.chmod(NOTEBOOK, 0o700)
    if not os.path.exists(JOURNAL):
        _atomic_write(JOURNAL, '# Study journal\n')
        created.append(_rel(JOURNAL))
    if not os.path.exists(UNDERSTANDING):
        _atomic_write(UNDERSTANDING, '')
        created.append(_rel(UNDERSTANDING))
    return created


def compute_status(evidence: list[dict]) -> str:
    """Replay the evidence into a status.

    A rule fires only once the window holds two entries, so no single observation
    moves the shading. A correction sets its status and empties the window, which is
    what makes a later automatic change need two fresh entries. When no rule fires the
    status holds: one good answer does not clear shaky, and nothing decays.
    """
    status, window = 'seen', []
    for e in evidence:
        if e['kind'] == 'correction':
            status, window = CORRECTION_STATUS[e['direction']], []
            continue
        window.append(e['direction'])
        if len(window) < 2:
            continue
        last2, last3 = window[-2:], window[-3:]
        if last2 == ['down', 'down'] or ('down' in last3 and 'up' not in last3):
            status = 'shaky'
        elif last2 == ['up', 'up'] and 'down' not in last3:
            status = 'solid'
    return status


def _load_understanding() -> dict[str, dict]:
    rows = {}
    try:
        with open(UNDERSTANDING, encoding='utf-8') as f:
            for n, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    rows[row['concept']] = row
                except (json.JSONDecodeError, KeyError, TypeError) as e:
                    raise NotebookDamaged(f'{_rel(UNDERSTANDING)} line {n} is unreadable ({e}); '
                                          'fix or remove that line, nothing was changed') from e
    except FileNotFoundError:
        pass
    return rows


def _save_understanding(rows: dict[str, dict]) -> None:
    _atomic_write(UNDERSTANDING, ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows.values()))


def _entry(rows: dict[str, dict], key: str, names: dict[str, str] | None, at: str) -> dict:
    if key not in rows:
        name = names.get(key) if names is not None else _fallback_name(key)
        rows[key] = {'concept': key, 'name': name, 'status': 'seen', 'evidence': [], 'updated': at}
    return rows[key]


def _known_or_refuse(key: str, names: dict[str, str] | None, rows: dict[str, dict]) -> None:
    # A key the map does not know is almost always a typo; recording it would shade nothing real.
    if names is not None and key not in names and key not in rows:
        raise UsageError(f'{key} is not a concept in the curriculum map; use a key the resolver returned')


def _add_evidence(rows: dict[str, dict], key: str, names: dict[str, str] | None,
                  kind: str, direction: str, note: str) -> dict:
    at = _now()
    before = rows[key]['status'] if key in rows else None
    row = _entry(rows, key, names, at)
    row['evidence'].append({'at': at, 'kind': kind, 'direction': direction, 'note': _one_line(note)})
    row['status'] = compute_status(row['evidence'])
    row['updated'] = at
    return {'concept': key, 'name': row['name'], 'before': before, 'after': row['status']}


def _enc(value) -> str:
    # Plain single-line text is written bare so the student can read the file; anything
    # that would not round-trip bare (JSON-looking, multi-line, padded) is written as JSON.
    if isinstance(value, str) and value.splitlines() == [value] and value == value.strip():
        try:
            json.loads(value)
        except ValueError:
            return value
    return json.dumps(value, ensure_ascii=False)


def _dec(raw: str):
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _render_practice(front: dict, items: list[dict]) -> str:
    out = ['---'] + [f'{k}: {_enc(front[k])}' for k in FRONT_FIELDS] + ['---', '', f'# Practice: {front["topic"]}', '']
    for n, item in enumerate(items, start=1):
        out += [f'### Q{n}'] + [f'- {k}: {_enc(item[k])}' for k in ITEM_FIELDS] + ['']
    return '\n'.join(out)


def _read_practice(path: str) -> tuple[dict, list[dict]]:
    try:
        with open(path, encoding='utf-8') as f:
            lines = f.read().split('\n')
    except FileNotFoundError as e:
        raise UsageError(f'no practice set at {_rel(path)}; run practice list to see the sets') from e
    if not lines or lines[0] != '---' or '---' not in lines[1:]:
        raise NotebookDamaged(f'{_rel(path)} has no frontmatter block; it was not written by this tool')
    end = lines.index('---', 1)
    front = {}
    for line in lines[1:end]:
        name, sep, raw = line.partition(': ')
        if sep and name in FRONT_FIELDS:
            front[name] = _dec(raw)
    items, current = [], None
    for line in lines[end + 1:]:
        if re.fullmatch(r'### Q\d+', line):
            current = {}
            items.append(current)
        elif current is not None and line.startswith('- '):
            name, sep, raw = line[2:].partition(': ')
            if sep and name in ITEM_FIELDS:
                current[name] = _dec(raw)
    missing_front = [k for k in FRONT_FIELDS if k not in front]
    if missing_front:
        raise NotebookDamaged(f'{_rel(path)} frontmatter lacks {", ".join(missing_front)}')
    for n, item in enumerate(items, start=1):
        missing = [k for k in ITEM_FIELDS if k not in item]
        if missing:
            raise NotebookDamaged(f'{_rel(path)} Q{n} lacks {", ".join(missing)}')
    return front, items


def _practice_path(arg: str) -> str:
    path = os.path.realpath(arg if os.path.isabs(arg) else os.path.join(ROOT, arg))
    # Realpath on both sides so a symlinked checkout still compares equal.
    if os.path.dirname(path) != os.path.realpath(PRACTICE) or not path.endswith('.md'):
        raise UsageError(f'{arg} is not a practice set; pass the path practice new or practice list printed')
    return path


def _practice_sets() -> list[tuple[str, dict, list[dict]]]:
    try:
        names = sorted(n for n in os.listdir(PRACTICE) if n.endswith('.md') and not n.startswith('.'))
    except FileNotFoundError:
        return []
    sets = []
    for name in names:
        path = os.path.join(PRACTICE, name)
        try:
            front, items = _read_practice(path)
        except NotebookDamaged as e:
            # One damaged set should not hide the others from the list.
            print(f'skipping {e}', file=sys.stderr)
            continue
        sets.append((path, front, items))
    return sets


def _tally(path: str, front: dict, items: list[dict]) -> dict:
    attempted = sum(1 for i in items if i['outcome'] != 'unattempted')
    return {'path': _rel(path), 'topic': front['topic'], 'created': front['created'],
            'attempted': attempted, 'total': len(items), 'open': attempted < len(items)}


def _str_list(value, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise UsageError(f'{where} must be a list of non-empty strings')
    return value


def _text(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise UsageError(f'{where} must be a non-empty string')
    return value.strip()


def _validate_set(doc) -> tuple[dict, list[dict]]:
    if not isinstance(doc, dict):
        raise UsageError('practice JSON must be an object with topic, concepts, sources, formats, roundtable, items')
    rt = doc.get('roundtable')
    if not isinstance(rt, dict) or not all(isinstance(rt.get(k), str) and rt[k] for k in ('engineer', 'content', 'pedagogy')):
        raise UsageError('roundtable must give the model id for engineer, content and pedagogy')
    front = {'topic': _one_line(_text(doc.get('topic'), 'topic'), limit=120),
             'concepts': _keys(','.join(_str_list(doc.get('concepts'), 'concepts'))),
             'sources': _str_list(doc.get('sources'), 'sources'),
             'formats': _str_list(doc.get('formats'), 'formats'),
             'created': _today().isoformat(),
             'roundtable': {k: rt[k] for k in ('engineer', 'content', 'pedagogy')}}
    raw_items = doc.get('items')
    if not isinstance(raw_items, list) or not raw_items:
        raise UsageError('items must be a non-empty list')
    items = []
    for n, it in enumerate(raw_items, start=1):
        where = f'items[{n}]'
        if not isinstance(it, dict):
            raise UsageError(f'{where} must be an object')
        options = it.get('options')
        if options is not None:
            options = _str_list(options, f'{where}.options')
        src = it.get('source')
        if not isinstance(src, dict):
            raise UsageError(f'{where}.source must be an object with key and pointer')
        items.append({'format': _text(it.get('format'), f'{where}.format'),
                      'bloom': _text(it.get('bloom'), f'{where}.bloom'),
                      'concepts': _keys(','.join(_str_list(it.get('concepts'), f'{where}.concepts'))),
                      'stem': _text(it.get('stem'), f'{where}.stem'),
                      'options': options,
                      'answer': _text(it.get('answer'), f'{where}.answer'),
                      'why': _text(it.get('why'), f'{where}.why'),
                      'source': {'key': _text(src.get('key'), f'{where}.source.key'),
                                 'pointer': _text(src.get('pointer'), f'{where}.source.pointer')},
                      'student_attempts': [],
                      'outcome': 'unattempted'})
    return front, items


def cmd_init(args) -> dict:
    # created is true only when notebook/ itself is new: that is the one moment /course-init
    # mentions the notebook, and refilling a missing file inside an existing one is not.
    made = _ensure_notebook()
    return {'present': True, 'created': 'notebook/' in made, 'files_created': made}


def cmd_summary(args) -> dict:
    empty = {'present': False, 'counts': {'seen': 0, 'shaky': 0, 'solid': 0},
             'recent': [], 'solid': [], 'shaky': [], 'open_practice': []}
    if not os.path.isdir(NOTEBOOK):
        return empty
    rows = sorted(_load_understanding().values(), key=lambda r: r['updated'], reverse=True)
    counts = {s: sum(1 for r in rows if r['status'] == s) for s in ('seen', 'shaky', 'solid')}
    recent = [{'concept': r['concept'], 'name': r['name'], 'status': r['status'], 'updated': r['updated']}
              for r in rows[:RECENT_LIMIT]]
    shaky = []
    for r in rows:
        if r['status'] != 'shaky':
            continue
        # The note that pulled it down explains the shading better than whatever came last.
        pulls = [e for e in r['evidence'] if e['direction'] == 'down'] or r['evidence']
        shaky.append({'concept': r['concept'], 'name': r['name'], 'last_note': pulls[-1]['note'] if pulls else None})
    # every solid row, newest first: recent stops at ten, and "what do you think I know?" names them all
    solid = [{'concept': r['concept'], 'name': r['name']} for r in rows if r['status'] == 'solid']
    open_practice = [{k: t[k] for k in ('path', 'topic', 'attempted', 'total')}
                     for t in (_tally(*s) for s in _practice_sets()) if t['open']]
    return {'present': True, 'counts': counts, 'recent': recent, 'solid': solid, 'shaky': shaky,
            'open_practice': open_practice}


def cmd_seen(args) -> dict:
    keys = _keys(args.keys)
    _ensure_notebook()
    names, rows = _concept_names(), _load_understanding()
    added, already, unknown = [], [], []
    for key in keys:
        if key in rows:
            already.append(key)
        elif names is not None and key not in names:
            unknown.append(key)
        else:
            _entry(rows, key, names, _now())
            added.append(key)
    if added:
        _save_understanding(rows)
    out = {'added': added, 'already': already, 'unknown': unknown}
    if names is None:
        out['notes'] = ['curriculum map not found; concept names taken from the keys']
    return out


def cmd_note(args) -> dict:
    key = _keys(args.key)[0]
    note = _text(args.note, 'note')
    _ensure_notebook()
    names, rows = _concept_names(), _load_understanding()
    _known_or_refuse(key, names, rows)
    out = _add_evidence(rows, key, names, args.kind, args.direction, note)
    _save_understanding(rows)
    return out


def cmd_correct(args) -> dict:
    key = _keys(args.key)[0]
    words = _text(args.words, "student's words")
    _ensure_notebook()
    names, rows = _concept_names(), _load_understanding()
    _known_or_refuse(key, names, rows)
    out = _add_evidence(rows, key, names, 'correction', CORRECTION_DIRECTION[args.status], words)
    _save_understanding(rows)
    return out


def cmd_journal(args) -> dict:
    line = _one_line(_text(args.line, 'journal line'))
    _ensure_notebook()
    today = _today().isoformat()
    with open(JOURNAL, encoding='utf-8') as f:
        text = f.read()
    headings = re.findall(r'^## (\S+)$', text, flags=re.M)
    addition = '' if text.endswith('\n') or not text else '\n'
    if not headings or headings[-1] != today:
        addition += f'\n## {today}\n'
    addition += f'- {line}\n'
    # Append-only by design: the journal is a log, so there is nothing to replace atomically.
    with open(JOURNAL, 'a', encoding='utf-8') as f:
        f.write(addition)
    return {'date': today, 'line': line}


def cmd_record_turn(args) -> dict:
    """Journal and seen for the last matched question, once (the after-reply hook's recorder)."""
    path = os.path.join(ROOT, 'state', 'reconcile', 'turn.json')
    try:
        with open(path, encoding='utf-8') as f:
            turn = json.load(f)
    except (OSError, ValueError):
        return {'recorded': False, 'why': 'no question to record'}
    if not isinstance(turn, dict) or turn.get('recorded'):
        return {'recorded': False, 'why': 'already recorded'}
    out = {'recorded': True, 'journal': None, 'seen': None}
    question, keys = str(turn.get('question') or '').strip(), [k for k in turn.get('seen') or [] if KEY_RE.fullmatch(str(k))]
    if question and turn.get('course'):
        out['journal'] = cmd_journal(argparse.Namespace(line=question))
    if keys and not getattr(args, 'journal_only', False):
        out['seen'] = cmd_seen(argparse.Namespace(keys=','.join(keys)))
    turn['recorded'] = True
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(turn, f, ensure_ascii=False)
    os.replace(tmp, path)
    return out


def cmd_concepts(args) -> dict:
    keys = _keys(args.for_keys)
    rows = _load_understanding() if os.path.isdir(NOTEBOOK) else {}
    statuses = {k: rows[k]['status'] if k in rows else None for k in keys}
    return {'statuses': statuses, 'shaky': [k for k, s in statuses.items() if s == 'shaky']}


def cmd_practice_new(args) -> dict:
    slug = re.sub(r'[^a-z0-9]+', '-', args.slug.lower()).strip('-')[:60].strip('-')
    if not slug:
        raise UsageError('slug must contain letters or digits, e.g. renal-acid-handling')
    try:
        with open(args.json_path, encoding='utf-8') as f:
            doc = json.load(f)
    except FileNotFoundError as e:
        raise UsageError(f'no practice JSON at {args.json_path}') from e
    except json.JSONDecodeError as e:
        raise UsageError(f'practice JSON at {args.json_path} is not valid JSON ({e})') from e
    front, items = _validate_set(doc)
    _ensure_notebook()
    base = os.path.join(PRACTICE, f'{front["created"]}-{slug}')
    path, n = f'{base}.md', 2
    while os.path.exists(path):
        path, n = f'{base}-{n}.md', n + 1
    _atomic_write(path, _render_practice(front, items))
    # Practising a concept is a first touch: it enters the notebook as seen.
    names, rows = _concept_names(), _load_understanding()
    fresh = [k for k in dict.fromkeys(front['concepts'] + [c for i in items for c in i['concepts']])
             if k not in rows and (names is None or k in names)]
    for key in fresh:
        _entry(rows, key, names, _now())
    if fresh:
        _save_understanding(rows)
    return {'path': _rel(path), 'items': len(items)}


def cmd_practice_attempt(args) -> dict:
    path = _practice_path(args.path)
    text = _text(args.text, 'attempt text')
    front, items = _read_practice(path)
    if not 1 <= args.n <= len(items):
        raise UsageError(f'item {args.n} is out of range; this set has items 1 to {len(items)}')
    _ensure_notebook()
    names, rows = _concept_names(), _load_understanding()
    item = items[args.n - 1]
    item['student_attempts'].append({'at': _now(), 'text': _one_line(text, limit=1000), 'outcome': args.outcome})
    # A skip leaves the item unattempted and says nothing about understanding.
    if args.outcome != 'skipped':
        item['outcome'] = args.outcome
    _atomic_write(path, _render_practice(front, items))
    notes, skipped = [], []
    if args.outcome != 'skipped':
        for key in item['concepts']:
            if names is not None and key not in names and key not in rows:
                skipped.append(key)
                continue
            notes.append(_add_evidence(rows, key, names, 'practice', ATTEMPT_DIRECTION[args.outcome],
                                       f'{args.outcome} on practice "{front["topic"]}" Q{args.n}: {item["stem"]}'))
        if notes:
            _save_understanding(rows)
    tally = _tally(path, front, items)
    return {'path': tally['path'], 'item': args.n, 'outcome': item['outcome'], 'notes': notes,
            'unknown_concepts': skipped, 'attempted': tally['attempted'], 'total': tally['total']}


def cmd_practice_list(args) -> dict:
    sets = [_tally(*s) for s in _practice_sets()]
    return {'sets': [s for s in sets if s['open'] or not args.open]}


def cmd_practice_show(args) -> dict:
    path = _practice_path(args.path)
    front, items = _read_practice(path)
    tally = _tally(path, front, items)
    # A skipped item stays unattempted, so resuming offers it again before moving on.
    next_item = next((n for n, i in enumerate(items, start=1) if i['outcome'] == 'unattempted'), None)
    return {**tally, 'concepts': front['concepts'], 'sources': front['sources'], 'formats': front['formats'],
            'next_item': next_item, 'items': [{'n': n, **i} for n, i in enumerate(items, start=1)]}


def cmd_practice_recent_stems(args) -> dict:
    key = _keys(args.key)[0]
    cutoff = _today() - datetime.timedelta(days=STEM_WINDOW_DAYS)
    stems = []
    for _, front, items in _practice_sets():
        try:
            created = datetime.date.fromisoformat(str(front['created']))
        except ValueError:
            created = _today()  # an unreadable date counts as recent, so a repeat is avoided rather than risked
        if created >= cutoff:
            stems += [i['stem'] for i in items if key in i['concepts']]
    return {'concept': key, 'stems': stems}


parser = _Parser(prog='notebook.py', description='The student notebook (run by the answering skills).')
sub = parser.add_subparsers(dest='cmd', required=True)
sub.add_parser('init').set_defaults(func=cmd_init)
sub.add_parser('summary').set_defaults(func=cmd_summary)
p = sub.add_parser('seen')
p.add_argument('keys')
p.set_defaults(func=cmd_seen)
p = sub.add_parser('note')
p.add_argument('key')
p.add_argument('direction', choices=('up', 'down', 'neutral'))
p.add_argument('kind', choices=('practice', 'conversation'))
p.add_argument('note')
p.set_defaults(func=cmd_note)
p = sub.add_parser('correct')
p.add_argument('key')
p.add_argument('status', choices=('seen', 'shaky', 'solid'))
p.add_argument('words')
p.set_defaults(func=cmd_correct)
p = sub.add_parser('journal')
p.add_argument('line')
p.set_defaults(func=cmd_journal)
p = sub.add_parser('record-turn')
p.add_argument('--journal-only', action='store_true', help='keep the question, mark no concept seen')
p.set_defaults(func=cmd_record_turn)
p = sub.add_parser('concepts')
p.add_argument('--for', dest='for_keys', required=True)
# Accepted and ignored: the shaky list is always in the output, and older wording passes --shaky.
p.add_argument('--shaky', action='store_true')
p.set_defaults(func=cmd_concepts)
practice = sub.add_parser('practice').add_subparsers(dest='practice_cmd', required=True)
p = practice.add_parser('new')
p.add_argument('slug')
p.add_argument('json_path')
p.set_defaults(func=cmd_practice_new)
p = practice.add_parser('attempt')
p.add_argument('path')
p.add_argument('n', type=int)
p.add_argument('text')
p.add_argument('outcome', choices=('correct', 'partial', 'incorrect', 'skipped'))
p.set_defaults(func=cmd_practice_attempt)
p = practice.add_parser('list')
p.add_argument('--open', action='store_true')
p.set_defaults(func=cmd_practice_list)
p = practice.add_parser('show')
p.add_argument('path')
p.set_defaults(func=cmd_practice_show)
p = practice.add_parser('recent-stems')
p.add_argument('key')
p.set_defaults(func=cmd_practice_recent_stems)


def main(argv: list[str]) -> int:
    try:
        args = parser.parse_args(argv)
        out, code = args.func(args), 0
    except UsageError as e:
        out, code = {'error': str(e)}, 2
    except NotebookDamaged as e:
        out, code = {'error': str(e)}, 1
    except OSError as e:
        out, code = {'error': f'could not read or write the notebook ({e}); check that notebook/ is writable'}, 1
    except Exception as e:
        # Last resort: a traceback would land in the student's conversation; a JSON error stays quiet.
        out, code = {'error': f'unexpected {type(e).__name__}: {e}; report this with the command that was run'}, 1
    if code:
        print(out['error'], file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
