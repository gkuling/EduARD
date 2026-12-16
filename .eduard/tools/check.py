"""Structural check of an atlas, the gate of /atlas-build step 6. Run by Claude, never by a user.

    python3 .eduard/tools/check.py --atlas atlas/<slug>

S1  dangling references: every entry's teaches and assumes, every frontmatter concept and every
    link src/dst resolves, and every entry describes an item in structure.jsonl
S2  prerequisite acyclicity over prerequisite_of and builds_on, direction normalised
S3  primary resources that teach nothing (entries at confidence 0.3 or below are exempt: they were
    reduced to their verified facts on purpose)
S4  week stamps: each entry's week is an integer equal to its file's week and its item's week;
    each concept has an integer week_introduced
S5  schema: every JSONL line parses; required fields present; type, role, bloom, rel and
    provenance from the allowed sets; link ends of the right kind (teaches runs resource to
    concept; prerequisite_of, builds_on and part_of join concepts; related_to and example_of end
    at a concept); confidence, weight and importance within 0 to 1; keys unique
S6  verbatim-span suspects: a run of 26 or more words shared by an entry or concept definition and
    an extracted text in graph/staging/text/; skipped once staging is gone (after finalize)
S7  alias candidates: concepts whose names match once case, plurals and punctuation are ignored,
    or whose name is another concept's alias. Advisory: it warns and never fails the gate.

stdout carries one plain line per finding ('S3 fail: ...', 'S7 warn: ...') and nothing when the
atlas is clean; stderr carries one summary line. Exit 0 when nothing failed (warnings allowed), 1
when anything failed, 2 on a usage error. Stdlib only, no network, read-only.
"""
from __future__ import annotations

import argparse
import collections
import itertools
import json
import re
import sys
from pathlib import Path

# weave.py sits beside this file and owns the week-file parser and the cycle finder; set before
# the import so reading it never leaves a __pycache__ folder inside the repository
sys.dont_write_bytecode = True
from weave import field_list, front_fields, norm_name, prerequisite_cycles, scalar, split_week, week_number

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ITEM_TYPES = {'page', 'assignment', 'quiz', 'file', 'external_url', 'discussion_announcement', 'calendar_event'}
ROLES = {'primary', 'supplementary', 'assessment', 'administrative'}
BLOOMS = {'remember', 'understand', 'apply', 'analyze', 'evaluate', 'create'}
RELS = {'teaches', 'prerequisite_of', 'builds_on', 'related_to', 'part_of', 'example_of'}
# related_to and example_of may also start at a resource ('this question image is an example of X');
# these three order or compose ideas, so only concepts can stand at either end
ORDER_RELS = {'prerequisite_of', 'builds_on', 'part_of'}
PROVENANCE = {'describer', 'weaver'}
REQUIRED = ('key', 'type', 'role', 'week', 'what_it_is', 'bloom', 'teaches', 'assumes', 'confidence')
REQUIRED_DEGRADED = ('key', 'type', 'week', 'what_it_is', 'teaches', 'confidence')
DEGRADED = 0.3              # docs/atlas-spec.md: an entry reduced to its verified facts
VERBATIM_WORDS = 26         # the describe-don't-reproduce limit is 25
MAX_LINES = 100             # per check and severity; the rest are counted, not listed
WORD_RE = re.compile(r'[^\W_]+')

findings: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)


def fail(check: str, text: str) -> None:
    findings[check].append(('fail', text))


def warn(check: str, text: str) -> None:
    findings[check].append(('warn', text))


def unit(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def read_rows(atlas: Path, rel: str) -> list[tuple[int, dict]]:
    """Every parseable line with its line number; the rest are S5 failures, never skipped silently."""
    path = atlas / rel
    if not path.exists():
        fail('S5', f'{rel} is missing')
        return []
    rows = []
    for n, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            fail('S5', f'{rel} line {n} is not valid JSON ({exc.msg})')
            continue
        if isinstance(obj, dict):
            rows.append((n, obj))
        else:
            fail('S5', f'{rel} line {n} is not a JSON object')
    return rows


def read_entries(atlas: Path) -> tuple[list[dict], list[tuple[str, str]]]:
    entries, front = [], []
    for path in sorted((atlas / 'weeks').glob('*.md')):
        lines = path.read_text(encoding='utf-8').splitlines()
        front_end, blocks = split_week(lines)
        where = f'weeks/{path.name}'
        week = week_number(path, lines, front_end)
        front += [(where, k) for k in field_list(lines, front_fields(lines, front_end).get('concepts'))]
        for b in blocks:
            f = b['fields']
            text = ' '.join(re.sub(r'^- \w+:\s*>?', '', lines[i]) for i in range(b['start'] + 1, b['end']))
            entries.append({'where': where, 'file_week': week, 'title': b['title'], 'fields': set(f),
                            'key': scalar(f.get('key')), 'type': scalar(f.get('type')),
                            'role': scalar(f.get('role')), 'bloom': scalar(f.get('bloom')),
                            'week': scalar(f.get('week')), 'confidence': scalar(f.get('confidence')),
                            'needs_review': scalar(f.get('needs_review')),
                            'teaches': field_list(lines, f.get('teaches')),
                            'assumes': field_list(lines, f.get('assumes')), 'text': text})
    return entries, front


def label(e: dict) -> str:
    return f'{e["where"]} entry {e["key"] or repr(e["title"])}'


def confidence(e: dict) -> float | None:
    try:
        return float(e['confidence'])
    except (TypeError, ValueError):
        return None


def check_schema(structure, concepts, links, entries, items) -> None:
    seen = set()
    if not any(r.get('kind') == 'course' for _, r in structure):
        fail('S5', 'graph/structure.jsonl has no course row')
    for n, r in structure:
        where = f'graph/structure.jsonl line {n}'
        if r.get('kind') not in ('course', 'container', 'item'):
            fail('S5', f'{where} has kind {r.get("kind")!r}; expected course, container or item')
        if r.get('key') in seen:
            fail('S5', f'{where} repeats key {r.get("key")}; keys must be unique (collisions take -2, -3)')
        seen.add(r.get('key'))
        if r.get('kind') == 'item':
            if not r.get('key') or not isinstance(r.get('title'), str):
                fail('S5', f'{where} is an item without a key or title')
            if r.get('type') not in ITEM_TYPES:
                fail('S5', f'{where} has item type {r.get("type")!r}')
            if r.get('track') is not None and not isinstance(r.get('track'), str):
                fail('S5', f'{where} has a track that is not text')
        elif r.get('kind') == 'container' and r.get('container_type') not in ('module', 'folder'):
            fail('S5', f'{where} has container_type {r.get("container_type")!r}')
    seen = set()
    for n, c in concepts:
        where = f'graph/concepts.jsonl line {n}'
        key = c.get('key')
        if not isinstance(key, str) or not key.startswith('concept:'):
            fail('S5', f'{where} has key {key!r}; concept keys start with concept:')
        if key in seen:
            fail('S5', f'{where} repeats {key}')
        seen.add(key)
        if not isinstance(c.get('name'), str) or not c['name'].strip():
            fail('S5', f'{where} ({key}) has no name')
        if not isinstance(c.get('definition'), str):
            fail('S5', f'{where} ({key}) has no definition field')
        if not isinstance(c.get('aliases', []), list) or not all(isinstance(a, str) for a in c.get('aliases', [])):
            fail('S5', f'{where} ({key}) has aliases that are not a list of names')
        if not unit(c.get('importance')):
            fail('S5', f'{where} ({key}) has importance {c.get("importance")!r}; expected 0 to 1')
    for n, l in links:
        where = f'graph/links.jsonl line {n}'
        src, rel, dst = l.get('src'), l.get('rel'), l.get('dst')
        if rel not in RELS:
            fail('S5', f'{where} has rel {rel!r}')
        elif not (isinstance(src, str) and isinstance(dst, str)):
            fail('S5', f'{where} lacks src or dst')
        elif rel == 'teaches' and (src.startswith('concept:') or not dst.startswith('concept:')):
            fail('S5', f'{where}: teaches runs from a resource to a concept, not {src} to {dst}')
        elif rel in ORDER_RELS and not (src.startswith('concept:') and dst.startswith('concept:')):
            fail('S5', f'{where}: {rel} joins two concepts, not {src} and {dst}')
        elif not dst.startswith('concept:'):
            fail('S5', f'{where}: {rel} must end at a concept, not {dst}')
        for field in ('weight', 'confidence'):
            if field in l and not unit(l[field]):
                fail('S5', f'{where} has {field} {l[field]!r}; expected 0 to 1')
        if 'provenance' in l and l['provenance'] not in PROVENANCE:
            fail('S5', f'{where} has provenance {l["provenance"]!r}; expected describer or weaver')
    seen = {}
    for e in entries:
        conf = confidence(e)
        needed = REQUIRED_DEGRADED if conf is not None and conf <= DEGRADED else REQUIRED
        missing = [f for f in needed if f not in e['fields']]
        if missing:
            fail('S5', f'{label(e)} lacks {", ".join(missing)}')
        if e['key'] in seen:
            fail('S5', f'{label(e)} is described twice (also in {seen[e["key"]]})')
        seen[e['key']] = e['where']
        if e['role'] is not None and e['role'] not in ROLES:
            fail('S5', f'{label(e)} has role {e["role"]!r}')
        if e['bloom'] is not None and e['bloom'] not in BLOOMS:
            fail('S5', f'{label(e)} has bloom {e["bloom"]!r}')
        if 'confidence' in e['fields'] and not (conf is not None and 0 <= conf <= 1):
            fail('S5', f'{label(e)} has confidence {e["confidence"]!r}; expected 0 to 1')
        if e['needs_review'] not in (None, 'true', 'false'):
            fail('S5', f'{label(e)} has needs_review {e["needs_review"]!r}; expected true or false')
        item = items.get(e['key'])
        if item and e['type'] and e['type'] != item.get('type'):
            fail('S5', f'{label(e)} says type {e["type"]}, structure.jsonl says {item.get("type")}')


def check_verbatim(atlas: Path, entries, concepts) -> str | None:
    """S6. Returns the reason it was skipped, or None when it ran."""
    text_dir = atlas / 'graph' / 'staging' / 'text'
    sources = sorted(text_dir.glob('*.txt')) if text_dir.is_dir() else []
    if not sources:
        return 'graph/staging/text holds no extracted text, as after finalize'
    # index the atlas side (small) and stream the sources (large); hashed shingles keep memory flat
    index = collections.defaultdict(set)
    owners = [(label(e), e['text']) for e in entries] + \
             [(f'graph/concepts.jsonl {c.get("key")} definition', str(c.get('definition') or '')) for _, c in concepts]
    for owner, text in owners:
        words = WORD_RE.findall(text.lower())
        for i in range(len(words) - VERBATIM_WORDS + 1):
            index[hash(tuple(words[i:i + VERBATIM_WORDS]))].add(owner)
    for src in sources:
        words = WORD_RE.findall(src.read_text(encoding='utf-8', errors='replace').lower())
        run, best, prev = {}, {}, set()
        for i in range(len(words) - VERBATIM_WORDS + 1):
            hit = index.get(hash(tuple(words[i:i + VERBATIM_WORDS])), set())
            for owner in hit:
                run[owner] = run.get(owner, 0) + 1 if owner in prev else 1
                best[owner] = max(best.get(owner, 0), run[owner])
            prev = hit
        for owner, n in sorted(best.items()):
            fail('S6', f'{owner} shares a {n + VERBATIM_WORDS - 1}-word run with the extracted text '
                       f'{src.name}; restate it in the describer\'s own words')
    return None


def main(atlas: str) -> None:
    root = Path(atlas)
    if not (root / 'graph').is_dir() or not (root / 'weeks').is_dir():
        print(f'check: {root} has no graph/ or weeks/ folder; pass the atlas folder, e.g. --atlas atlas/<slug>',
              file=sys.stderr)
        sys.exit(2)
    structure = read_rows(root, 'graph/structure.jsonl')
    concepts = read_rows(root, 'graph/concepts.jsonl')
    links = read_rows(root, 'graph/links.jsonl')
    entries, front = read_entries(root)
    items = {r['key']: r for _, r in structure if r.get('kind') == 'item' and r.get('key')}
    concept_keys = {c.get('key') for _, c in concepts}

    for e in entries:                                                     # S1
        if e['key'] and e['key'] not in items:
            fail('S1', f'{label(e)} describes an item that is not in structure.jsonl')
        for fname in ('teaches', 'assumes'):
            for k in e[fname]:
                if k not in concept_keys:
                    fail('S1', f'{label(e)} {fname} {k}, which is not in concepts.jsonl')
    for where, k in front:
        if k not in concept_keys:
            fail('S1', f'{where} frontmatter lists {k}, which is not in concepts.jsonl')
    for n, l in links:
        for end in ('src', 'dst'):
            k = l.get(end)
            if isinstance(k, str) and k not in (concept_keys if k.startswith('concept:') else items):
                fail('S1', f'graph/links.jsonl line {n} {end} {k} does not resolve')

    for c in prerequisite_cycles([l for _, l in links]):                  # S2
        edges = ' / '.join(f'{e["src"]} {e["rel"]} {e["dst"]}' for e in c['edges'])
        fail('S2', f'prerequisite cycle among {", ".join(c["members"])}: {edges}')

    taught = {l.get('src') for _, l in links if l.get('rel') == 'teaches'}   # S3
    for e in entries:
        conf = confidence(e)
        if e['role'] == 'primary' and not e['teaches'] and e['key'] not in taught \
                and not (conf is not None and conf <= DEGRADED):
            fail('S3', f'{label(e)} is a primary resource that teaches no concept')

    for e in entries:                                                     # S4
        try:
            week = int(e['week'])
        except (TypeError, ValueError):
            fail('S4', f'{label(e)} has no whole-number week')
            continue
        if e['file_week'] is not None and week != e['file_week']:
            fail('S4', f'{label(e)} says week {week} but sits in the week {e["file_week"]} file')
        stamped = items.get(e['key'], {}).get('week')
        if e['key'] in items and stamped != week:
            fail('S4', f'{label(e)} says week {week}, structure.jsonl says {stamped}')
    for n, c in concepts:
        w = c.get('week_introduced')
        if not isinstance(w, int) or isinstance(w, bool) or w < 0:
            fail('S4', f'graph/concepts.jsonl line {n} ({c.get("key")}) has week_introduced {w!r}')

    check_schema(structure, concepts, links, entries, items)             # S5
    skipped = check_verbatim(root, entries, concepts)                    # S6

    by_name = collections.defaultdict(list)                              # S7
    for _, c in concepts:
        by_name[norm_name(c.get('name'))].append(c)
    pairs = {}
    for group in by_name.values():
        for a, b in itertools.combinations(group, 2):
            pairs[tuple(sorted((a['key'], b['key'])))] = 'names match once case, plurals and punctuation are ignored'
    for _, c in concepts:
        for alias in c.get('aliases') or []:
            for other in by_name.get(norm_name(alias), []):
                pair = tuple(sorted((c['key'], other['key'])))
                if other['key'] != c['key'] and pair not in pairs:
                    pairs[pair] = f'{other["key"]} is named like an alias of {c["key"]} ({alias!r})'
    for (a, b), why in sorted(pairs.items()):
        warn('S7', f'{a} and {b} may be one idea: {why}')

    summary = []
    for check in ('S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7'):
        found = findings.get(check, [])
        for severity in ('fail', 'warn'):
            lines = [t for s, t in found if s == severity]
            for text in lines[:MAX_LINES]:
                print(f'{check} {severity}: {text}')
            if len(lines) > MAX_LINES:
                print(f'{check} {severity}: and {len(lines) - MAX_LINES} more like these')
        fails, warns = sum(s == 'fail' for s, _ in found), sum(s == 'warn' for s, _ in found)
        if check == 'S6' and skipped:
            summary.append(f'S6 skipped ({skipped})')
        else:
            summary.append(f'{check} ' + (', '.join(p for p in (f'{fails} failed' if fails else '',
                                                                f'{warns} warnings' if warns else '') if p) or 'pass'))
    print('[check] ' + ' | '.join(summary), file=sys.stderr)
    sys.exit(1 if any(s == 'fail' for found in findings.values() for s, _ in found) else 0)


parser = argparse.ArgumentParser(description='Structural check of an atlas (S1 to S7).')
parser.add_argument('--atlas', required=True, help='the atlas folder, e.g. atlas/<slug>')

if __name__ == '__main__':
    main(**vars(parser.parse_args()))
