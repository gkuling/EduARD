"""Mechanics of the concept weave for /atlas-build: consolidate, apply, render, migrate.

Run by Claude from the repo root, never by a user. Stdlib only, no network:

    python3 .eduard/tools/weave.py consolidate --atlas atlas/<slug>
    python3 .eduard/tools/weave.py apply --atlas atlas/<slug>
    python3 .eduard/tools/weave.py render --atlas atlas/<slug>
    python3 .eduard/tools/weave.py migrate --atlas atlas/<slug>

consolidate  describers' proposals (graph/staging/proposals-w*.jsonl) plus the week entries'
             teaches and assumes -> staging/weave-worksheet.jsonl (the concept-weaver's only
             input), staging/weave-links.jsonl, staging/weave-automerge.jsonl
apply        worksheet + auto-merges + staging/weave-decisions.jsonl (or its -<shard> parts) +
             staging/weave-repairs.jsonl -> graph/concepts.jsonl, graph/links.jsonl, the week
             files' teaches, assumes and frontmatter concepts rewritten through the rename map,
             staging/merge-report.md. Repair lines: {"kind":"downgrade","src","rel","dst","to"},
             {"kind":"remap","from","to"} (to null drops the key; "redirect" is read as remap),
             {"kind":"drop","src","rel","dst"} or {"kind":"drop","key"}; any other kind is counted as an
             unreadable line
render       timeline.md skeleton and manifest.json (counts, atlas_spec_version 2)
migrate      upgrades a v1 atlas in place, exactly as docs/atlas-spec.md "v1 to v2" says

Each run prints one JSON object on stdout; diagnostics go to stderr. Exit 0 on success, 2 on a
usage error or an unreadable input. apply succeeds even when it finds prerequisite cycles or
missing concepts: its "clean" field says whether the weaver must look once more (links from
resources absent from structure.jsonl are left out and reported, never blocking). Every file is
written to a temporary sibling and moved into place, so an interrupted run never leaves half a
file, and every subcommand can simply be run again.

Gotchas: check.py imports split_week, front_fields, field_list, scalar, week_number, norm_name and
prerequisite_cycles from here, so keep their signatures. An auto-merge never happens on a shared alias alone, because two
sibling ideas often share an umbrella alias; only a name matching a name or an alias counts. In a
scoped re-run the skill carries concepts.jsonl and links.jsonl in as proposals-w-carried.jsonl;
those rows (the only ones with importance) are never auto-merged with each other and always keep
their keys.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import importlib.util
import json
import os
import re
import sys
import tempfile
import urllib.parse
from pathlib import Path

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


SPEC_VERSION = 2
CONCEPT_RELS = {'prerequisite_of', 'builds_on', 'related_to', 'part_of', 'example_of'}
RESOURCE_RELS = {'teaches', 'related_to', 'example_of'}   # a resource can illustrate an idea, not order it
REL_SPELLINGS = {'prerequisite': 'prerequisite_of', 'prereq_of': 'prerequisite_of',
                 'is_prerequisite_of': 'prerequisite_of', 'builds_upon': 'builds_on',
                 'related': 'related_to', 'relates_to': 'related_to', 'is_part_of': 'part_of',
                 'is_example_of': 'example_of', 'teach': 'teaches', 'taught_in': None}
SHARD_ROWS = 600            # above this the weaver adjudicates in alphabetical shards (step 5)
DEFAULT_WEIGHT = 0.7
DEFAULT_CONFIDENCE = 0.7
ENTRY_TEACH_WEIGHT = 0.8    # an entry's own teaches claim, when no proposal line restated it
DEFAULT_IMPORTANCE = 0.3
MAX_DEFINITIONS = 4         # per worksheet row: the weaver needs a sense of the idea, not every copy
MODEL_TIERS = {'resource_summarizer': 'haiku', 'week_describer': 'sonnet', 'concept_weaver': 'opus'}



def _load_keys():
    """.eduard/tools/keys.py, the one copy of the identity rules (slug, DISCIPLINE, TRACK_RE), so a
    migrated atlas's tracks match the ones a fresh crawl writes. Loaded by path, without leaving a
    __pycache__ folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        'ca_keys', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'keys.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


keys = _load_keys()
DISCIPLINE, TRACK_RE, slug = keys.DISCIPLINE, keys.TRACK_RE, keys.slug

FIELD_RE = re.compile(r'^- (\w+):\s?(.*)$')
FRONT_RE = re.compile(r'^(\w+):\s?(.*)$')
NULLS = ('', 'null', '~', 'None')


# ---- small shared helpers ----

def die(message: str) -> None:
    print(f'weave: {message}', file=sys.stderr)
    sys.exit(2)


def concept_key(text) -> str | None:
    text = str(text or '').strip()
    if text.startswith('concept:'):
        text = text[len('concept:'):]
    s = slug(text)
    return f'concept:{s}' if s else None


def node_key(text) -> str | None:
    """A link endpoint: resource keys pass through verbatim, anything else is read as a concept."""
    text = str(text or '').strip()
    if ':' in text and not text.startswith('concept:'):
        return text
    return concept_key(text)


def deslug(key: str) -> str:
    words = key.split(':', 1)[-1].replace('-', ' ')
    return words[:1].upper() + words[1:]


_PLURALS = (('sses', 'ss'), ('ies', 'y'), ('xes', 'x'), ('ches', 'ch'), ('shes', 'sh'), ('s', ''))


def norm_name(text) -> str:
    """The signature two names share when they differ only by case, punctuation or plural."""
    out = []
    for tok in re.findall(r'[a-z0-9]+', str(text or '').lower()):
        # 'process', 'virus', 'analysis' are singular already; stripping their s would collide them
        if len(tok) > 3 and not tok.endswith(('ss', 'us', 'is')):
            for suffix, repl in _PLURALS:
                if tok.endswith(suffix):
                    tok = tok[: -len(suffix)] + repl
                    break
        out.append(tok)
    return ' '.join(out)


def as_float(value, default: float) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return default


def as_int(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def read_jsonl(path: Path) -> list[dict]:
    """Strict: a malformed line in a graph or staging file is a broken build, never skipped."""
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        die(f'{path} is missing')
    rows = []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            die(f'{path}:{n} is not valid JSON ({exc.msg}); regenerate that file')
    return rows


def dump_jsonl(rows: list[dict]) -> str:
    # default separators and ASCII escapes: the format every existing atlas file already uses
    return ''.join(json.dumps(r) + '\n' for r in rows)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(text)
        # mkstemp creates the file 0600; keep the mode the old file had, or 0644 for a new one
        os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_manifest(atlas: Path) -> dict:
    path = atlas / 'manifest.json'
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except json.JSONDecodeError as exc:
        die(f'{path} is not valid JSON ({exc.msg}); fix it by hand before running this again')


def source_run(atlas: Path, structure: list[dict] | None = None) -> str | None:
    run = load_manifest(atlas).get('source_run')
    if run is None and structure:
        run = next((r.get('source_run') for r in structure if r.get('kind') == 'course'), None)
    return run


# ---- week files (check.py reads them through these too) ----

def split_week(lines: list[str]) -> tuple[int, list[dict]]:
    """Index of the closing frontmatter '---' (-1 when there is none) and the entries.

    Each entry is {'title', 'start', 'end', 'fields'}; fields maps a field name to
    (line index, inline value, [indices of its indented continuation lines]).
    """
    front_end = -1
    if lines and lines[0].strip() == '---':
        front_end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), -1)
    entries, cur, last = [], None, None
    for i in range(front_end + 1, len(lines)):
        line = lines[i]
        if line.startswith('### '):
            if cur:
                cur['end'] = i
            cur = {'title': line[4:].strip(), 'start': i, 'end': len(lines), 'fields': {}}
            entries.append(cur)
            last = None
            continue
        if cur is None:
            continue
        m = FIELD_RE.match(line)
        if m:
            last = m.group(1)
            cur['fields'][last] = (i, m.group(2).strip(), [])
        elif last and line[:1].isspace() and line.strip():
            cur['fields'][last][2].append(i)
        elif not line.strip():
            last = None
    return front_end, entries


def front_fields(lines: list[str], front_end: int) -> dict[str, tuple[int, str, list[int]]]:
    fields, last = {}, None
    for i in range(1, max(front_end, 0)):
        m = FRONT_RE.match(lines[i])
        if m:
            last = m.group(1)
            fields[last] = (i, m.group(2).strip(), [])
        elif last and lines[i][:1].isspace() and lines[i].strip():
            fields[last][2].append(i)
    return fields


def scalar(field) -> str | None:
    """A one-line field value without a trailing '# comment' or quotes; None when absent."""
    if field is None:
        return None
    value = re.sub(r'\s+#.*$', '', field[1]).strip().strip('\'"')
    return None if value in NULLS else value


def field_list(lines: list[str], field) -> list[str]:
    """Inline '[a, b]' or an indented '  - a' block; both appear in hand-edited atlases."""
    if field is None:
        return []
    _, value, cont = field
    if value.startswith('['):
        items = value[1:value.rfind(']') if ']' in value else len(value)].split(',')
    elif value and value not in NULLS:
        items = [value]
    else:
        items = [lines[j].strip().removeprefix('- ') for j in cont]
    return [s.strip().strip('\'"') for s in items if s.strip().strip('\'"')]


def week_number(path: Path, lines: list[str], front_end: int) -> int | None:
    week = as_int(scalar(front_fields(lines, front_end).get('week')))
    if week is None:
        digits = re.findall(r'\d+', path.stem)
        week = int(digits[0]) if digits else None
    return week


def replace_field(lines: list[str], field, new_line: str) -> None:
    """Swap a field and its continuation lines for one line, in place."""
    i, _, cont = field
    del lines[i + 1: (cont[-1] + 1) if cont else i + 1]
    lines[i] = new_line


def read_weeks(atlas: Path) -> list[tuple[Path, list[str], int, list[dict]]]:
    out = []
    for path in sorted((atlas / 'weeks').glob('*.md')):
        lines = path.read_text(encoding='utf-8').splitlines()
        front_end, entries = split_week(lines)
        out.append((path, lines, front_end, entries))
    return out


def write_lines(path: Path, lines: list[str]) -> None:
    write_atomic(path, '\n'.join(lines) + '\n')


# ---- prerequisite cycles (check.py S2 uses this too) ----

def prerequisite_cycles(links: list[dict]) -> list[dict]:
    """Strongly connected groups in the prerequisite order, with the edges that close them.

    Direction is normalised first: 'A prerequisite_of B' puts A before B, while 'A builds_on B'
    puts B before A, so the consistent pair 'X prerequisite_of Y' + 'Y builds_on X' is not a
    cycle. part_of, related_to and example_of carry no order and are ignored.
    """
    order, edge_of = collections.defaultdict(set), collections.defaultdict(list)
    for l in links:
        rel, src, dst = l.get('rel'), l.get('src'), l.get('dst')
        if not (isinstance(src, str) and isinstance(dst, str)):
            continue  # check.py passes malformed rows through; S5 reports them
        if rel == 'prerequisite_of':
            a, b = src, dst
        elif rel == 'builds_on':
            a, b = dst, src
        else:
            continue
        order[a].add(b)
        order.setdefault(b, set())
        edge_of[(a, b)].append({'src': src, 'rel': rel, 'dst': dst})
    # iterative Tarjan: a course's prerequisite chain can be deeper than the recursion limit
    index, low, on_stack, stack, groups, counter = {}, {}, set(), [], [], [0]
    for root in sorted(order):
        if root in index:
            continue
        work = [(root, iter(sorted(order[root])))]
        index[root] = low[root] = counter[0]
        counter[0] += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is None:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = set()
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        group.add(member)
                        if member == node:
                            break
                    if len(group) > 1 or node in order[node]:
                        groups.append(group)
            elif child not in index:
                index[child] = low[child] = counter[0]
                counter[0] += 1
                stack.append(child)
                on_stack.add(child)
                work.append((child, iter(sorted(order[child]))))
            elif child in on_stack:
                low[node] = min(low[node], index[child])
    cycles = []
    for group in groups:
        edges = [e for (a, b), es in sorted(edge_of.items()) if a in group and b in group for e in es]
        cycles.append({'members': sorted(group), 'edges': edges})
    return cycles


# ---- consolidate ----

def _records(obj):
    """Proposal lines arrive as single objects, lists, or {'concepts': [...], 'links': [...]}."""
    if isinstance(obj, list):
        for item in obj:
            yield from _records(item)
    elif isinstance(obj, dict) and ('concepts' in obj or 'links' in obj) and 'key' not in obj:
        for kind in ('concepts', 'links'):
            for item in obj.get(kind) or []:
                if isinstance(item, dict):
                    yield {'kind': kind[:-1], **item}
    elif isinstance(obj, dict):
        yield obj


def _normal_rel(rel) -> str | None:
    r = str(rel or '').strip().lower().replace('-', '_').replace(' ', '_')
    return REL_SPELLINGS.get(r, r) or None


def cmd_consolidate(atlas: Path) -> dict:
    staging = atlas / 'graph' / 'staging'
    files = sorted(staging.glob('proposals-w*.jsonl'))
    if not files:
        die(f'no proposals-w*.jsonl in {staging}: run the week describers (step 4) first')
    cands: dict[str, dict] = {}
    links, unreadable, concept_lines = [], 0, 0

    def cand(key: str) -> dict:
        return cands.setdefault(key, {'names': collections.Counter(), 'aliases': [], 'defs': [],
                                      'weeks': set(), 'lines': 0, 'carried': False})

    for path in files:
        digits = re.findall(r'\d+', path.stem)
        file_week = int(digits[0]) if digits else None
        for n, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw.strip().rstrip(','))
            except json.JSONDecodeError:
                unreadable += 1
                print(f'weave: {path.name}:{n} is not JSON; skipped', file=sys.stderr)
                continue
            for rec in _records(obj):
                src = rec.get('src') or rec.get('source') or rec.get('from')
                dst = rec.get('dst') or rec.get('target') or rec.get('to')
                if rec.get('kind') == 'link' or (src and dst):
                    s, d = node_key(src), node_key(dst)
                    rel = _normal_rel(rec.get('rel') or rec.get('relation') or rec.get('type'))
                    if not (s and d and rel):
                        unreadable += 1
                        continue
                    links.append({'src': s, 'rel': rel, 'dst': d,
                                  'weight': as_float(rec.get('weight'), DEFAULT_WEIGHT),
                                  'confidence': as_float(rec.get('confidence'), DEFAULT_CONFIDENCE),
                                  'week': file_week})
                    continue
                name = rec.get('name') or rec.get('title') or rec.get('label')
                key = concept_key(rec.get('key') or rec.get('id') or name)
                if not key:
                    unreadable += 1
                    continue
                c = cand(key)
                c['lines'] += 1
                # only a concepts.jsonl row carried into a scoped re-run has importance; proposals never do
                c['carried'] |= 'importance' in rec
                concept_lines += 1
                c['names'][str(name).strip() if name else deslug(key)] += 1
                aliases = rec.get('aliases') or rec.get('alias') or []
                c['aliases'] += [str(a) for a in (aliases if isinstance(aliases, list) else [aliases])]
                week = as_int(rec.get('week_introduced', rec.get('week')))
                week = file_week if week is None else week
                if week is not None:
                    c['weeks'].add(week)
                text = str(rec.get('definition') or rec.get('def') or rec.get('description') or '').strip()
                if text:
                    c['defs'].append((week, text))

    # the entries' own teaches/assumes: counts for the weaver, and teaches claims no proposal restated
    proposed = {(l['src'], l['dst']) for l in links if l['rel'] == 'teaches'}
    teachers, assumers, entry_teaches_added = collections.defaultdict(set), collections.defaultdict(set), 0
    for path, lines, front_end, entries in read_weeks(atlas):
        week = week_number(path, lines, front_end)
        for e in entries:
            res = scalar(e['fields'].get('key'))
            if not res:
                continue
            conf = as_float(scalar(e['fields'].get('confidence')), DEFAULT_CONFIDENCE)
            for k in filter(None, map(concept_key, field_list(lines, e['fields'].get('teaches')))):
                if (res, k) not in proposed:
                    proposed.add((res, k))
                    links.append({'src': res, 'rel': 'teaches', 'dst': k, 'weight': ENTRY_TEACH_WEIGHT,
                                  'confidence': conf, 'week': week})
                    entry_teaches_added += 1
                if week is not None:
                    cand(k)['weeks'].add(week)
            for k in filter(None, map(concept_key, field_list(lines, e['fields'].get('assumes')))):
                assumers[k].add(res)
                cand(k)
    for l in links:
        if l['rel'] == 'teaches':
            teachers[l['dst']].add(l['src'])
        for end in (l['src'], l['dst']):
            if end.startswith('concept:'):
                cand(end)
    referenced_only = sum(1 for c in cands.values() if not c['lines'])

    # auto-merge: a name equal to another's name or alias once case, plural and punctuation go
    parent = {k: k for k in cands}

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    by_name = collections.defaultdict(list)
    for k, c in cands.items():
        c['name_sigs'] = {norm_name(n) for n in c['names']} | {norm_name(deslug(k))}
        c['name_sigs'].discard('')
        for sig in c['name_sigs']:
            by_name[sig].append(k)
    why = collections.defaultdict(set)
    carried = {k: c['carried'] for k, c in cands.items()}
    for k, c in sorted(cands.items()):
        for sig, reason in [(s, 'names match once case, plurals and punctuation are ignored')
                            for s in c['name_sigs']] + \
                           [(norm_name(a), "a name matches another candidate's alias") for a in c['aliases']]:
            for other in by_name.get(sig, ()):
                ra, rb = find(k), find(other)
                # two concepts an earlier weave already judged stay as it left them; string rules
                # never overrule the weaver, and their keys are what students' notebooks remember
                if ra == rb or (carried[ra] and carried[rb]):
                    continue
                parent[rb] = ra
                carried[ra] |= carried[rb]
                why[ra] |= why.pop(rb, set()) | {reason}
    clusters = collections.defaultdict(list)
    for k in cands:
        clusters[find(k)].append(k)

    worksheet, automerge = [], []
    for members in clusters.values():
        # a carried concept keeps its key: students' notebooks and the snapshot refer to it
        members.sort(key=lambda k: (not cands[k]['carried'], -cands[k]['lines'], -len(teachers[k]),
                                    min(cands[k]['weeks'], default=99), len(k), k))
        canon = members[0]
        name = cands[canon]['names'].most_common(1)[0][0] if cands[canon]['names'] else deslug(canon)
        seen, aliases = {name.lower()}, []
        for k in members:
            for alias in list(cands[k]['names']) + cands[k]['aliases']:
                alias = alias.strip()
                if alias and alias.lower() not in seen:
                    seen.add(alias.lower())
                    aliases.append(alias)
        defs, def_seen = [], set()
        # the canonical candidate's own wording first: a row the weaver keeps as is ships with it
        for week, text in [d for k in members
                           for d in sorted(cands[k]['defs'], key=lambda d: d[0] if d[0] is not None else 99)]:
            if norm_name(text) not in def_seen:
                def_seen.add(norm_name(text))
                defs.append({'week': week, 'text': text})
        worksheet.append({'key': canon, 'name': name, 'aliases': aliases,
                          'definitions': defs[:MAX_DEFINITIONS],
                          'weeks': sorted(set().union(*(cands[k]['weeks'] for k in members))),
                          'teach_links': len(set().union(*(teachers[k] for k in members))),
                          'assume_links': len(set().union(*(assumers[k] for k in members)))})
        if len(members) > 1:
            automerge.append({'into': canon, 'absorbed': members[1:],
                              'names': [cands[k]['names'].most_common(1)[0][0] if cands[k]['names']
                                        else deslug(k) for k in members[1:]],
                              'why': sorted(why.get(find(canon), set()))})
    worksheet.sort(key=lambda r: r['key'])
    automerge.sort(key=lambda r: r['into'])

    write_atomic(staging / 'weave-worksheet.jsonl', dump_jsonl(worksheet))
    write_atomic(staging / 'weave-links.jsonl', dump_jsonl(links))
    write_atomic(staging / 'weave-automerge.jsonl', dump_jsonl(automerge))
    shards = [{'from': worksheet[i]['key'], 'to': worksheet[min(i + SHARD_ROWS, len(worksheet)) - 1]['key'],
               'rows': min(SHARD_ROWS, len(worksheet) - i)} for i in range(0, len(worksheet), SHARD_ROWS)]
    return {'proposal_files': len(files), 'concept_proposals': concept_lines,
            'link_proposals': len(links) - entry_teaches_added, 'entry_teaches_added': entry_teaches_added,
            'unreadable_lines': unreadable, 'candidates': len(cands), 'referenced_only': referenced_only,
            'auto_merged': sum(len(a['absorbed']) for a in automerge), 'worksheet_rows': len(worksheet),
            'shards': shards if len(worksheet) > SHARD_ROWS else [],
            'worksheet': str(staging / 'weave-worksheet.jsonl')}


# ---- apply ----

def _tolerant_jsonl(path: Path) -> tuple[list[dict], int]:
    """The weaver's lines: an unreadable one is counted, never fatal, because every key it would
    have covered is then kept as it stands (the conservative default)."""
    rows, bad = [], 0
    for n, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.strip().rstrip(','))
        except json.JSONDecodeError:
            bad += 1
            print(f'weave: {path.name}:{n} is not JSON; the keys it covers stay as they are', file=sys.stderr)
            continue
        rows += [o for o in (obj if isinstance(obj, list) else [obj]) if isinstance(o, dict)]
    return rows, bad


def _triple(d: dict) -> tuple:
    return node_key(d.get('src')), _normal_rel(d.get('rel')), node_key(d.get('dst'))


def cmd_apply(atlas: Path) -> dict:
    graph, staging = atlas / 'graph', atlas / 'graph' / 'staging'
    if not (staging / 'weave-worksheet.jsonl').exists():
        die('no weave worksheet: run "weave.py consolidate" first')
    # the shards are concatenated into weave-decisions.jsonl by the skill; read them only when it has not
    decision_files = [staging / 'weave-decisions.jsonl'] if (staging / 'weave-decisions.jsonl').exists() \
        else sorted(staging.glob('weave-decisions-*.jsonl'))
    if not decision_files:
        die('no weave-decisions.jsonl: dispatch the concept-weaver (model: opus) on the worksheet first')
    worksheet = read_jsonl(staging / 'weave-worksheet.jsonl')
    proposals = read_jsonl(staging / 'weave-links.jsonl')
    automerge = read_jsonl(staging / 'weave-automerge.jsonl') if (staging / 'weave-automerge.jsonl').exists() else []
    lines_in, bad_lines = [], 0
    for path in decision_files + [p for p in [staging / 'weave-repairs.jsonl'] if p.exists()]:
        rows_read, bad = _tolerant_jsonl(path)
        lines_in += rows_read
        bad_lines += bad
    structure = read_jsonl(graph / 'structure.jsonl')
    run = source_run(atlas, structure)
    items = {r['key']: r for r in structure if r.get('kind') == 'item' and r.get('key')}
    rows = {r['key']: r for r in worksheet}

    auto = {k: a['into'] for a in automerge for k in a.get('absorbed', [])}
    merge_to, by_canon, notes, downgrade, remap, drop = {}, {}, [], {}, {}, set()
    named, conflicts = set(), []
    for d in lines_in:
        kind = d.get('kind')
        if kind == 'report':
            notes.append(str(d.get('text', '')).strip())
        elif kind == 'downgrade':
            to = _normal_rel(d.get('to'))
            downgrade[_triple(d)] = to if to in CONCEPT_RELS else 'related_to'
        elif kind in ('remap', 'redirect'):
            a = node_key(d.get('from'))
            if a:
                remap[a] = node_key(d.get('to')) if d.get('to') else None
        elif kind == 'drop':
            if d.get('src') or d.get('dst'):
                drop.add(_triple(d))
            elif node_key(d.get('key') or d.get('from')):
                remap[node_key(d.get('key') or d.get('from'))] = None
        elif d.get('canonical'):
            canon = concept_key(d['canonical'])
            by_canon[canon] = d  # a later line for the same canonical wins
            named.add(canon)
            for m in filter(None, map(concept_key, d.get('merge') or [])):
                named.add(m)
                if m == canon:
                    continue
                if m in merge_to and merge_to[m] != canon:
                    conflicts.append(f'{m} was merged into both {merge_to[m]} and {canon}; the later line wins')
                merge_to[m] = canon
        else:
            # a misspelt repair kind or a decision with no canonical would otherwise vanish without a trace
            bad_lines += 1
            print(f'weave: a decision line of kind {kind!r} is not one apply reads; ignored', file=sys.stderr)
    removed = {k for k, v in remap.items() if v is None}
    merge_to.update({k: v for k, v in remap.items() if v and k.startswith('concept:') and v.startswith('concept:')})

    def resolve(k: str) -> str:
        walked = {k}
        while k in merge_to and merge_to[k] not in walked:
            k = merge_to[k]
            walked.add(k)
        return k

    def full(k: str) -> str | None:
        """Any key through the auto-merges, the weaver's merges and its repairs; None if dropped."""
        k = resolve(auto.get(k, k)) if k.startswith('concept:') else remap.get(k, k)
        return None if k is None or k in removed else k

    clusters = collections.defaultdict(list)
    for k in rows:
        clusters[resolve(k)].append(k)
    for canon in by_canon:
        clusters.setdefault(resolve(canon), [])

    concepts, importance_missing = {}, 0
    for target, members in clusters.items():
        if target in removed:
            continue
        d = by_canon.get(target, {})
        base = rows.get(target) or (rows[members[0]] if members else {})
        name = str(d.get('name') or base.get('name') or deslug(target)).strip()
        seen, aliases = {name.lower()}, []
        absorbed = [a for k in members for a in [rows[k].get('name', '')] + rows[k].get('aliases', [])]
        for alias in list(d.get('aliases') or []) + absorbed:
            alias = str(alias).strip()
            if alias and alias.lower() not in seen:
                seen.add(alias.lower())
                aliases.append(alias)
        definition = str(d.get('definition') or '').strip()
        if not definition:
            definition = next((df['text'] for k in [target] + members if k in rows
                               for df in rows[k].get('definitions', []) if df.get('text')), '')
        if d.get('importance') is None:
            importance_missing += 1
        concepts[target] = {'key': target, 'name': name, 'aliases': aliases, 'definition': definition,
                            'week_introduced': None,
                            'importance': as_float(d.get('importance'), DEFAULT_IMPORTANCE),
                            'source_run': run,
                            '_weeks': set().union(set(), *(rows[k].get('weeks', []) for k in members))}

    dropped, downgraded, merged = collections.Counter(), 0, {}
    missing = collections.defaultdict(list)
    for l in proposals:
        src, dst, rel = full(l['src']), full(l['dst']), _normal_rel(l.get('rel'))
        if src is None or dst is None:
            dropped['removed by the weaver'] += 1
            continue
        redirected = (src, dst) != (l['src'], l['dst'])
        if {(src, rel, dst), (l['src'], rel, l['dst'])} & drop:
            dropped['removed by the weaver'] += 1
            continue
        for key in {(src, rel, dst), (l['src'], rel, l['dst'])} & set(downgrade):
            rel, downgraded, redirected = downgrade[key], downgraded + 1, True
            break
        c_src, c_dst = src.startswith('concept:'), dst.startswith('concept:')
        if not c_dst or (not c_src and rel == 'assumes'):
            # assumes lives on the entry, not in links, and every link ends at a concept
            dropped[f'{rel} link from {"a concept" if c_src else "a resource"} to '
                    f'{"a concept" if c_dst else "a resource"}'] += 1
            continue
        if rel not in (CONCEPT_RELS if c_src else RESOURCE_RELS):
            rel, downgraded = 'related_to', downgraded + 1
        if src == dst:
            dropped['self-loop'] += 1
            continue
        gone = [k for k, known in ((src, (concepts if c_src else items)), (dst, concepts)) if k not in known]
        if gone:
            for k in gone:
                missing[k].append(f'{src} {rel} {dst}')
            continue
        # related_to has no direction, so a-b and b-a are one link
        pair = (min(src, dst), rel, max(src, dst)) if rel == 'related_to' else (src, rel, dst)
        weight = as_float(l.get('weight'), DEFAULT_WEIGHT)
        confidence = as_float(l.get('confidence'), DEFAULT_CONFIDENCE)
        prev = merged.get(pair)
        if prev:
            prev['weight'], prev['confidence'] = max(prev['weight'], weight), max(prev['confidence'], confidence)
            if not redirected:
                prev['provenance'] = 'describer'
        else:
            merged[pair] = {'src': src, 'rel': rel, 'dst': dst, 'weight': weight, 'confidence': confidence,
                            'provenance': 'weaver' if redirected else 'describer', 'source_run': run}

    # a concept with no definition ships only when something teaches it; otherwise it is a bare word
    taught = collections.defaultdict(list)
    for l in merged.values():
        if l['rel'] == 'teaches':
            taught[l['dst']].append(l['src'])
    for k in [k for k, c in concepts.items() if not c['definition'] and not taught[k]]:
        del concepts[k]
        dropped['concept with no definition that nothing teaches'] += 1
    links = []
    for l in merged.values():
        if (l['src'] in items or l['src'] in concepts) and l['dst'] in concepts:
            links.append(l)
        else:
            dropped['link to a concept dropped for having no definition'] += 1
    links.sort(key=lambda l: (l['src'], l['rel'], l['dst']))
    for k, c in concepts.items():
        weeks = [items[r]['week'] for r in taught[k] if isinstance(items.get(r, {}).get('week'), int)]
        c['week_introduced'] = min(weeks) if weeks else min(c['_weeks'], default=None)
        del c['_weeks']
    cycles = prerequisite_cycles(links)
    # a missing concept needs the weaver; a missing resource (a describer's typo, or a material a
    # scoped re-run removed) is simply left out, and never holds the weave back
    dangling = [{'key': k, 'used_in': uses[:5], 'uses': len(uses)}
                for k, uses in sorted(missing.items()) if k.startswith('concept:')]
    left_out = [{'key': k, 'used_in': uses[:5], 'uses': len(uses)}
                for k, uses in sorted(missing.items()) if not k.startswith('concept:')]

    # week entries: teaches/assumes through the rename map; frontmatter concepts from week_introduced
    rewritten, refs_removed = 0, 0
    for path, lines, front_end, entries in read_weeks(atlas):
        original = list(lines)
        for e in reversed(entries):
            # bottom-up, so rewriting one field never shifts the line numbers of the other
            present = [f for f in ('teaches', 'assumes') if f in e['fields']]
            for fname in sorted(present, key=lambda f: -e['fields'][f][0]):
                field = e['fields'][fname]
                keys = []
                for k in map(full, filter(None, map(concept_key, field_list(lines, field)))):
                    if k not in concepts:
                        refs_removed += 1
                    elif k not in keys:
                        keys.append(k)
                replace_field(lines, field, f'- {fname}: [{", ".join(keys)}]')
        week = week_number(path, lines, front_end)
        field = front_fields(lines, front_end).get('concepts')
        if field is not None and week is not None:
            intro = sorted(k for k, c in concepts.items() if c['week_introduced'] == week)
            replace_field(lines, field, 'concepts: []')
            lines[field[0] + 1:field[0] + 1] = [f'  - {k}' for k in intro]
            if intro:
                lines[field[0]] = 'concepts:'
        if lines != original:
            write_lines(path, lines)
            rewritten += 1

    write_atomic(graph / 'concepts.jsonl', dump_jsonl([concepts[k] for k in sorted(concepts)]))
    write_atomic(graph / 'links.jsonl', dump_jsonl(links))
    weaver_merges = {t: m for t, m in clusters.items() if len(m) > 1 or (m and m[0] != t)}
    not_adjudicated = sorted(k for k in rows if k not in named)
    write_atomic(staging / 'merge-report.md',
                 _merge_report(automerge=automerge, weaver_merges=weaver_merges, by_canon=by_canon, rows=rows,
                               conflicts=conflicts, not_adjudicated=not_adjudicated, dropped=dropped,
                               downgraded=downgraded, dangling=dangling, left_out=left_out, cycles=cycles, notes=notes,
                               bad_lines=bad_lines, importance_missing=importance_missing))
    return {'concepts': len(concepts), 'links': len(links),
            'teaches_links': sum(1 for l in links if l['rel'] == 'teaches'),
            'auto_merges': len(auto), 'weaver_merges': len(weaver_merges),
            'not_adjudicated': len(not_adjudicated), 'unreadable_decision_lines': bad_lines,
            'importance_defaulted': importance_missing, 'conflicts': conflicts,
            'downgraded': downgraded, 'remapped': len(remap), 'dropped': dict(dropped),
            'week_files_rewritten': rewritten, 'entry_refs_removed': refs_removed,
            'cycles': cycles, 'dangling': dangling[:100], 'dangling_total': len(dangling),
            'left_out': left_out[:100], 'left_out_total': len(left_out),
            'clean': not cycles and not dangling, 'report': str(staging / 'merge-report.md')}


def _merge_report(*, automerge, weaver_merges, by_canon, rows, conflicts, not_adjudicated, dropped,
                  downgraded, dangling, left_out, cycles, notes, bad_lines, importance_missing) -> str:
    out = ['# Merge report', '',
           f'- auto-merged by string rules: {sum(len(a.get("absorbed", [])) for a in automerge)} candidates',
           f'- merged by the concept-weaver: {len(weaver_merges)} clusters',
           f'- links downgraded (weaver repairs and unknown relations): {downgraded}',
           f'- worksheet rows the weaver did not mention (kept as they are): {len(not_adjudicated)}',
           f'- importance missing, set to {DEFAULT_IMPORTANCE}: {importance_missing}',
           f'- unreadable weaver lines: {bad_lines}']
    out += [f'- dropped, {why}: {n}' for why, n in sorted(dropped.items())]
    sections = [
        ('From the weaver', [n for n in notes if n]),
        ('Auto-merges', [f'{a["into"]} absorbed {", ".join(a.get("absorbed", []))} ({"; ".join(a.get("why", []))})'
                         for a in automerge]),
        ('Weaver merges', [f'{t} absorbed {", ".join(rows[k]["name"] for k in m if k != t and k in rows)}'
                           + (f': {by_canon[t]["note"]}' if by_canon.get(t, {}).get('note') else '')
                           for t, m in sorted(weaver_merges.items())]),
        ('Conflicts', conflicts),
        ('Not adjudicated', not_adjudicated),
        ('Missing concepts (need the weaver)',
         [f'{d["key"]}, used {d["uses"]} times, e.g. {d["used_in"][0]}' for d in dangling]),
        ('Links from resources not in structure.jsonl (left out)',
         [f'{d["key"]}, {d["uses"]} links, e.g. {d["used_in"][0]}' for d in left_out]),
        ('Prerequisite cycles (need the weaver)',
         [' / '.join(f'{e["src"]} {e["rel"]} {e["dst"]}' for e in c['edges']) for c in cycles]),
    ]
    for title, lines in sections:
        if lines:
            out += ['', f'## {title}', ''] + [f'- {x}' for x in lines]
    return '\n'.join(out) + '\n'


# ---- render ----

def _date(value: str | None) -> datetime.date | None:
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).date()
    except ValueError:
        return None


def timeline(atlas: Path, structure: list[dict], concepts: list[dict]) -> tuple[str, dict, int]:
    """timeline.md's text, the weeks it counted ({week: {keys, tracks, containers}}) and the entries
    flagged needs_review. Writes nothing: render puts it beside the manifest."""
    course = next((r for r in structure if r.get('kind') == 'course'), {})
    items = {r['key']: r for r in structure if r.get('kind') == 'item' and r.get('key')}
    start = _date(course.get('start_at'))
    run = load_manifest(atlas).get('source_run') or course.get('source_run')

    weeks, needs_review = {}, 0
    for path, lines, front_end, entries in read_weeks(atlas):
        week = week_number(path, lines, front_end)
        keys = [k for k in (scalar(e['fields'].get('key')) for e in entries) if k]
        needs_review += sum(1 for e in entries if scalar(e['fields'].get('needs_review')) == 'true')
        tracks = collections.Counter()
        for e in entries:
            track = items.get(scalar(e['fields'].get('key')), {}).get('track') or scalar(e['fields'].get('track'))
            if track:
                tracks[track] += 1
        containers = sorted({items[k]['container_key'] for k in keys if items.get(k, {}).get('container_key')})
        weeks[week] = {'keys': keys, 'tracks': tracks, 'containers': containers}
    intro = collections.defaultdict(list)
    for c in concepts:
        intro[c.get('week_introduced')].append(c)

    out = ['# Timeline: what is taught when', '',
           f'Course: {course.get("name") or atlas.name}  ·  source run: {run}', '',
           "Week 0 is everything released before the first teaching week. Dates are the source offering's;",
           "this year's come from the snapshot /graph-update writes.", '']
    table = []
    for week in sorted(weeks, key=lambda w: (w is None, w or 0)):
        w = weeks[week]
        central = sorted(intro.get(week, []), key=lambda c: (-(c.get('importance') or 0), str(c.get('name'))))
        if week is None:
            head = 'Undated'
        elif week == 0:
            head = f'Week 0: before {start:%b %d, %Y} (pre-course release)' if start else 'Week 0 (pre-course release)'
        elif start:
            a = start + datetime.timedelta(days=7 * (week - 1))
            head = f'Week {week}: {a:%b %d} to {a + datetime.timedelta(days=6):%b %d, %Y}'
        else:
            head = f'Week {week}'
        out += [f'## {head}', '', f'- materials: {len(w["keys"])}  ·  concepts introduced: {len(central)}']
        if w['tracks']:
            out.append('- tracks: ' + ', '.join(f'{t} {n}' for t, n in w['tracks'].most_common()))
        if w['containers']:
            more = len(w['containers']) - 6
            out.append('- containers: ' + ', '.join(w['containers'][:6]) + (f' and {more} more' if more > 0 else ''))
        if central:
            out.append('- most central this week: ' + ', '.join(str(c.get('name') or c.get('key')) for c in central[:8]))
        out.append('')
        table.append(f'| {"undated" if week is None else week} | {len(central)} | {len(w["keys"])} |')
    resources = sum(len(w['keys']) for w in weeks.values())
    out += ['## Coverage', '', '| week | concepts introduced | materials |', '|---|---|---|'] + table + \
           [f'| **total** | **{len(concepts)}** | **{resources}** |']
    return '\n'.join(out) + '\n', weeks, needs_review


def cmd_render(atlas: Path) -> dict:
    graph = atlas / 'graph'
    structure = read_jsonl(graph / 'structure.jsonl')
    concepts = read_jsonl(graph / 'concepts.jsonl')
    links = read_jsonl(graph / 'links.jsonl')
    course = next((r for r in structure if r.get('kind') == 'course'), {})
    items = {r['key']: r for r in structure if r.get('kind') == 'item' and r.get('key')}
    manifest = load_manifest(atlas)
    run = manifest.get('source_run') or course.get('source_run')
    text, weeks, needs_review = timeline(atlas, structure, concepts)
    write_atomic(atlas / 'timeline.md', text)

    resources = sum(len(w['keys']) for w in weeks.values())
    counts = dict(manifest.get('counts') or {})
    counts.update({'containers': sum(1 for r in structure if r.get('kind') == 'container'),
                   'resources': resources,
                   'never_released': sum(1 for r in items.values() if r.get('week') is None),
                   'concepts': len(concepts), 'links': len(links), 'weeks': len(weeks)})
    shells = sorted((graph / 'staging').glob('shells-w*.md'))
    if shells:
        # shells exist only while staging does; after finalize the last build's split is kept
        counts['templated'] = sum(p.read_text(encoding='utf-8').count('\n### ') +
                                  p.read_text(encoding='utf-8').startswith('### ') for p in shells)
        counts['described'] = resources - counts['templated']
    teaching = (atlas / 'TEACHING.md').exists()
    for key, value in (('course_slug', atlas.name), ('course_name', course.get('name')),
                       ('term', course.get('term')), ('backbone', course.get('backbone')),
                       ('source_course_id', course.get('canvas_id')), ('source_run', run),
                       ('source_kind', 'prior'), ('model_tiers', MODEL_TIERS)):
        if manifest.get(key) is None and value is not None:
            manifest[key] = value
    manifest.update({'atlas_spec_version': SPEC_VERSION,
                     'built_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                     'teaching_note': teaching, 'counts': counts,
                     'flags': {**(manifest.get('flags') or {}), 'needs_review': needs_review}})
    write_atomic(atlas / 'manifest.json', json.dumps(manifest, indent=1) + '\n')
    return {'timeline': str(atlas / 'timeline.md'), 'manifest': str(atlas / 'manifest.json'),
            'atlas_spec_version': SPEC_VERSION, 'teaching_note': teaching, 'counts': counts}


# ---- migrate ----

def folder_parts(row: dict, containers: dict[str, dict]) -> list[str]:
    """Folder names under the root files folder, outermost first. A v2 folder title is its full
    path; older crawls wrote leaf names chained by parent_key. Both read the same here."""
    chain, key, walked = [], row.get('container_key'), set()
    while key in containers and key not in walked and containers[key].get('container_type') == 'folder':
        walked.add(key)
        chain.append(str(containers[key].get('title') or ''))
        key = containers[key].get('parent_key')
    if not chain:
        return []
    parts = chain[0].split('/') if '/' in chain[0] else list(reversed(chain))
    return [p for p in parts[1:] if p.strip()]


def derive_track(row: dict, containers: dict[str, dict]) -> str | None:
    """The first folder that names a discipline, else the title's discipline prefix, else None.

    Deliberately narrower than "the first folder under the root, whatever it is called": folders
    such as 'Uploaded Media' or 'unfiled' are Canvas's own buckets, not threads of the course, and
    a reader treats a stored track as fact. A null track is honest; a wrong one misleads.
    """
    for text in folder_parts(row, containers) + [str(row.get('title') or '')]:
        m = TRACK_RE.match(slug(text))
        if m:
            return DISCIPLINE[m.group(1)]
    return None


def file_address(row: dict, course_id) -> str | None:
    """The url a v2 crawl stores for this row, given what an older crawl stored.

    v1 crawls kept a file's Canvas download link, whose verifier opens the file for anyone holding
    the link; a posted atlas would hand every student last year's files, released or not. v2
    stores the file's page in the course, which opens only for someone enrolled there.
    """
    url = row.get('url')
    if not isinstance(url, str):
        return url
    parts = urllib.parse.urlsplit(url)
    if 'verifier' not in urllib.parse.parse_qs(parts.query):
        return url
    file_id, course = as_int(row.get('canvas_id')), as_int(course_id)
    if row.get('type') == 'file' and parts.scheme and parts.netloc and file_id is not None and course is not None:
        return f'{parts.scheme}://{parts.netloc}/courses/{course}/files/{file_id}'
    return None


def cmd_migrate(atlas: Path) -> dict:
    manifest_path, structure_path = atlas / 'manifest.json', atlas / 'graph' / 'structure.jsonl'
    manifest = load_manifest(atlas)
    before = manifest.get('atlas_spec_version', 1)
    if isinstance(before, int) and before > SPEC_VERSION:
        die(f'this atlas is spec version {before}, newer than this tool knows; nothing changed')
    try:
        raw_lines = structure_path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        die(f'{structure_path} is missing; is --atlas the atlas folder?')
    rows = []
    for n, line in enumerate(raw_lines, 1):
        try:
            rows.append(json.loads(line) if line.strip() else None)
        except json.JSONDecodeError as exc:
            die(f'{structure_path}:{n} is not valid JSON ({exc.msg}); nothing changed')
    containers = {r['key']: r for r in rows if r and r.get('kind') == 'container' and r.get('key')}

    course_id = manifest.get('source_course_id')
    changed_files, tracks, rows_tracked, links_replaced = [], {}, 0, 0
    for n, r in enumerate(rows):
        if not r or r.get('kind') != 'item' or not r.get('key'):
            continue
        track = r.get('track') or derive_track(r, containers)
        if track:
            tracks[r['key']] = track
        add_track = bool(track and not r.get('track'))
        url = file_address(r, course_id)
        replace_link = url != r.get('url')
        if add_track or replace_link:
            # rebuilt rather than updated so source_run stays the last field, as crawl.py writes it
            new = {k: v for k, v in r.items() if k not in ('track', 'source_run')}
            if 'url' in r:
                new['url'] = url
            if track or 'track' in r:
                new['track'] = track
            if 'source_run' in r:
                new['source_run'] = r['source_run']
            raw_lines[n] = json.dumps(new)
            if add_track:
                rows_tracked += 1
            if replace_link:
                links_replaced += 1
    if rows_tracked or links_replaced:
        write_atomic(structure_path, '\n'.join(raw_lines) + '\n')
        changed_files.append('graph/structure.jsonl')

    entries_tracked = 0
    for path, lines, front_end, entries in read_weeks(atlas):
        count = 0
        for e in reversed(entries):
            f = e['fields']
            track = tracks.get(scalar(f.get('key')))
            if not track:
                continue
            if 'track' in f:
                if scalar(f['track']):
                    continue
                replace_field(lines, f['track'], f'- track: {track}')
            else:
                # after week (the field order docs/atlas-spec.md shows), else after key
                anchor = f.get('week') or f.get('role') or f.get('type') or f.get('key')
                if anchor is None:
                    continue
                lines.insert((anchor[2][-1] if anchor[2] else anchor[0]) + 1, f'- track: {track}')
            count += 1
        if count:
            write_lines(path, lines)
            entries_tracked += count
            changed_files.append(f'weeks/{path.name}')

    added = []
    if manifest.get('atlas_spec_version') != SPEC_VERSION:
        added.append('atlas_spec_version')
    if 'source_kind' not in manifest:
        added.append('source_kind')
    if 'teaching_note' not in manifest:
        added.append('teaching_note')
    if added:
        has_note, new = (atlas / 'TEACHING.md').exists(), {}
        for k, v in manifest.items():
            new[k] = v
            if k == 'atlas_spec_version':   # the v2 fields sit beside the version that introduced them
                new['source_kind'] = manifest.get('source_kind', 'prior')
                new['teaching_note'] = manifest.get('teaching_note', has_note)
        new['atlas_spec_version'] = SPEC_VERSION
        new.setdefault('source_kind', 'prior')
        new.setdefault('teaching_note', has_note)
        write_atomic(manifest_path, json.dumps(new, indent=1) + '\n')
        changed_files.append('manifest.json')

    return {'atlas': str(atlas), 'changed': bool(changed_files), 'spec_version': {'from': before, 'to': SPEC_VERSION},
            'manifest_fields_set': added, 'structure_rows_tracked': rows_tracked,
            'file_links_replaced': links_replaced,
            'week_entries_tracked': entries_tracked,
            'items_without_track': sum(1 for r in rows if r and r.get('kind') == 'item' and r.get('key') not in tracks),
            'tracks': dict(collections.Counter(tracks.values()).most_common()),
            'files_rewritten': changed_files}


# ---- entry point ----

COMMANDS = {'consolidate': (cmd_consolidate, 'proposals and entries to the weaver worksheet'),
            'apply': (cmd_apply, 'worksheet and weaver decisions to concepts.jsonl and links.jsonl'),
            'render': (cmd_render, 'timeline.md and manifest.json'),
            'migrate': (cmd_migrate, 'upgrade a v1 atlas to spec v2 in place')}

parser = argparse.ArgumentParser(description='Concept weave mechanics for /atlas-build.')
sub = parser.add_subparsers(dest='command', required=True)
for _name, (_fn, _help) in COMMANDS.items():
    sub.add_parser(_name, help=_help).add_argument('--atlas', required=True,
                                                   help='the atlas folder, e.g. atlas/<slug>')


def main(command: str, atlas: str) -> None:
    path = Path(atlas)
    if not (path / 'graph').is_dir():
        die(f'{path} has no graph/ folder; pass the atlas folder itself, e.g. --atlas atlas/<slug>')
    result = COMMANDS[command][0](path)
    json.dump(result, sys.stdout, indent=1)
    print()


if __name__ == '__main__':
    main(**vars(parser.parse_args()))
