"""EduARD matcher: run by the hook and the answering skills, never by users.

One deterministic, network-free call turns a student's message into everything an answer needs
before a model token is spent: the concepts it touches and whether a released material of THIS year
teaches each, the released sources to read, what is listed but still closed, what still has to be
read into this copy first (the reading tier), the released prerequisites of a held concept, graded
items on the matched sessions, and how old the picture is. It reads the posted map (atlas/), this
year's listing (state/snapshot/), the ledger and this copy's own descriptions (state/reconcile/) and
the notebook. reconcile.py's cheap tier runs first, inside this call, so the map read is always a
reconciled one. Stdlib only.

    python3 .eduard/tools/resolve.py "<student message>"
    python3 .eduard/tools/resolve.py "<student message>" --attach <scratchpad>/reconcile
    python3 .eduard/tools/resolve.py --session <track>-<n>   # the course's own session tags work too
    python3 .eduard/tools/resolve.py "quiz me" --week 5   # every session dated in this year's week 5
    python3 .eduard/tools/resolve.py --concept concept:<key>
    python3 .eduard/tools/resolve.py --neighborhood concept:<key>

Output: one JSON object on stdout, complete, one row per line; nothing on stderr. It is read whole:
never piped, filtered or redirected. Nothing is cut to a count: a relevance floor (FLOOR) is the
only limit on what is returned. The keys are described below.
  turn: "no_picture" (no listing: G7.3), "read_first" (read_first is not empty: read, then run this
  again with --attach), "held" (every matched concept is held: G4), "part_held", "released".
  concepts[].status: "released" (a released material of this year is attached), "unread" (the only
  material that may teach it is waiting to be read here), "unlisted" (G4.7), "held" (nothing
  released is attached). A held concept carries `primer`, its own definition, and `date` only when
  this year's Canvas gives one: a listed material's opening time, or this year's calendar event for
  the session that material sits on.
  The new or changed pages and files this message touches are split by whether reading them can
  change the answer (docs/architecture.md, "Answer first, read after"):
  read_first: may be the only released source of a matched concept (it would be held or unread
    without them), within READ_BUDGET_SECONDS of readers; the answer waits for these alone.
  deferred: the same kind, over the budget or past READ_CAP_SECONDS of reading: answered now from
    the map, read after the answer.
  read_after: add to a concept that already has a released, described source: answered first, read after.
  read_ahead: this week's and next week's waiting materials the last look found, handed out once.
--attach <folder> attaches every description waiting there (reconcile.py's batch attach) before
matching, in the same call, and reports it under `attached`.

Gotchas:
- A hold never rests on last year. "Dropped this year" and "not released yet" cannot be told apart
  from a student account and read the same: no released material attached. No week, no forecast.
- No listing is a state, not an error: turn "no_picture", no status on any concept, exit 0.
- A row of a kind Canvas would not list for this account (state "unlisted") is never released,
  dated or counted as held: it goes to sources.unlisted, and notes carries UNLISTED_NOTE.
- Every url comes from this year's listing, so last year's addresses never reach a student (G2).
- Locate-only documents (playbook rule 2a: rosters, table, group, room or partner lists) never
  appear in sources.released, taught_by or the reading lists. A released one is in sources.locate_only as
  {key, type, title, url}: pointed to, never read.
- reader_model is the reader tier for a row (answering guide R4): haiku for anything that extracts
  to text, sonnet for an image, null for what no reader opens (an outside link, a video, an audio
  file, an archive).
- described says where a row's concept links come from: "map" (last year's description, kept by
  the ledger's same, renamed or moved), "read" (read here this year), "title" (listed by title and
  session only). thin marks a description not good enough to answer from without reading.
- Lexical matching can miss a paraphrase; the skill runs it again with --session or --concept when
  the concepts plainly miss the message.
- A study request's wrapper ("quiz me on", "flashcards", "week 5"), a named session ("Anatomy 5")
  and material words ("reading", "slides") are never matched as topic words. A named session,
  --session or --week pins the answer to that session's materials.
- graded answers "when is X due": every quiz and assignment on the matched sessions, one row per
  title, with this year's dates, url only when released, closed once lock_at has passed.
- Every *_say and *_local value is already on the student's own clock.
- Maintainer hook: CA_ROOT points this at another copy of the folder (atlas/, state/, notebook/).
"""
import argparse, collections, datetime, hashlib, importlib.util, json, math, os, re, sys

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ROOT = os.path.abspath(os.environ.get("CA_ROOT") or os.path.join(os.path.dirname(__file__), "..", ".."))
NOW = datetime.datetime.now(datetime.timezone.utc)
FLOOR = 0.5               # a match counts when it scores at least this share of the best one
DUE_SOON_DAYS = 14        # G3.6: far enough ahead to be a useful courtesy, near enough to stay short
READ_BUDGET_SECONDS = 60  # the wait the reading tier may add to one answer: the target
READ_CAP_SECONDS = 180    # the hard ceiling: past this, counted from the round's start, nothing unread blocks
READ_PARALLEL = 12        # readers go out together (answering guide R7)
# One reader's time, end to end, until this copy has timed three reads of the kind (reconcile.py
# reads.jsonl). A reader is a subagent, so most of its cost is not the text: it starts with an empty
# context and loads its instructions, then takes several model turns (fetch, perhaps a second range,
# look up concepts, write the description, return), each a full model round trip. The default is set
# from that, on the slow side, so a student is never promised a wait that turns out longer.
READ_START_SECONDS = 30            # dispatch to first fetch: start-up, instructions, the first model turn
READ_WORK_SECONDS = {"page": 60, "text": 60, "image": 75}   # first fetch to result, a small material
READ_SIZE_SECONDS = {"small": 0, "medium": 20, "large": 45}  # more text to read and to describe
PARALLEL_SLOWDOWN = 0.1            # each extra reader in a wave stretches it (shared limits, collecting results)
READ_AFTER_MAX = READ_PARALLEL   # one background wave per message; the rest waits for a later question
SHORTLIST = 10
SEEN_MAX = 5              # concepts the after-reply recorder marks seen for one question
NO_SNAPSHOT_NOTE = "no picture of the course yet: look at Canvas before answering"
HELD_NOTE = "no released material of this year teaches the matched concepts: primer only, and a date only where a concept carries one"
PART_HELD_NOTE = "no released material of this year teaches the concepts marked held"
READ_FIRST_NOTE = ("read_first lists materials that may be the only released source of a matched concept: send all their "
                   "readers in one message, then run the matcher again with --attach; answer once read_first is empty")
READ_AFTER_NOTE = "read_after adds to concepts already answerable: answer first, then send these readers in the background"
DEFERRED_NOTE = ("deferred did not fit the reading time: answer now from what the curriculum map says, name each by title "
                 "and link as newly posted and not read yet, then send its readers and add a short follow-up only if it changes the answer")
READ_AHEAD_NOTE = "read_ahead: newly posted for this week and next; send these readers in the background and never wait for them"
CAPPED_NOTE = "the reading step passed its time limit: what was still unread moved to deferred"
UNLISTED_NOTE = ("some materials on this topic are of a kind Canvas does not list for this account: "
                 "never read, describe, link or date them (G1); say once that they are reached "
                 "through the course's own Modules")
LOCATE_ONLY_NOTE = "locate-only documents matched: point to them by title and link; never read them or say who is listed"

def _sibling(name):
    """A tool beside this file as a module, loaded without writing a __pycache__ folder into the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(f"ca_{name}", os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
keys = _sibling("keys")
reconcile = _sibling("reconcile")

# read_source.py gates its reads with these, so one copy of each rule serves the matcher and the reader
ts, slug, session_tags, is_locate_only = reconcile.ts, keys.slug, keys.session_tags, keys.is_locate_only
_active_atlas = reconcile.active_atlas

def reader_model(row):
    """The reader tier for one listing row (R4): see the module docstring."""
    if row.get("type") == "external_url": return None
    if row.get("type") != "file": return "haiku"
    kind = reconcile.kind_of(row)
    if kind in reconcile.NO_READER_KINDS: return None
    return "sonnet" if kind == "image" else "haiku"

def desc_file(key):
    """The description file a reader writes for this key, inside <scratchpad>/reconcile/: one name per
    material, so a background reader finishing late never overwrites another's."""
    stem = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[:60]
    return f"{stem}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:6]}.json"

def jsonl(path):
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]

def local_text(raw):
    """A timestamp (UTC) as the student's own clock reads it ("Tuesday 20 October, 8:30 am"):
    the matcher runs on the student's machine, so its local time zone is theirs."""
    d = ts(raw)
    if not d: return None
    d = d.astimezone()
    return f"{d:%A} {d.day} {d:%B}, {d.hour % 12 or 12}:{d:%M} {'am' if d.hour < 12 else 'pm'}"

def dump(out):
    """The whole answer as JSON, one row per line: short enough lines for a file reader to show
    every one of them, and nothing a reader could mistake for the end."""
    def line(v): return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    def value(v, pad):
        if isinstance(v, list) and v and all(isinstance(x, (dict, list)) for x in v):
            return "[\n" + ",\n".join(pad + " " + line(x) for x in v) + "\n" + pad + "]"
        if isinstance(v, dict) and any(isinstance(x, list) for x in v.values()):
            return "{\n" + ",\n".join(f"{pad} {line(k)}:{value(x, pad + ' ')}" for k, x in v.items()) + "\n" + pad + "}"
        return line(v)
    return "{\n" + ",\n".join(f"{line(k)}:{value(v, '')}" for k, v in out.items()) + "\n}"

# ---- matching: IDF-weighted overlap over concepts AND week-file entries ----
# Concept records are short; the week entries' key_terms and learning_objectives
# use the course's own vocabulary (the same vocabulary its quizzes use), so both
# are indexed. Rare tokens ("genotyping") outweigh common ones ("cell").
STOP = set("""a an the and or of for to in on at by with from about into as is are be was were do does
did what which who whom whose why how when where can could would should we i me my you your it its this
that these those there here explain describe define clarify compare discuss tell difference different
between versus vs type types kind kinds list name give overview understand understanding help session
canvas page read first before after objectives resource resources student guide
reading readings lecture lectures slide slides notes video videos handout handouts chapter textbook
outline outlines guides file files pdf week weeks exercise exercises""".split())

# A study request's wrapper ("test me on", "practice questions for", "flashcards on") and a named
# session or week ("Anatomy 5", "week 5") say what to build and where, not what it is about. Matched
# as topic words they pull in unrelated concepts ("test" -> diagnostic test performance, "practice"
# -> self-regulated learning, "anatomy" -> every abdominal concept), so they are cut before matching;
# the session or week still scopes the answer through wanted_sessions.
REQUEST_RE = re.compile(r"\b(?:quiz|test|drill)\s+(?:me|us)\b"
                        r"|\bpracti[cs]e\s+(?:questions?|problems?|sets?|exams?|tests?|quiz(?:zes)?)\b"
                        r"|\b(?:questions?|quiz(?:zes)?|flash\s*cards?|cards?)\b"
                        r"|\bstudy\s+(?:plans?|schedules?)\b|\bweeks?\s*\d+\b", re.I)

SESSION_RE, MAX_SESSION_NUMBER = keys.SESSION_RE, keys.MAX_SESSION_NUMBER

def topic_words(question):
    """The question minus its study-request wrapper and the sessions it names ("Anatomy 7", "CBB3"),
    for word matching: a discipline named with a session number points at that session, which
    wanted_sessions already pins, not at every concept with the discipline in its name."""
    def drop(m):
        valid = any(n and int(n) <= MAX_SESSION_NUMBER for n in (m.group(2), m.group(3)))
        return "-" if valid else m.group(0)
    return SESSION_RE.sub(drop, slug(REQUEST_RE.sub(" ", question or "")))

def stem(t):
    for suf, rep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if t.endswith(suf) and len(t) - len(suf) >= 4:
            return t[: -len(suf)] + rep
    return t

def tokens(text):
    # the stop list is checked after stemming too, so "reads" and "sessions" drop with "read" and "session"
    out = []
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if t in STOP or len(t) <= 2: continue
        t = stem(t)
        if t not in STOP: out.append(t)
    return out

def _keylist(v):
    return [t.strip() for t in v.strip("[]").split(",") if t.strip()]

def week_entries(atlas):
    """Parse weeks/NN.md into {resource key: {title, role, bloom, track, key_terms, objectives,
    teaches_text, teaches, assumes}}. teaches/assumes are the entry's own concept lists; assumes
    is what the prerequisite offer walks."""
    out, cur = {}, None
    for path in sorted(os.listdir(f"{atlas}/weeks")):
        if not path.endswith(".md"): continue
        field = None
        for raw in open(f"{atlas}/weeks/{path}", encoding="utf-8"):
            line = raw.rstrip("\n")
            if line.startswith("### "):
                cur = {"title": line[4:].strip(), "key": None, "role": None, "bloom": None, "track": None,
                       "key_terms": "", "objectives": "", "teaches_text": "", "teaches": [], "assumes": [],
                       "confidence": None, "needs_review": None}
                field = None; continue
            if cur is None: continue
            m = re.match(r"^\s*- (\w+):\s*(.*)$", line)
            if m and not line.startswith(("    -", "  - ")):
                k, v = m.group(1), m.group(2).strip()
                field = None
                if k == "key": cur["key"] = v; out[v] = cur
                elif k == "role": cur["role"] = v
                elif k == "bloom": cur["bloom"] = v
                elif k == "track": cur["track"] = None if v in ("", "null", "~") else v
                elif k == "confidence":
                    try: cur["confidence"] = float(v.split("#")[0])
                    except ValueError: pass
                elif k == "needs_review": cur["needs_review"] = v.split("#")[0].strip().lower() == "true"
                elif k in ("teaches", "assumes"): cur[k] = _keylist(v)
                elif k == "key_terms": cur["key_terms"] = v.strip("[]")
                elif k in ("what_it_teaches", "what_it_is"): field = "teaches_text"; cur["teaches_text"] += " " + v.lstrip(">")
                elif k == "learning_objectives": field = "objectives"
                continue
            if field and line.strip():
                cur[field] += " " + line.strip().lstrip("- ")
    return out

class Index:
    def __init__(self, docs):
        """docs: list of (id, {field: text}). Field weights favour names/terms over prose."""
        self.docs, self.df = docs, collections.Counter()
        self.bags = []
        for _, fields in docs:
            bag = {f: set(tokens(t)) for f, t in fields.items()}
            self.bags.append(bag)
            for t in set().union(*bag.values()): self.df[t] += 1
        self.n = len(docs)

    def idf(self, t):
        return math.log((self.n + 1) / (self.df.get(t, 0) + 1)) + 0.2

    def score(self, query, weights):
        q = tokens(query)
        if not q: return []
        res = []
        for (did, _), bag in zip(self.docs, self.bags):
            s, hit, strong = 0.0, set(), False
            for t in q:
                w_t = self.idf(t)
                for f, ws in weights.items():
                    toks = bag.get(f, ())
                    if t in toks: s += ws * w_t; hit.add(t); strong |= ws >= 2.0
                    elif len(t) >= 5 and any(b.startswith(t) or t.startswith(b) for b in toks if len(b) >= 5):
                        s += ws * w_t / 2; hit.add(t)
            # one word grazing a definition is noise ("open" -> ion channels); a name hit or two words is signal
            if s and (strong or len(hit) >= 2): res.append((s, did))
        res.sort(key=lambda x: -x[0])
        return res

def above_floor(scored, floor_ratio=FLOOR):
    """The relevance floor: everything within reach of the best match, however many that is."""
    if not scored: return []
    top = scored[0][0]
    return [(s, d) for s, d in scored if s >= floor_ratio * top]

# ---- per-person state: the notebook ----
def notebook_statuses():
    """concept key -> seen|shaky|solid, from the student's notebook; empty before it exists.
    Read directly rather than through notebook.py so one matcher call stays one process."""
    out = {}
    try:
        lines = open(f"{ROOT}/notebook/understanding.jsonl", encoding="utf-8", errors="replace").readlines()
    except FileNotFoundError:
        return out
    for l in lines:
        try:
            r = json.loads(l) if l.strip() else None
        except json.JSONDecodeError:
            continue   # one unreadable line costs that line, never the answer
        if isinstance(r, dict) and isinstance(r.get("concept"), str) and r.get("status") in ("seen", "shaky", "solid"):
            out[r["concept"]] = r["status"]
    return out

# ---- the reconciled map: the posted map, this year's listing, the ledger, this copy's descriptions ----
class Course:
    """Everything one answer reads, joined once. A resource here is always an item of THIS year's
    listing, under this year's key; what it teaches comes from last year's description when the
    ledger says it is the same material (same, renamed, moved), from this copy's own description when
    it was read here (changed, new), and from nowhere when it is listed by title alone."""

    def __init__(self):
        self.slug = _active_atlas()
        atlas = f"{ROOT}/atlas/{self.slug}"
        if not os.path.exists(f"{atlas}/graph/structure.jsonl"):
            sys.exit(f"{atlas} has no graph/structure.jsonl: fix the '- atlas folder:' line in state/status.md or re-run /course-init")
        self.teaching_note = os.path.exists(f"{atlas}/TEACHING.md")
        self.map_items = reconcile.map_items(self.slug)
        self.map_entries = week_entries(atlas)
        self.links = jsonl(f"{atlas}/graph/links.jsonl")
        self.meta, snap = reconcile.load_snapshot(self.slug)
        self.present = snap is not None
        self.snap = snap or {}
        ledger = {r["id"]: r for r in reconcile.reconciled(self.slug, snap, self.map_items)}
        described = {e["id"]: e for e in reconcile.read_jsonl(reconcile.STATE / "entries.jsonl")}
        added = reconcile.read_jsonl(reconcile.STATE / "concepts.jsonl")
        self.concepts = jsonl(f"{atlas}/graph/concepts.jsonl") + added
        self.by_key = {c["key"]: c for c in self.concepts}
        self.notebook = notebook_statuses()

        # what last year's description of a map item teaches, by the map's key
        self.map_teachers = collections.defaultdict(dict)   # concept -> {map key: weight}
        for l in self.links:
            if l.get("rel") == "teaches":
                w = l.get("weight", 0.5) * l.get("confidence", 0.5)
                self.map_teachers[l["dst"]][l["src"]] = max(w, self.map_teachers[l["dst"]].get(l["src"], 0))
        for k, e in self.map_entries.items():
            for c in e["teaches"]: self.map_teachers[c].setdefault(k, 0.25)
        map_teaches = collections.defaultdict(dict)          # map key -> {concept: weight}
        for c, ks in self.map_teachers.items():
            for k, w in ks.items(): map_teaches[k][c] = w
        # concept-to-concept ordering, the posted links and what this copy's concepts build on
        self.prereq_links = [(l.get("src"), l.get("rel"), l.get("dst")) for l in self.links if l.get("rel") != "teaches"]
        self.prereq_links += [(c["key"], "builds_on", t) for c in added for t in c.get("builds_on") or []]

        self.res, self.pending, self.unlisted = {}, {}, {}
        self.teachers = collections.defaultdict(dict)        # concept -> {this year's key: weight}
        self.unlisted_teaches = collections.defaultdict(set)
        self.pending_for = collections.defaultdict(set)      # concept -> keys of unread materials that may teach it
        for key, row in self.snap.items():
            typ = row.get("type")
            if typ in (None, "calendar_event"): continue
            if row.get("state") == "unlisted":               # a map item, under the map's key: unknown, never absent
                self.unlisted[key] = row
                for c in map_teaches.get(key, {}): self.unlisted_teaches[c].add(key)
                continue
            led = ledger.get(reconcile.item_id(row)) or {}
            mk, m = led.get("map_key"), self.map_items.get(led.get("map_key")) or {}
            base = {"key": key, "type": typ, "title": row.get("title"), "url": row.get("url"),
                    "sessions": sorted(reconcile.sessions_of(row)), "track": row.get("track") or m.get("track"),
                    "released": reconcile.released(row), "unlock_at": row.get("unlock_at"),
                    "locate_only": is_locate_only(typ, row.get("title"), m.get("title"), struct_row=m),
                    "reader_model": reader_model(row), "role": None, "bloom": None, "assumes": [], "text": {},
                    "read_kind": reconcile.read_kind(row), "band": reconcile.size_band(row)}
            if led.get("verdict") == "undecided":
                e = self.map_entries.get(mk) or {}
                base.update(why=led.get("why"), map_key=mk,
                            text={"title": row.get("title") or "", "key_terms": e.get("key_terms", ""),
                                  "teaches_text": e.get("teaches_text", "")})
                self.pending[key] = base
                if base["released"]:
                    for c in map_teaches.get(mk, {}): self.pending_for[c].add(key)
                continue
            e = described.get(led.get("id")) if led.get("by") == "reader" else None
            if e:                                            # read here this year
                weight = 0.8 * (e.get("confidence") or 0.5)
                base.update(described="read", role=e.get("role"), bloom=e.get("bloom"), assumes=e.get("assumes") or [],
                            thin=bool(e.get("needs_review")) or (e.get("confidence") or 0) < 0.5,
                            teaches={c: weight for c in e.get("teaches") or []},
                            text={"title": row.get("title") or "", "key_terms": " ".join(e.get("key_terms") or []),
                                  "objectives": " ".join(e.get("learning_objectives") or []),
                                  "teaches_text": f"{e.get('what_it_is', '')} {e.get('what_it_teaches', '')}"})
            elif led.get("verdict") in reconcile.KEEPS_LINKS:   # the same material as last year's
                e = self.map_entries.get(mk)
                base.update(described="map" if e else "title", teaches=dict(map_teaches.get(mk, {})),
                            thin=not e or bool(e.get("needs_review")) or (e.get("confidence") is not None and e["confidence"] < 0.5))
                if e:
                    base.update(role=e.get("role"), bloom=e.get("bloom"), assumes=e.get("assumes") or [],
                                track=base["track"] or e.get("track"),
                                text={"title": f"{row.get('title') or ''} {e['title']}", "key_terms": e["key_terms"],
                                      "objectives": e["objectives"], "teaches_text": e["teaches_text"]})
                else:
                    base["text"] = {"title": row.get("title") or ""}
            else:                                            # listed by title and session only
                base.update(described="title", teaches={}, thin=True, text={"title": row.get("title") or ""})
            self.res[key] = base
            for c, w in base["teaches"].items(): self.teachers[c][key] = w

        # this year's session dates: this year's calendar events (sync.py stores an event's start in released_at)
        self.events = []
        for r in self.snap.values():
            if r.get("type") != "calendar_event": continue
            raw = r.get("start_at") or r.get("released_at")
            tags = session_tags(r["key"].split(":", 1)[-1]) | session_tags(r.get("title") or "")
            if ts(raw) and tags: self.events.append((ts(raw), raw, tags, r.get("title")))

    def look(self):
        checked, start = ts(self.meta.get("checked_at")), ts(self.meta.get("course_start"))
        week = ((NOW - start).days // 7 + 1 if NOW >= start else 0) if start else self.meta.get("current_week")
        return {"at": self.meta.get("checked_at") if self.present else None,
                "age_hours": round((NOW - checked).total_seconds() / 3600, 1) if self.present and checked else None,
                "this_week": week if self.present else None}

    def pick_event(self, tags):
        """This year's calendar event for these session tags: the next one not yet started, else the
        most recent. (event or None, passed), passed meaning every such event has started."""
        evs = sorted((e for e in self.events if e[2] & set(tags)), key=lambda e: (e[0], e[1]))
        upcoming = [e for e in evs if e[0] >= NOW]
        if upcoming: return upcoming[0], False
        return (evs[-1], True) if evs else (None, False)

    def session_rows(self, tags):
        out = []
        for tag in sorted(tags):
            ev, passed = self.pick_event({tag})
            out.append({"tag": tag, "title": ev[3] if ev else None, "when": local_text(ev[1]) if ev else None,
                        "passed": passed if ev else None})
        return out

    def taught(self, ck):
        """A released material of this year, one a student may open, is attached to the concept."""
        return any(self.res[k]["released"] and not self.res[k]["locate_only"] for k in self.teachers.get(ck, ()))

    def status(self, ck, unread=None):
        """Is a released material of this year attached? See the module docstring. unread: the concepts
        this message's waiting materials may teach (reading()); None means any waiting counterpart."""
        if not self.present: return None
        if self.taught(ck): return "released"
        if (ck in unread) if unread is not None else self.pending_for.get(ck): return "unread"
        if self.unlisted_teaches.get(ck): return "unlisted"
        return "held"

    def date(self, ck):
        """This year's date for a held concept, or None: the opening time of a listed material that
        teaches it, else this year's calendar event, still ahead, for the session such a material sits on."""
        closed = [self.res[k] for k in self.teachers.get(ck, ()) if not self.res[k]["released"]]
        opens = sorted((r["unlock_at"] for r in closed if ts(r["unlock_at"])), key=ts)
        if opens: return {"kind": "opens", "say": local_text(opens[0])}
        ev, passed = self.pick_event({t for r in closed for t in r["sessions"]})
        if ev and not passed: return {"kind": "session", "say": local_text(ev[1]), "session": ev[3]}
        return None

    def concept(self, ck, score=None, unread=None):
        c = self.by_key[ck]
        out = {"key": ck, "name": c.get("name"), "status": self.status(ck, unread), "notebook": self.notebook.get(ck)}
        if score is not None: out["score"] = round(score, 1)
        if out["status"] == "held":
            out["primer"] = c.get("definition")
            when = self.date(ck)
            if when: out["date"] = when
        return out

    def row(self, r, score, teaches):
        return {"key": r["key"], "type": r["type"], "title": r["title"], "url": r["url"], "sessions": r["sessions"],
                "teaches": sorted(teaches), "role": r["role"], "track": r["track"], "bloom": r["bloom"],
                "reader_model": r["reader_model"], "described": r["described"], "thin": r["thin"],
                "score": round(score + (0.5 if r["type"] == "page" else 0) + (0.3 if r["role"] == "primary" else 0), 2)}

    def sources(self, score, teaches):
        """The rows for these scored resource keys, split by what a student may do with each."""
        rows = sorted((self.row(self.res[k], score[k], teaches.get(k, ())) for k in score if k in self.res),
                      key=lambda r: -r["score"])
        released = [r for r in rows if self.res[r["key"]]["released"] and not self.res[r["key"]]["locate_only"]]
        locate = [{f: r[f] for f in ("key", "type", "title", "url")}
                  for r in rows if self.res[r["key"]]["released"] and self.res[r["key"]]["locate_only"]]
        # a quiz or assignment still closed is a graded row's business, with its own dates
        closed = [{"key": r["key"], "type": r["type"], "title": r["title"], "sessions": r["sessions"],
                   "teaches": r["teaches"], "opens_say": local_text(self.res[r["key"]]["unlock_at"])}
                  for r in rows if not self.res[r["key"]]["released"] and r["type"] not in ("quiz", "assignment")]
        return released, locate, closed

    def taught_by(self, ck):
        ks = [k for k in self.teachers.get(ck, {}) if self.res[k]["released"] and not self.res[k]["locate_only"]]
        ks.sort(key=lambda k: (self.res[k]["role"] != "primary", -self.teachers[ck][k]))
        return [{f: self.res[k][f] for f in ("key", "title", "url", "type", "reader_model")} for k in ks]

    def map_assumes(self, ck):
        """What the materials teaching a concept take for granted: last year's descriptions and this copy's."""
        out = [x for mk in self.map_teachers.get(ck, {}) for x in (self.map_entries.get(mk) or {}).get("assumes", [])]
        return out + [x for k in self.teachers.get(ck, {}) for x in self.res[k]["assumes"]]

def turn_of(c, statuses, read_first):
    if not c.present: return "no_picture"
    if read_first: return "read_first"
    if statuses and all(s == "held" for s in statuses): return "held"
    return "part_held" if "held" in statuses else "released"

def neighborhood(c, wanted, notes):
    hood = []
    for key in wanted:
        if key not in c.by_key:
            notes.append(f"{key} is not a concept in the curriculum map"); continue
        nbrs, seen = [], set()
        def add(other, rel, direction):
            if other != key and other in c.by_key and (other, rel, direction) not in seen:
                seen.add((other, rel, direction))
                nbrs.append({"key": other, "name": c.by_key[other].get("name"), "rel": rel, "direction": direction})
        for src, rel, dst in c.prereq_links:
            if src == key: add(dst, rel, "out")
            elif dst == key: add(src, rel, "in")
        # assumes: out = what this concept's materials take for granted, in = concepts whose materials assume this one
        for x in c.map_assumes(key): add(x, "assumes", "out")
        for other in c.by_key:
            if other != key and key in c.map_assumes(other): add(other, "assumes", "in")
        score, teaches = collections.defaultdict(float), collections.defaultdict(set)
        for ck in [key] + [n["key"] for n in nbrs]:
            for rk, w in c.teachers.get(ck, {}).items():
                score[rk] += w * (1.0 if ck == key else 0.5); teaches[rk].add(ck)
        released, _, closed = c.sources(score, teaches)
        seed = c.concept(key)
        seed["definition"] = c.by_key[key].get("definition")
        hood.append({"concept": seed, "neighbors": nbrs, "sources": {"released": released, "unreleased": closed}})
    statuses = [h["concept"]["status"] for h in hood]
    if c.present and statuses and all(s == "held" for s in statuses): notes.append(HELD_NOTE)
    if any(s == "unlisted" for s in statuses): notes.append(UNLISTED_NOTE)
    return {"turn": turn_of(c, statuses, []), "look": c.look(), "neighborhood": hood,
            "teaching_note": c.teaching_note, "notes": notes}

def read_seconds(r, measured):
    """One reader's expected time, dispatch to result, for a waiting material. This copy's own median
    timed from dispatch for its kind and size band, else for its kind; else its median timed from the
    first fetch plus READ_START_SECONDS; else the default: start-up, work and a part for its size."""
    kind, band = r["read_kind"], r["band"]
    d, f = measured.get("dispatch") or {}, measured.get("fetch") or {}
    whole = d.get((kind, band)) or d.get((kind, None))
    if whole: return whole
    after = f.get((kind, band)) or f.get((kind, None))
    if after: return READ_START_SECONDS + after
    return READ_START_SECONDS + READ_WORK_SECONDS.get(kind, READ_WORK_SECONDS["text"]) + READ_SIZE_SECONDS.get(band, 0)

def wave_seconds(slots, n):
    """The wait for n readers packed onto slots: the slowest reader, stretched by the others in its wave."""
    busy = max(slots, default=0.0)
    return busy * (1 + PARALLEL_SLOWDOWN * (min(n, READ_PARALLEL) - 1)) if n else 0.0

def reading(c, question, chosen, sessions):
    """The reading tier's work for this message. A released page or file still waiting for a reader is
    touched when last year's counterpart teaches a matched concept, when its title (or that
    counterpart's description) matches the message, or when it sits on a matched session; ranked in
    that order. It is a must-read when it may be the only released source of a matched concept that
    has none: its counterpart taught that concept, or, for a concept nothing waiting was linked to, it
    was touched by the message's words or session. The rest only add to what is already answerable.
    Must-reads are packed onto READ_PARALLEL readers in rank order; one that would make the wait
    (wave_seconds) pass READ_BUDGET_SECONDS is deferred: answered now from the map, read after."""
    out = {"first": [], "after": [], "deferred": [], "unread": set(), "estimate": 0.0}
    cand = {k: r for k, r in c.pending.items() if r["released"]}
    if not cand: return out
    bare = {ck for ck in chosen if not c.taught(ck)}
    rank, lifts = collections.defaultdict(float), collections.defaultdict(set)
    for ck in chosen:
        for k in c.pending_for.get(ck, ()):
            rank[k] += 3.0
            if ck in bare: lifts[k].add(ck)
    worded = set()
    hits = above_floor(Index([(k, r["text"]) for k, r in cand.items()]).score(
        question, {"title": 2.0, "key_terms": 2.0, "teaches_text": 1.0}))
    for s, k in hits: rank[k] += 1.0 + s / hits[0][0]; worded.add(k)
    for k, r in cand.items():
        if set(r["sessions"]) & sessions: rank[k] += 1.0; worded.add(k)
    unlinked = {ck for ck in bare if not any(k in cand for k in c.pending_for.get(ck, ()))}
    for k in worded: lifts[k] |= unlinked
    measured = reconcile.measured_seconds()
    slots, every, n_every = [0.0] * READ_PARALLEL, [0.0] * READ_PARALLEL, 0
    for k in sorted(rank, key=lambda k: (-rank[k], k)):
        if not lifts[k]:
            out["after"].append(k); continue
        out["unread"] |= lifts[k]
        t = read_seconds(cand[k], measured)
        j = min(range(READ_PARALLEL), key=lambda x: every[x]); every[j] += t; n_every += 1
        i = min(range(READ_PARALLEL), key=lambda x: slots[x])
        trial = slots[:i] + [slots[i] + t] + slots[i + 1:]
        if wave_seconds(trial, len(out["first"]) + 1) <= READ_BUDGET_SECONDS:
            slots = trial; out["first"].append(k)
        else:
            out["deferred"].append(k)
    out["after"] = out["after"][:READ_AFTER_MAX]
    out["estimate"] = wave_seconds(slots, len(out["first"]))
    out["estimate_all"] = wave_seconds(every, n_every)
    out["measured"] = measured.get("count", 0)
    return out

def dispatch_row(c, k, cidx, url=False):
    """What one item-describer is sent: the row, the file to write and the concepts that may fit it
    (what last year's counterpart taught, what the title names, what its session's materials teach)."""
    r = c.pending[k]
    short = collections.Counter({ck: 5.0 for ck, ks in c.map_teachers.items() if r["map_key"] in ks})
    for s, ck in cidx.score(topic_words(r["title"] or ""), {"name": 2.0, "aliases": 2.0}): short[ck] += s
    for ck, ks in c.teachers.items():
        if any(set(c.res[x]["sessions"]) & set(r["sessions"]) for x in ks): short[ck] += 1.0
    row = {"key": k, "type": r["type"], "title": r["title"], "reader_model": r["reader_model"], "why": r["why"],
           "file": desc_file(k)}
    if url: row["url"] = r["url"]
    row["shortlist"] = [{"key": ck, "name": c.by_key[ck].get("name"),
                         "definition": " ".join(str(c.by_key[ck].get("definition") or "").split())[:200]}
                        for ck, _ in short.most_common(SHORTLIST) if ck in c.by_key]
    return row

def no_added_holds(concepts, released):
    """The hold rule, checked on every answer: a concept with a released source of this year is never
    held. A released row teaching a concept marked held turns that concept released."""
    taught = {ck for r in released for ck in r["teaches"]}
    for x in concepts:
        if x["status"] == "held" and x["key"] in taught:
            x["status"] = "released"; x.pop("primer", None); x.pop("date", None)
    return concepts

def reading_round(question, first, deferred):
    """The wall-clock cap. A round starts with the first matcher run of a message that has read_first
    (the hook stamps each message's start as turn_at); a later run in the same message more than
    READ_CAP_SECONDS after that start moves what is still unread to deferred. (first, deferred, capped)"""
    state = reconcile.reading_state()
    rnd, turn_at = state.get("round") or {}, ts(state.get("turn_at"))
    started = ts(rnd.get("started_at"))
    same = started is not None and (started >= turn_at if turn_at else rnd.get("question") == question)
    if not first:
        return first, deferred, False
    if same and (NOW - started).total_seconds() > READ_CAP_SECONDS:
        return [], first + deferred, True
    if not same:
        reconcile.save_reading(round={"started_at": NOW.isoformat(), "question": question, "keys": first})
    return first, deferred, False

def record_turn(question, concepts, turn, course, first=(), later=()):
    """What the after-reply recorder writes to the notebook for this question (journal and seen),
    and which waiting materials may be read before the answer (`read_first`) and which only after it
    (`later`), for the before-reader hook. The latest matcher run of a message wins, so a re-aimed or
    attached run's lists are the ones kept."""
    keys = [x["key"] for x in sorted(concepts, key=lambda x: -(x.get("score") or 0))][:SEEN_MAX]
    reconcile.write_atomic(reconcile.STATE / "turn.json", json.dumps(
        {"question": " ".join(question.split())[:300], "seen": keys, "course": course, "turn": turn,
         "read_first": list(first), "later": list(later), "at": NOW.isoformat(), "recorded": False},
        ensure_ascii=False))

def answer(args):
    attached = reconcile.attach_dir(args.attach) if args.attach else None
    c = Course()
    notes = [] if c.present else [NO_SNAPSHOT_NOTE]
    if args.neighborhood:
        return neighborhood(c, args.neighborhood, notes)

    # a session named in the message ("CBB 3", "genetics 4") or given outright: all its teaching resources
    wanted_sessions = set(session_tags(args.question))
    for given in args.session:
        # "histo-2" and "fa-6" are what the course calls them; resources are tagged with the canonical discipline
        canonical = session_tags(given)
        if canonical: wanted_sessions |= canonical
        else: wanted_sessions.add(given); notes.append(f"--session {given!r} isn't a session tag the course uses")
    # --week N: the sessions dated in this year's week N, from this year's calendar events
    for w in args.week:
        tags = set()
        for r in c.snap.values():
            if r.get("type") == "calendar_event" and r.get("week_current") == w:
                tags |= session_tags(r["key"].split(":", 1)[-1]) | session_tags(r.get("title") or "")
        if tags: wanted_sessions |= tags
        else: notes.append(f"no session is dated in week {w} this year")
    session_rows = [k for k, r in c.res.items() if r["type"] in ("page", "file", "external_url")
                    and r["role"] not in ("assessment", "administrative") and set(r["sessions"]) & wanted_sessions]

    # match the message: concepts (map vocabulary) and this year's described materials (course vocabulary)
    chosen = [(10.0, k) for k in args.concept if k in c.by_key]
    entry_hits = []
    topic = topic_words(args.question)
    if not chosen and topic:
        cidx = Index([(x["key"], {"name": x.get("name", ""), "aliases": " ".join(x.get("aliases", [])),
                                  "definition": x.get("definition", "")}) for x in c.concepts])
        chosen = above_floor(cidx.score(topic, {"name": 2.0, "aliases": 2.0, "definition": 1.0}))
        entry_hits = above_floor(Index([(k, r["text"]) for k, r in c.res.items()]).score(
            topic, {"title": 2.0, "key_terms": 2.0, "objectives": 1.5, "teaches_text": 1.0}))
    if session_rows and not args.concept:
        # a named session or week pins the answer to its own materials: the matched concepts those
        # materials teach, else ("quiz me on CBB 6") everything they teach, strongest first
        taught = collections.Counter()
        for rk in session_rows:
            for ck, w in c.res[rk]["teaches"].items():
                if ck in c.by_key: taught[ck] += w
        chosen = [(s, k) for s, k in chosen if k in taught] or [(w, ck) for ck, w in taught.most_common()]
    concept_score = {k: s for s, k in chosen}

    # resources: direct hits, everything that teaches a matched concept, the named sessions' own
    res_score, res_teaches = collections.defaultdict(float), collections.defaultdict(set)
    for s, k in entry_hits: res_score[k] += s
    for ck, s in concept_score.items():
        for rk, w in c.teachers.get(ck, {}).items():
            res_score[rk] += w * s; res_teaches[rk].add(ck)
    for k in session_rows: res_score[k] += 1.0
    if wanted_sessions:   # a session named outright pins the answer to that session alone
        res_score = {k: s for k, s in res_score.items() if set(c.res[k]["sessions"]) & wanted_sessions}
        sessions = set(wanted_sessions)
    else:                 # the sessions the best-matching materials sit on, not those of every distant match
        top = max(res_score.values(), default=0)
        sessions = {t for k, s in res_score.items() if s >= FLOOR * top for t in c.res[k]["sessions"]}
    released, locate_only, closed = c.sources(res_score, res_teaches)
    unlisted = [{"key": k, "type": c.unlisted[k].get("type"), "teaches": sorted(ck for ck in concept_score if k in c.unlisted_teaches.get(ck, ()))}
                for k in sorted({k for ck in concept_score for k in c.unlisted_teaches.get(ck, ())})]

    work = reading(c, topic, list(concept_score), sessions) if c.present else reading(c, "", [], set())
    first, deferred, capped = reading_round(args.question, work["first"], work["deferred"])
    concepts = [c.concept(k, s, unread=work["unread"]) for s, k in chosen]
    concepts = no_added_holds(concepts, released)
    held = [x["key"] for x in concepts if x["status"] == "held"]
    # read-ahead: handed out once, by the first matcher run after the look that found it
    listed = set(first) | set(deferred) | set(work["after"])
    ahead = []
    if c.present and reconcile.reading_state().get("ahead"):
        ahead = reconcile.reading_state()["ahead"].get("keys") or []
        ahead = [k for k in ahead if k in c.pending and c.pending[k]["released"] and k not in listed][:READ_PARALLEL]
        reconcile.save_reading(ahead=None)
    cidx = Index([(x["key"], {"name": x.get("name", ""), "aliases": " ".join(x.get("aliases", []))}) for x in c.concepts])

    # graded items on these sessions. due_soon is the G3.6 courtesy: released, due within the horizon.
    # graded answers a due-date question: every quiz and assignment, whatever its state or date; a
    # classic quiz and its gradebook twin share a title and are one item to the student.
    horizon, due, graded = NOW + datetime.timedelta(days=DUE_SOON_DAYS), {}, {}
    on_sessions = [r for r in c.snap.values() if r.get("type") in ("quiz", "assignment")
                   and (session_tags(r["key"]) | session_tags(r.get("title") or "")) & sessions]
    for r in sorted(on_sessions, key=lambda r: (ts(r.get("due_at")) or horizon, r.get("type") != "quiz")):
        d, t = ts(r.get("due_at")), (r.get("title") or "").strip().lower()
        if reconcile.released(r) and d and NOW < d <= horizon and t not in due:
            due[t] = {"key": r["key"], "type": r["type"], "title": r.get("title"), "url": r.get("url"),
                      "due_local": local_text(r.get("due_at")), "days_left": round((d - NOW).total_seconds() / 86400, 1)}
    order = {"released": 0, "unreleased": 1, "unlisted": 2}
    for r in sorted(on_sessions, key=lambda r: (order.get(r.get("state"), 3), r.get("type") != "assignment")):
        state = "released" if reconcile.released(r) else r.get("state")
        g = graded.setdefault((r.get("title") or "").strip().lower(),
                              {"key": r["key"], "type": r["type"], "title": r.get("title"), "state": state,
                               "url": r.get("url") if state == "released" else None,
                               "due_at": None, "unlock_at": None, "lock_at": None, "unlisted": state == "unlisted"})
        for f in ("due_at", "unlock_at", "lock_at"): g[f] = g[f] or r.get(f)
    graded_rows = []
    for g in sorted(graded.values(), key=lambda g: g["due_at"] or "~"):
        d, lk = ts(g["due_at"]), ts(g["lock_at"])
        graded_rows.append({"key": g["key"], "type": g["type"], "title": g["title"], "state": g["state"], "url": g["url"],
                            "due_local": local_text(g["due_at"]),
                            "days_left": round((d - NOW).total_seconds() / 86400, 1) if d else None,
                            "closed": bool(lk and lk <= NOW),
                            "opens_say": local_text(g["unlock_at"]) if g["state"] == "unreleased" else None,
                            "unlisted": g["unlisted"]})

    # G4.3: what a held concept builds on, one hop, and only what the student can already open
    prereqs, offered = [], set()
    for ck in held:
        cands = [(src, "prerequisite_of") for src, rel, dst in c.prereq_links if rel == "prerequisite_of" and dst == ck]
        cands += [(dst, "builds_on") for src, rel, dst in c.prereq_links if rel == "builds_on" and src == ck]
        cands += [(x, "assumes") for x in c.map_assumes(ck)]
        for x, via in cands:
            if x == ck or x in offered or x not in c.by_key: continue
            tb = c.taught_by(x)
            if not tb: continue
            offered.add(x)
            prereqs.append({"concept": x, "name": c.by_key[x].get("name"), "for": ck, "via": via,
                            "notebook": c.notebook.get(x), "taught_by": tb})
    prereqs.sort(key=lambda p: (p["notebook"] != "shaky", -(c.by_key[p["concept"]].get("importance") or 0)))

    if not chosen and not entry_hits and not wanted_sessions:
        notes.append("no concept matched the message: try --session or --concept, or answer as lookup")
    turn = turn_of(c, [x["status"] for x in concepts], first)
    if turn == "read_first": notes.append(READ_FIRST_NOTE)
    elif turn == "held": notes.append(HELD_NOTE)
    elif turn == "part_held": notes.append(PART_HELD_NOTE)
    if capped: notes.append(CAPPED_NOTE)
    if deferred: notes.append(DEFERRED_NOTE)
    if work["after"]: notes.append(READ_AFTER_NOTE)
    if ahead: notes.append(READ_AHEAD_NOTE)
    if unlisted or any(g["unlisted"] for g in graded_rows): notes.append(UNLISTED_NOTE)
    if locate_only: notes.append(LOCATE_ONLY_NOTE)
    if prereqs: notes.append("prerequisites available")
    if args.question and c.present:
        record_turn(args.question, concepts, turn,
                    bool(concepts or released or locate_only or closed or graded_rows or wanted_sessions),
                    first, list(deferred) + list(work["after"]) + list(ahead))
    out = {"turn": turn}
    if attached is not None: out["attached"] = attached
    out.update({"look": c.look(), "concepts": concepts, "sessions": c.session_rows(sessions),
                "sources": {"released": released, "locate_only": locate_only, "unreleased": closed, "unlisted": unlisted},
                "read_first": [dispatch_row(c, k, cidx) for k in first],
                "deferred": [dispatch_row(c, k, cidx, url=True) for k in deferred],
                "read_after": [dispatch_row(c, k, cidx) for k in work["after"]],
                "read_ahead": [dispatch_row(c, k, cidx) for k in ahead],
                "reading": {"budget_seconds": READ_BUDGET_SECONDS, "cap_seconds": READ_CAP_SECONDS,
                            "estimate_seconds": round(work["estimate"], 1),
                            "estimate_all_seconds": round(work.get("estimate_all", 0.0), 1),
                            "measured_reads": work.get("measured", 0),
                            "capped": capped},
                "prerequisites": prereqs, "due_soon": list(due.values()), "graded": graded_rows,
                "teaching_note": c.teaching_note, "notes": notes})
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="?", default="")
    ap.add_argument("--concept", action="append", default=[], help="concept key to use directly")
    ap.add_argument("--session", action="append", default=[], help="session tag, e.g. <track>-4")
    ap.add_argument("--attach", metavar="FOLDER", help="attach every description waiting in FOLDER first (the readers' <scratchpad>/reconcile)")
    ap.add_argument("--week", action="append", type=int, default=[], help="week of this year's course: every session dated in it")
    ap.add_argument("--neighborhood", action="append", default=[], help="concept key: its one-hop neighbourhood and teaching resources")
    print(dump(answer(ap.parse_args())))

if __name__ == "__main__":
    main()
