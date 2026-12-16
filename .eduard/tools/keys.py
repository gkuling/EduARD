"""The identity rules of the curriculum map, in one place: stable keys, collisions, the discipline track, session tags, the locate-only rule and the folder gate; loaded by path, never run.

crawl.py (atlas-build, which writes the map), sync.py (which lists this year's course), reconcile.py
(which matches the two years), weave.py (atlas-build, `migrate`) and resolve.py (which reads the result
at answer time) load this file with importlib, the way they load extract.py. A map and a snapshot agree only while every
writer and reader derives the same key from the same title, so the rule lives here once; sync.py still
self-tests it against the map on disk before a sync, because a posted map may have been written by an
older build.

The rules, as docs/atlas-spec.md states them:
- "Stable keys": `<type>:<normalized-title>`, the type verbatim, the title slugged (lowercase, every
  character outside a-z0-9 to `-`, runs collapsed, ends trimmed), nothing stripped, so a file keeps its
  extension (`file:cbb2-reading-2025-pdf`). Two items normalizing alike get -2, -3: the bare key goes
  to the title without a trailing `_` (the graded or original one), then Canvas id order.
- "track": folders below the root first, then the title; the discipline must open the name after an
  optional year and end at a hyphen, a digit or the end, mapped through DISCIPLINE to its canonical
  slug; null when nothing matches.
- playbook rule 2a, locate-only: a file or page whose title names a roster or a table, group, room or
  partner list is pointed to and never read. Matched on files and pages only, because an assignment
  called "Group Assignment 2" is a group project, not a list of names. A false positive costs one
  description; a false negative puts names into the atlas, so the pattern errs wide.
- the folder gate (playbook gotcha 3): a file takes the hiding, unpublishing and schedule of every folder
  above it, which the file record itself does not say; map and snapshot must gate a file alike.

Gotchas:
- Changing any rule here changes every key the next crawl writes: an existing posted map then fails
  sync.py's self-test on every student's machine until it is rebuilt and re-posted. Change it with a
  rebuild, never alone.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
"""
from __future__ import annotations

import collections
import datetime
import re


def slug(text: str) -> str:
    return re.sub(r'-+', '-', re.sub(r'[^a-z0-9]', '-', text.lower())).strip('-')


def key_for(typ: str, title: str) -> str:
    return f'{typ}:{slug(title)}'


def resolve_collisions(rows: list[dict]) -> list[dict]:
    """rows: dicts with raw 'key', 'title', 'canvas_id'; duplicate keys get -2, -3... in place.
    The bare key goes to the title without a trailing '_' (the graded/original one), then id order."""
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r['key']].append(r)
    for k, g in groups.items():
        if len(g) == 1:
            continue
        g.sort(key=lambda r: (1 if (r.get('title') or '').rstrip().endswith('_') else 0,
                              r.get('canvas_id') or 0))
        for i, r in enumerate(g[1:], start=2):
            r['key'] = f'{k}-{i}'
    return rows


# ---- discipline track ----
DISCIPLINE = {'fa': 'anatomy', 'anatomy': 'anatomy', 'cbb': 'cbb', 'cancer': 'cancer',
              'genetics': 'genetics', 'imm': 'immunology', 'immunology': 'immunology',
              'micro': 'microbiology', 'microbio': 'microbiology', 'microbiology': 'microbiology',
              'path': 'pathology', 'pathology': 'pathology', 'pharm': 'pharmacology',
              'pharmacology': 'pharmacology', 'histo': 'histology', 'histology': 'histology',
              'dev': 'dev-bio', 'devbio': 'dev-bio', 'dev-bio': 'dev-bio',
              'developmental-biology': 'dev-bio', 'clinic': 'clinic', 'clinics': 'clinic'}
# Longest spelling first, so "microbiology" is not read as "micro" + "biology"; resolve.py builds its
# session-tag pattern from this same alternation.
DISCIPLINE_RE = '|'.join(sorted(DISCIPLINE, key=len, reverse=True))
# The discipline must open the name (after an optional year) and end at a word or number boundary,
# so "Path 7 Reading" is pathology but "Pathway overview" and "Faculty directory" are nothing.
TRACK_RE = re.compile(rf'(?:20\d\d-)?({DISCIPLINE_RE})(?=-|\d|$)')


def track_for(title: str | None, folder_path: str | None = None) -> str | None:
    """Canonical discipline or None. A file's folders (below the root) are tried before its title
    because teaching teams file by discipline far more consistently than they name files."""
    for part in (folder_path or '').split('/')[1:] + [title or '']:
        m = TRACK_RE.match(slug(part))
        if m:
            return DISCIPLINE[m.group(1)]
    return None


# ---- session tags ----
# 'discipline-N', read from a title or a folder name: how a material is placed on this year's session,
# and how a session finds its calendar event. A number above MAX_SESSION_NUMBER is a year.
MAX_SESSION_NUMBER = 30
SESSION_RE = re.compile(rf'(?:^|-)({DISCIPLINE_RE})-?(?:session-?)?(\d+)[a-z]?(?:-?(?:and-?|&-?)?(\d+)\b)?')


def session_tags(text: str | None) -> set[str]:
    """All 'discipline-N' tags in a title or path ('Anatomy 10 & 11 abdomen' -> two tags)."""
    tags = set()
    for m in SESSION_RE.finditer(slug(text or '')):
        for n in (m.group(2), m.group(3)):
            if n and int(n) <= MAX_SESSION_NUMBER:
                tags.add(f'{DISCIPLINE[m.group(1)]}-{int(n)}')
    return tags


# ---- locate-only documents (playbook rule 2a) ----
LOCATE_ONLY_RE = re.compile(
    r'(?:^|-)(?:rosters?|pairings'
    r'|(?:lab|table|group|team|society|societies|small-group|seating|room|partner|dissection)'
    r'-(?:assignments?|lists?|groups?|pairs?|pairings?|rosters?)'
    r'|seating-charts?|sign-?up-sheets?|class-lists?|student-(?:lists?|groups?|director(?:y|ies))'
    r'|photo-director(?:y|ies))(?:-|$)')

def is_locate_only(typ: str | None, *titles: str | None, struct_row: dict | None = None) -> bool:
    """True for a locate-only document: flagged by crawl.py, or a file or page whose title (the map's
    or this year's) matches the rule. Applied at answer time too, so it covers maps built before the
    flag and items renamed since."""
    if (struct_row or {}).get('locate_only'):
        return True
    return typ in ('file', 'page') and any(LOCATE_ONLY_RE.search(slug(t or '')) for t in titles)


# The companion's own delivery file (posted by /atlas-publish into folder eduard) is not course
# material: left in, a crawl would describe it and a look would list it as course material.
ATLAS_ZIP_RE = re.compile(r'atlas-[a-z0-9-]+-v\d+\.zip(?:\.sha256)?')


# ---- timestamps and the folder gate ----

def ts(stamp: str | None) -> datetime.datetime | None:
    """A Canvas timestamp as an aware datetime; None for none."""
    if not stamp:
        return None
    dt = datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def latest(*stamps: str | None) -> str | None:
    dated = [(ts(s), s) for s in stamps if s]
    return max(dated)[1] if dated else None


def earliest(*stamps: str | None) -> str | None:
    dated = [(ts(s), s) for s in stamps if s]
    return min(dated)[1] if dated else None


def folder_states(folders: dict) -> dict:
    """What each folder passes down to its files: Canvas applies a folder's hiding, unpublishing and
    schedule to everything inside it (an instructor's file listing shows those files as open)."""
    states = {}
    for fid in folders:
        state = {'hidden': False, 'locked': False, 'unlock_at': None, 'lock_at': None}
        cur, seen = fid, set()
        while cur in folders and cur not in seen:
            seen.add(cur)
            f = folders[cur]
            state['hidden'] |= bool(f.get('hidden') or f.get('hidden_for_user'))
            state['locked'] |= bool(f.get('locked') or f.get('locked_for_user'))
            state['unlock_at'] = latest(state['unlock_at'], f.get('unlock_at'))
            state['lock_at'] = earliest(state['lock_at'], f.get('lock_at'))
            cur = f.get('parent_folder_id')
        states[fid] = state
    return states
