"""EduARD sync tool: the look at Canvas, run by reconcile.py `look`, never by users.

Metadata-only listing of the current Canvas offering as this account sees it (GET-only,
docs/canvas-playbook.md): every item under this year's own key (docs/atlas-spec.md "Stable keys", with
-2 collision suffixes), released or unreleased, with this year's dates, a file's size, modified time
and folder, and an optional discipline `track`. It notices a newer posted atlas zip and writes
state/snapshot/ and state/status.md. It matches nothing to the curriculum map: reconcile.py does that,
once, and keeps the result (docs/architecture.md).

    python3 .eduard/tools/sync.py

The Canvas address and course come from state/auth.json, written by /course-init; CANVAS_BASE_URL and
CANVAS_COURSE_ID in the environment override it (a maintainer's testing hook, never a user-facing step).
stdout: the meta.json object on one line. stderr: self-test, progress, breakdown.
Gotchas: the key-scheme self-test runs before any network call and refuses to sync on drift. A
refused access key, a refused course or an outage exits non-zero before anything is written, so the
previous snapshot stands. One listing Canvas refuses (a course can hide its Pages or Files from
students) is skipped instead and every map item of that kind is checked one by one (a page by its
url, a file by the id a readable page or module links): Canvas answers those with the student's own
verdict whatever navigation the course hides. Only what no page or module links stays unknown: its
kind goes into meta.json `unlisted`, and those map items are written as state `unlisted` (flagged
`unlisted: true`, under the map's key), because they are unknown, not absent.
Stdlib only. Every request goes through .eduard/tools/canvas_http.py (GET only), which reads as the
person: through the sign-in window, or with an access key that it finds itself, sends only to the course's
Canvas address and never prints. A next link to any other host, or a listing past 50 pages, stops the
sync (playbook gotcha 4, pagination). The key scheme and the track rule come from
.eduard/tools/keys.py, the one copy crawl.py writes the map with.
"""
import json, re, os, sys, urllib.error, urllib.parse, collections, datetime
import concurrent.futures, importlib.util

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

def _load(name):
    """A sibling tool as a module, loaded by path without leaving a __pycache__
    folder inside the repo."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        f"ca_{name}", os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

canvas_http = _load("canvas_http")
keys = _load("keys")
connection = canvas_http.connection

BASE, CID = connection()
TOK = canvas_http.credential()
if not (BASE and CID):
    print("no Canvas course is connected on this copy (state/auth.json has no Canvas address or course): "
          "run /course-init", file=sys.stderr)
    sys.exit(2)
if not TOK:
    print("this copy is not connected to Canvas yet: run /course-init", file=sys.stderr)
    sys.exit(2)
def _active_atlas():
    try:
        for line in open(f"{ROOT}/state/status.md", encoding="utf-8", errors="replace"):
            m = re.match(r"- atlas folder: (\S+)", line.strip())
            if m: return m.group(1)
    except FileNotFoundError:
        pass
    try:
        cands = [d for d in sorted(os.listdir(f"{ROOT}/atlas"))
                 if os.path.exists(f"{ROOT}/atlas/{d}/graph/structure.jsonl")]
    except FileNotFoundError:
        cands = []
    if len(cands) == 1: return cands[0]
    if not cands:
        sys.exit("no atlas on this machine: an instructor builds one with /atlas-build, a student "
                 "fetches the class's with /course-init")
    sys.exit(f"ambiguous atlas folder ({cands}): name one in state/status.md as '- atlas folder: <name>'")
SLUG = _active_atlas()
ATLAS = f"{ROOT}/atlas/{SLUG}"
if not os.path.exists(f"{ATLAS}/graph/structure.jsonl"):
    sys.exit(f"state/status.md names atlas folder {SLUG!r} but atlas/{SLUG}/graph/structure.jsonl is "
             "absent: fetch the map with /course-init, or correct the '- atlas folder:' line")
try: MANIFEST = json.load(open(f"{ATLAS}/manifest.json", encoding="utf-8"))
except (FileNotFoundError, ValueError): MANIFEST = {}

# ---- stable keys and the discipline track: keys.py, the one copy ----
# key_for must stay identical to the rule that wrote the atlas (crawl.py loads the same file); the
# self-test below checks that the map on disk, which an older build may have posted, still agrees.
slug, key_for, resolve_collisions = keys.slug, keys.key_for, keys.resolve_collisions
DISCIPLINE, TRACK_RE, track_for = keys.DISCIPLINE, keys.TRACK_RE, keys.track_for

# ---- self-test the key scheme against the atlas ----
atlas = [json.loads(l) for l in open(f"{ATLAS}/graph/structure.jsonl", encoding="utf-8") if l.strip()]
test_rows = [{"key": key_for(r["type"], r.get("title") or r.get("name")),
              "title": r.get("title") or r.get("name"), "canvas_id": r.get("canvas_id"),
              "_want": r["key"]}
             for r in atlas if r.get("type") and (r.get("title") or r.get("name"))]
resolve_collisions(test_rows)
tested = len(test_rows); mism = sum(1 for r in test_rows if r["key"] != r["_want"])
print(f"[self-test] key scheme reproduces {tested-mism}/{tested} atlas keys", file=sys.stderr)
if mism:
    shown = 0
    for r in test_rows:
        if r["key"] == r["_want"]: continue
        shown += 1
        if shown > 20:
            print(f"  ... and {mism - 20} more", file=sys.stderr); break
        print(f"  MISMATCH want {r['_want']!r} got {r['key']!r}", file=sys.stderr)
if mism > tested * 0.02:
    sys.exit("key scheme does not reproduce atlas keys: .eduard/tools/keys.py and the rule that wrote this "
             "atlas (docs/atlas-spec.md 'Stable keys'; an older build, perhaps) have diverged; rebuild and "
             "re-post the map or reconcile the rule before syncing, and never by loosening this threshold")

UNLISTED = set()   # snapshot types whose listing Canvas refused this run
TIMEOUT = 60

def get(path, params=None, kind=None, optional=False):
    """Every page of one GET. A refused key, a refused course or an outage exits before anything is
    written, so the previous snapshot stands. A listing named by `kind` that Canvas refuses returns
    None instead and records the kind in UNLISTED; an `optional` call (enrichment only) returns None
    the same way without recording anything. Canvas answers a hidden navigation tab with 404 and a
    missing permission with 401 without WWW-Authenticate; only a 401 carrying that header means the
    key itself was refused, and that one always stops the sync."""
    url = path if path.startswith("http") else f"{BASE}/api/v1{path}"
    if params: url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    stands = "nothing written, the previous snapshot stands"
    if not canvas_http.on_base(url, BASE):
        sys.exit(f"{path} is not on the course's Canvas address; refused (docs/canvas-playbook.md rule 5), {stands}")
    out = []
    try:
        for data, _ in canvas_http.pages(url, base=BASE, token=TOK, timeout=TIMEOUT, pause=0):
            out.extend(data if isinstance(data, list) else [data])
        return out
    except canvas_http.OffBase as e:
        sys.exit(f"Canvas pointed the next page of {path} at {e.netloc}, not the course's Canvas address; "
                 f"stopped there (docs/canvas-playbook.md rule 5), {stands}")
    except canvas_http.PageCap:
        sys.exit(f"{path} runs past {canvas_http.MAX_PAGES} pages; stopped rather than record a partial picture "
                 f"(docs/canvas-playbook.md pagination cap), {stands}")
    except urllib.error.HTTPError as e:
        if e.throttled:
            sys.exit(f"Canvas answered {e.code} for {path} {canvas_http.ATTEMPTS} times (busy or down); {stands}")
        dead_key = canvas_http.dead_key(e)
        if (kind or optional) and e.code in (401, 403, 404) and not dead_key:
            print(f"[skip] {path}: Canvas answered {e.code}; carrying on without it", file=sys.stderr)
            if kind: UNLISTED.add(kind)
            return None
        # only a 401 carrying WWW-Authenticate means the key (playbook gotcha 5); a permission 401
        # on the course itself is a course the account cannot open, which /course-init cannot fix
        hint = f" (the connection was refused: {canvas_http.reconnect()})" if dead_key else ""
        sys.exit(f"Canvas answered {e.code} for {path}{hint}; {stands}")
    except canvas_http.NotJson:
        sys.exit(f"Canvas sent something other than JSON for {path} (a maintenance or sign-in page?); {stands}")
    except canvas_http.NETWORK_ERRORS as e:
        sys.exit(f"Canvas unreachable at {BASE} ({canvas_http.reason(e)}); {stands}")

ts, latest, earliest = keys.ts, keys.latest, keys.earliest
NOW = datetime.datetime.now(datetime.timezone.utc)

course = get(f"/courses/{CID}", {"include[]": "term"})[0]
start = ts(course.get("start_at")) or ts((course.get("term") or {}).get("start_at"))
if not start:  # some instances embed the dates in the course name: "... - 08/10/2026 - 11/06/2026"
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", course.get("name", ""))
    if m:
        mo, dy, yr = map(int, m.groups())
        start = datetime.datetime(yr, mo, dy, tzinfo=datetime.timezone.utc)
print(f"[course] {course.get('name')!r} start={start}", file=sys.stderr)

def week_of(dt):
    if not dt or not start: return None
    return max(0, ((dt - start).days // 7) + (1 if dt >= start else 0)) if dt >= start else 0

items = []
def add(typ, title, cid_, url, state, released_at=None, unlock_at=None, due_at=None, points=None,
        folder_path=None, lock_at=None, size=None, modified_at=None):
    # week_current is when an item went up (for an event, when it happens); a graded item falls due
    # a week or two later, so "due this week" needs its own number, counted the same way
    row = {"key": key_for(typ, title), "canvas_id": cid_, "url": url, "type": typ,
           "state": state, "released_at": released_at, "unlock_at": unlock_at,
           "due_at": due_at, "lock_at": lock_at, "points": points,
           "week_current": week_of(ts(released_at)) if released_at else None,
           "week_due": week_of(ts(due_at)) if due_at else None, "title": title}
    track = track_for(title, folder_path)
    if track: row["track"] = track
    # reconcile.py's content stamp, and the folder that places a file on this year's session
    if size is not None: row["size"] = size
    if modified_at: row["modified_at"] = modified_at
    if folder_path: row["folder"] = folder_path
    items.append(row)

def gate(published, hidden=False, locked=False, unlock_at=None, lock_at=None, rec=None, closes=True):
    """The playbook's availability gate (gotcha 3) as (state, unlock_at). `rec` is the Canvas record
    itself: its hidden_for_user and locked_for_user are Canvas's own verdict for the person syncing,
    and catch what the item's dates do not say (a module that opens next week, a prerequisite not
    yet met). A locked item keeps its opening date only while that date is ahead, so the resolver
    can flip it by the clock; with none ahead it stays closed until the next look. `closes=False`
    marks a quiz or assignment: its lock date closes it without withdrawing it (Canvas locks it for a
    student once that date passes, yet its page still opens, marked closed), so that lock alone leaves
    it released, just as its own lock_at, which the caller records rather than gates, does."""
    rec = rec or {}
    if hidden or rec.get("hidden_for_user"): return "unreleased", None
    if rec.get("locked_for_user"):
        info = rec.get("lock_info") or {}
        module = info.get("context_module") or {}
        opens = latest(unlock_at, info.get("unlock_at"), module.get("unlock_at"))
        if opens and ts(opens) > NOW: return "unreleased", opens
        closed = ts(info.get("lock_at"))
        if closes or module or not (closed and closed <= NOW):
            return "unreleased", None
    ua, la = ts(unlock_at), ts(lock_at)
    if locked and not ua: return "unreleased", None
    if ua and ua > NOW: return "unreleased", unlock_at
    if la and la < NOW: return "unreleased", None
    return ("released", None) if published else ("unreleased", None)

def release_date(state, pending, unlock_at, created_at):
    """This year's release timestamp, by the rule crawl.py's resolve_release dated the map with:
    week_current counts the week an item opens, never the week it was
    uploaded (a course copied from last year uploads everything before term starts). A released
    item opened at its stated unlock, else when it was created; a held-out one opens at the future
    unlock the gate returned (`pending`), or has no date yet."""
    if state == "released": return unlock_at or created_at
    return pending

# Folders carry a file's discipline, and pass their hiding, unpublishing and schedule down to every
# file inside, which the file record itself does not say: an instructor's listing shows those files as
# open. Enrichment only: a refusal costs tracks and folder state, and a student's own file listing
# already leaves out what a hidden or unpublished folder holds.
folders = {f.get("id"): f for f in get(f"/courses/{CID}/folders", {"per_page": 100}, optional=True) or []}
folder_path = {fid: f.get("full_name") or "" for fid, f in folders.items()}

# keys.folder_states: the map and the snapshot gate a file by the same call.
_folder_states = keys.folder_states
FOLDER_STATE = _folder_states(folders)
# The companion's own delivery file (published by /atlas-publish into folder eduard) is not
# course material: left in, it would be listed and read as one.
ATLAS_ZIP_RE = keys.ATLAS_ZIP_RE
ATLAS_PAGE = "eduard"   # the one course page /atlas-publish writes; it links the posted map by file id
THIS_ATLAS_RE = re.compile(rf"atlas-{re.escape(SLUG)}-v(\d+)\.zip")
posted = []   # (version, file) for released zips of this atlas

# Modules, one look for two jobs. A module's opening date gates everything in it while module and item
# are published; any one module holding an item is enough, hence the earliest date. Mirrors
# .eduard/tools/crawl.py, so an instructor's picture is the student view. And links to outside websites
# and tools (ExternalUrl, ExternalTool) exist only as module items, where crawl.py records them as
# external_url items, so without this look no outside link would ever be listed.
# A link is one row per crawl.py identity (item type, title slug, target), however many modules repeat
# it: the first occurrence's id orders collisions as in the crawl, and the most open occurrence sets
# the state and the address. A refusal (a course that hides Modules) never stops the sync: it costs
# the module dates, and since module items are the only source of outside links, it lists
# external_url as unlisted, so the map's links read unknown rather than absent. A student's own
# locked_for_user still closes what a module gates.
MODULE_OPENS = {}   # ("Page", page url) or (Canvas item type, content id) -> earliest module unlock_at
LINKED_FILES = set()   # file ids that modules or readable pages link: the per-item route when files cannot be listed
module_links = {}   # crawl.py's identity for a link -> its first placement and its most open one
for m in sorted(get(f"/courses/{CID}/modules", {"include[]": ["items", "content_details"], "per_page": 100},
                    kind="external_url") or [], key=lambda m: m.get("position") or 0):
    entries = m.get("items")
    if entries is None or (m.get("items_count") or 0) > len(entries):
        # gotcha 1: a large module silently drops its embedded items
        entries = get(f"/courses/{CID}/modules/{m.get('id')}/items",
                      {"include[]": "content_details", "per_page": 100}, optional=True) or []
    for it in entries:
        kind = it.get("type")
        if kind in ("ExternalUrl", "ExternalTool"):
            ident = (kind, slug(it.get("title") or ""), it.get("external_url") or it.get("content_id"))
            st, ua = gate(m.get("published") is not False and it.get("published") is not False,
                          unlock_at=m.get("unlock_at"), rec=it.get("content_details"))
            link = module_links.setdefault(ident, {"first": it, "state": None, "unlock_at": None})
            if (link["state"] is None or (st == "released" and link["state"] != "released")
                    or (st == link["state"] == "unreleased" and ua
                        and (not link["unlock_at"] or ts(ua) < ts(link["unlock_at"])))):
                link.update(state=st, unlock_at=ua, url=it.get("html_url"), opens=m.get("unlock_at"))
        elif m.get("unlock_at") and m.get("published") is not False and it.get("published") is not False:
            ref = ("Page", it.get("page_url")) if kind == "Page" else (kind, it.get("content_id"))
            MODULE_OPENS[ref] = earliest(MODULE_OPENS.get(ref), m["unlock_at"])
        if kind == "File" and it.get("content_id"): LINKED_FILES.add(int(it["content_id"]))

def add_page(p):
    if p.get("url") == ATLAS_PAGE: return   # the companion's own pointer page is not course material
    # a scheduled page states its date as publish_at, the field crawl.py gated the map with
    opens = latest(p.get("publish_at"), MODULE_OPENS.get(("Page", p.get("url"))))
    st, ua = gate(p.get("published", False), hidden=bool(p.get("hide_from_students")),
                  unlock_at=opens, rec=p)
    add("page", p.get("title",""), p.get("page_id"), p.get("html_url"), st,
        released_at=release_date(st, ua, opens, p.get("created_at")), unlock_at=ua,
        modified_at=p.get("updated_at"))
    for fid in re.findall(r"/files/(\d+)", p.get("body") or ""): LINKED_FILES.add(int(fid))
for p in get(f"/courses/{CID}/pages", {"per_page": 100}, kind="page") or []:
    add_page(p)
def add_file(f):
    fs = FOLDER_STATE.get(f.get("folder_id"), {})
    opens = latest(f.get("unlock_at"), fs.get("unlock_at"), MODULE_OPENS.get(("File", f.get("id"))))
    locked = bool(f.get("locked") or fs.get("locked"))   # a file's `locked` is Canvas's unpublished
    st, ua = gate(not locked, hidden=bool(f.get("hidden") or fs.get("hidden")), locked=locked,
                  unlock_at=opens, lock_at=earliest(f.get("lock_at"), fs.get("lock_at")), rec=f)
    fpath = folder_path.get(f.get("folder_id"), "")
    names = [n for n in (f.get("display_name"), f.get("filename")) if n]
    if any(ATLAS_ZIP_RE.fullmatch(n) for n in names) or fpath.split("/")[1:2] == ["eduard"]:
        m = next((THIS_ATLAS_RE.fullmatch(n) for n in names if THIS_ATLAS_RE.fullmatch(n)), None)
        if m and st == "released": posted.append((int(m.group(1)), f))
        return
    add("file", f.get("display_name",""), f.get("id"),
        f"{BASE}/courses/{CID}/files/{f.get('id')}", st,
        released_at=release_date(st, ua, opens, f.get("created_at")), unlock_at=ua, folder_path=fpath,
        size=f.get("size"), modified_at=f.get("modified_at") or f.get("updated_at"))
for f in get(f"/courses/{CID}/files", {"per_page": 100}, kind="file") or []:
    add_file(f)

# ---- the per-item route: a course that hides its Pages or Files from students ----
# Canvas refuses a student the course-wide listing while that navigation is hidden, but answers a
# page fetched by its url and a file fetched by its id with the student's own verdict (published,
# locked_for_user), which is all the answering skills need. The map's page keys are those urls, and
# readable pages and modules link the files, so nothing a student can reach stays unknown.
def probe(path):
    """(status, record) for one GET that must not stop the sync: 404 absent, 401/403 closed to this account,
    0 unreachable or unreadable. Throttles are waited out by canvas_http like every other request."""
    try:
        data, _ = canvas_http.get_json(f"{BASE}/api/v1{path}", base=BASE, token=TOK, timeout=TIMEOUT)
        return 200, data
    except urllib.error.HTTPError as e:
        return e.code, None
    except (canvas_http.NotJson,) + canvas_http.NETWORK_ERRORS:
        return 0, None

def probe_all(paths):
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(probe, paths))

if "page" in UNLISTED:
    by_slug = {}
    for r in atlas:
        if r.get("type") != "page": continue
        u = r.get("url") or ""
        # crawl.py stores a page's url slug (older maps stored its html_url); the key's slug is the fallback
        s_ = u.rsplit("/pages/", 1)[-1] if "/pages/" in u else (u if u and "/" not in u else r["key"].split(":", 1)[1])
        by_slug.setdefault(s_, r)
    answers = probe_all([f"/courses/{CID}/pages/{urllib.parse.quote(s_, safe='')}" for s_ in by_slug])
    got = 0
    for (s_, r), (code, p) in zip(by_slug.items(), answers):
        if code == 200 and isinstance(p, dict):
            add_page(p); got += 1
        elif code in (401, 403):   # it exists this year, and this account may not open it yet
            add("page", r.get("title") or r.get("name") or s_, None, None, "unreleased")
    # every map page was checked one by one, so one that answered 404 is absent, not unknown
    UNLISTED.discard("page")
    print(f"[per-item] pages checked by url: {len(by_slug)}, open to this account: {got}", file=sys.stderr)

if "file" in UNLISTED and LINKED_FILES:
    ids = sorted(LINKED_FILES)
    answers = probe_all([f"/courses/{CID}/files/{fid}" for fid in ids])
    got = 0
    for fid, (code, f) in zip(ids, answers):
        if code == 200 and isinstance(f, dict):
            add_file(f); got += 1
    print(f"[per-item] files checked by id: {len(ids)} (linked from pages and modules), open to this account: {got}",
          file=sys.stderr)

quiz_created = {}   # a classic quiz has no created_at; its assignment twin does (as in crawl.py)
for a in get(f"/courses/{CID}/assignments", {"per_page": 100}, kind="assignment") or []:
    if a.get("is_quiz_assignment"):
        if a.get("quiz_id"): quiz_created[a["quiz_id"]] = a.get("created_at")
        continue
    # Past its lock date a quiz or assignment has closed, not gone unreleased: its page still opens
    # (Canvas marks it closed) and "when was it due" needs the row, so lock_at is recorded, not gated.
    opens = latest(a.get("unlock_at"), MODULE_OPENS.get(("Assignment", a.get("id"))))
    st, ua = gate(a.get("published", False), unlock_at=opens, rec=a, closes=False)
    add("assignment", a.get("name",""), a.get("id"), a.get("html_url"), st,
        released_at=release_date(st, ua, opens, a.get("created_at")), unlock_at=ua,
        due_at=a.get("due_at"), points=a.get("points_possible"), lock_at=a.get("lock_at"))
for q in get(f"/courses/{CID}/quizzes", {"per_page": 100}, kind="quiz") or []:
    own = q.get("unlock_at") or earliest(*(d.get("unlock_at") for d in q.get("all_dates") or []))
    opens = latest(own, earliest(MODULE_OPENS.get(("Quiz", q.get("id"))),
                                 MODULE_OPENS.get(("Assignment", q.get("assignment_id")))))
    st, ua = gate(q.get("published", False), unlock_at=opens, rec=q, closes=False)   # lock_at recorded, not gated (above)
    add("quiz", q.get("title",""), q.get("id"), q.get("html_url"), st,
        released_at=release_date(st, ua, opens, quiz_created.get(q.get("id"))),
        unlock_at=ua, due_at=q.get("due_at"), points=q.get("points_possible"), lock_at=q.get("lock_at"))
for d in get(f"/courses/{CID}/discussion_topics", {"only_announcements": "true", "per_page": 100},
             kind="discussion_announcement") or []:
    posted_at = ts(d.get("posted_at")); delayed = ts(d.get("delayed_post_at"))
    st = "released" if (posted_at and posted_at <= NOW and not (delayed and delayed > NOW)) else "unreleased"
    add("discussion_announcement", d.get("title",""), d.get("id"), d.get("html_url"), st,
        released_at=d.get("posted_at"))
# The window follows this offering's start, so the same tool keeps working year after year.
anchor = start or NOW
for e in get("/calendar_events", {"type": "event", "context_codes[]": f"course_{CID}",
                                  "start_date": (anchor - datetime.timedelta(days=60)).date().isoformat(),
                                  "end_date": (anchor + datetime.timedelta(days=365)).date().isoformat(),
                                  "per_page": 100}, kind="calendar_event") or []:
    if e.get("workflow_state") == "deleted": continue   # gone from the course; crawl.py skips them too
    add("calendar_event", e.get("title",""), e.get("id"), e.get("html_url"),
        "released", released_at=e.get("start_at"))
# the module links gathered above; the url is Canvas's module-item address, never the outside one
for link in module_links.values():
    add("external_url", (link["first"].get("title") or "").strip(), link["first"].get("id"), link["url"],
        link["state"], released_at=release_date(link["state"], link["unlock_at"], link["opens"], None),
        unlock_at=link["unlock_at"])

# ---- this year's own keys; the map's items of a kind Canvas would not list ----
resolve_collisions(items)
dupes = sorted(k for k, n in collections.Counter(i["key"] for i in items).items() if n > 1)
if dupes:
    sys.exit(f"{len(dupes)} key(s) claimed by two current items ({dupes[:5]}): the snapshot is read "
             f"by key, so one row would be invisible; fix the key scheme before writing it")
atlas_folders = {r["key"]: r.get("title") or "" for r in atlas
                 if r.get("kind") == "container" and r.get("container_type") == "folder"}

def unlisted_row(r):
    """A map item of a kind this account cannot list: unknown, never absent, so it is written under
    the map's key and reads `unlisted` (never read, linked or dated)."""
    title = r.get("title") or r.get("name")
    row = {"key": r["key"], "canvas_id": None, "url": None, "type": r.get("type"),
           "state": "unlisted", "unlisted": True, "title": title}
    track = r.get("track") or track_for(
        title, atlas_folders.get(r.get("container_key")) if r.get("type") == "file" else None)
    if track: row["track"] = track
    return row
listed_keys = {i["key"] for i in items}
unlisted_rows = [unlisted_row(r) for r in atlas
                 if r.get("type") in UNLISTED and r.get("key") and r["key"] not in listed_keys]

# ---- what changed since the last look ----
VISIBLE = ("released",)
def _previous_states():
    """key -> state from the snapshot being replaced; None when there is none for this atlas."""
    try:
        prev_meta = json.load(open(f"{ROOT}/state/snapshot/meta.json", encoding="utf-8"))
        if prev_meta.get("atlas_slug") not in (None, SLUG): return None
        return {r["key"]: r.get("state") for r in
                (json.loads(l) for l in open(f"{ROOT}/state/snapshot/current.jsonl", encoding="utf-8") if l.strip())}
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        return None   # a first look, or a damaged picture that is replaced wholesale either way
prev = _previous_states()
# a closed quiz or assignment (lock date passed) is not news, whatever an older picture called it,
# and neither is an item the older picture held as unlisted: it was unknown then, not unposted
newly = (collections.Counter(i["type"] for i in items
                             if i["state"] in VISIBLE and prev.get(i["key"]) not in VISIBLE + ("unlisted",)
                             and not (i.get("lock_at") and ts(i["lock_at"]) < NOW))
         if prev is not None else None)

# ---- newer atlas posted? ----
def _when(s):
    try: return ts(s)
    except (TypeError, ValueError): return None
local_version = MANIFEST.get("version") if isinstance(MANIFEST.get("version"), int) else 0

def posted_via_page():
    """The map the eduard page links, fetched by file id: the route a student's copy uses when the
    course hides its Files page (a page read and a file read by id carry no tab check; the file listing
    does). Only this slug's exact name counts, as in atlas-fetch.py."""
    page = get(f"/courses/{CID}/pages/{ATLAS_PAGE}", optional=True)
    body = (page[0] if isinstance(page, list) and page else page or {}).get("body") or ""
    found = []
    for fid in dict.fromkeys(re.findall(r"/files/(\d+)", body)):
        rec = get(f"/courses/{CID}/files/{fid}", optional=True)
        rec = rec[0] if isinstance(rec, list) and rec else rec
        if not isinstance(rec, dict): continue
        names = [n for n in (rec.get("display_name"), rec.get("filename")) if n]
        m = next((THIS_ATLAS_RE.fullmatch(n) for n in names if THIS_ATLAS_RE.fullmatch(n)), None)
        st, _ = gate(not rec.get("locked"), hidden=bool(rec.get("hidden")), locked=bool(rec.get("locked")),
                     unlock_at=rec.get("unlock_at"), lock_at=rec.get("lock_at"), rec=rec)
        if m and st == "released": found.append((int(m.group(1)), rec))
    return found

if not posted: posted = posted_via_page()
update = None
if posted:
    n, f = max(posted, key=lambda p: (p[0], p[1].get("id") or 0))
    built, created = _when(MANIFEST.get("built_at")), _when(f.get("created_at"))
    # A posted copy older than the local build is never offered: an instructor's unpublished rebuild
    # (no version yet, or still carrying the version it started from) would be replaced by the stale
    # posted one. atlas-fetch.py's skip_reason applies the same rule.
    if n > local_version and not (built and created and created < built):
        update = {"version": n, "file_id": f.get("id"), "size": f.get("size"),
                  "display_name": f.get("display_name") or f.get("filename")}

def write_atomic(path, text):
    """Readers never see a half-written picture, and a crash leaves the previous one in place."""
    with open(f"{path}.tmp", "w", encoding="utf-8") as w: w.write(text)
    os.replace(f"{path}.tmp", path)

os.makedirs(f"{ROOT}/state/snapshot", exist_ok=True)
write_atomic(f"{ROOT}/state/snapshot/current.jsonl",
             "".join(json.dumps(r, separators=(",", ":")) + "\n"
                     for r in items + unlisted_rows))
counts = collections.Counter(i["state"] for i in items + unlisted_rows)
bytype = collections.Counter((i["type"], i["state"]) for i in items)
print("[breakdown]", json.dumps({f"{t}/{s}": n for (t, s), n in sorted(bytype.items())}), file=sys.stderr)
current_week = week_of(NOW)
meta = {"checked_at": NOW.isoformat(), "course_id": CID,
        "atlas_slug": SLUG,
        "course_name": course.get("name"),
        "course_start": start.isoformat() if start else None,
        "current_week": current_week,
        "counts": dict(counts),
        "newly_posted": dict(newly) if newly is not None else None,
        "atlas_update_available": update,
        "unlisted": sorted(UNLISTED)}
write_atomic(f"{ROOT}/state/snapshot/meta.json", json.dumps(meta, indent=1))
print(json.dumps(meta))

# ---- status.md: the session banner source; the hook reads the course and atlas folder lines ----
auth = {}
try: auth = json.load(open(f"{ROOT}/state/auth.json", encoding="utf-8"))
except (FileNotFoundError, ValueError): pass
if not isinstance(auth, dict): auth = {}
NOUN = {"page": ("page", "pages"), "file": ("file", "files"), "assignment": ("assignment", "assignments"),
        "quiz": ("quiz", "quizzes"), "discussion_announcement": ("announcement", "announcements"),
        "calendar_event": ("calendar event", "calendar events"), "external_url": ("link", "links")}
mcounts = MANIFEST.get("counts") or {}
source = MANIFEST.get("term") or MANIFEST.get("source_run")
map_bits = [f"built from the {source} offering" if source else "present"]
if mcounts.get("weeks"): map_bits.append(f"{mcounts['weeks']} release weeks")
if isinstance(MANIFEST.get("version"), int): map_bits.append(f"version {MANIFEST['version']}")
lines = [f"- course: {course.get('name')} (current offering)",
         f"- atlas folder: {SLUG}",
         f"- curriculum map: {', '.join(map_bits)}"]
if mcounts.get("resources") and mcounts.get("concepts"):
    lines.append(f"- the map holds {mcounts['resources']:,} materials and {mcounts['concepts']:,} concepts")
lines += [f"- we are in week {current_week} of the course" if current_week is not None
          else "- this offering's start date is unknown, so there is no week number",
          f"- materials a student can open right now: {counts['released']}",
          f"- listed this year and not open yet: {counts['unreleased']}"]
if UNLISTED:
    lines.append("- kinds of material Canvas would not list for this account: "
                 + ", ".join(NOUN.get(t, (t, t))[1] for t in sorted(UNLISTED))
                 + f" ({counts['unlisted']} map items, neither known open nor known closed: reached through "
                 "the course's own navigation, usually Modules)")
if newly is not None:
    lines.append("- newly posted since last look: " +
                 (", ".join(f"{n} {NOUN.get(t, (t, t))[n != 1]}" for t, n in newly.most_common()) or "nothing"))
if update:
    lines.append(f"- newer curriculum map posted by the instructor: version {update['version']} "
                 "(offer once to pick it up)")
lines += [f"- picture last checked: {NOW.strftime('%Y-%m-%d %H:%M UTC')}",
          f"- auth: connected as {auth.get('role', 'unknown')}, "
          f"connection valid to {(auth.get('expires_at') or '?')[:10]}"]
write_atomic(f"{ROOT}/state/status.md", "# EduARD status\n\n" + "\n".join(lines) +
             "\n\nAnswering rules: docs/answering-guide.md (G1 to G7). Picture of the course: state/snapshot/; "
             "how it meets the curriculum map: state/reconcile/.\n")
