# Atlas specification: the curriculum map data format

**The atlas is an LLM knowledge base.** Shipped tools and agents build it during `/atlas-build`, a structural check (`check.py`) gates it, and the answering skills read it. It is not a document for people: an instructor never needs to open it (they built the course; they already know it). Every format decision below serves one reader, a future Claude session navigating the course with grep-first, progressive-disclosure reads. The map only needs to be good enough for navigation and connections; descriptions are a bonus, not a deliverable to be audited.

Always call the graph the **curriculum map** in any user-facing text.

Current version: **`atlas_spec_version: 2`**. A version 1 atlas still loads in every tool; readers treat every v2 addition as optional (see "v1 to v2" at the end).

## Directory layout

```
atlas/<course-slug>/
├── MAP.md                 # entry point: how an answering session navigates this atlas
├── TEACHING.md            # the teaching note: how this course wants to be taught (v2, optional)
├── manifest.json          # identity, source, spec version, published version, checksums, counts
├── graph/
│   ├── structure.jsonl    # deterministic skeleton, written by crawl.py; never hand-edited
│   ├── concepts.jsonl     # concept nodes (the ideas the course teaches)
│   ├── links.jsonl        # all edges: resource to concept, concept to concept
│   └── staging/           # build intermediates; deleted at finalize, never published
├── weeks/NN.md            # one file per release week: the resource entries (canonical home of descriptions)
└── timeline.md            # week by week: what is taught when; coverage summary
```

**Time is the spine.** Teaching teams organise Canvas however they please: some use modules as the backbone, some use pages as a wiki with a deep files tree and modules only for quizzes. The atlas never assumes any container is the backbone. Containers (modules, folders) are recorded as metadata, and the organising axis is **release time**. The unit of description, batching and the timeline is the **release week**, derived from each item's resolved release date.

`atlas/` contents are never committed to this repo; the atlas travels as a zip through Canvas (`docs/packaging.md`).

Nothing else belongs in the folder. `publish.py` leaves `graph/staging/` and dotfiles out and refuses to package any other file outside this layout, and `atlas-fetch.py` refuses a posted map that lists one, above all a `CLAUDE.md`, `AGENTS.md`, `.claude/`, `.agents/`, `.codex/` or `.eduard/`, which Claude Code or Codex would read as instructions.

A person's copy never changes its atlas. What it learns from this year's course lives in its own overlay under `state/reconcile/` ("The per-copy overlay" below).

## Stable keys (identity across years)

Canvas IDs churn between offerings; names mostly do not. Every node's identity is `<type>:<normalized-title>`, where normalization lowercases the title, turns every character outside `a-z0-9` into `-`, collapses runs of `-` and trims them from both ends. The type is kept verbatim and nothing is stripped, so a file keeps its extension. Examples: `page:bayes-rule-primer`, `assignment:problem-set-3`, `file:cbb2-reading-2025-pdf`. Two items that normalize to the same key get `-2`, `-3` suffixes: the bare key goes to an item whose title does not end in `_`, and ties go by Canvas id order. Concept keys are `concept:<normalized-canonical-name>`.

The rule lives in one place, `.eduard/tools/keys.py` (`slug`, `key_for`, `resolve_collisions`), which `crawl.py` (build), `sync.py` (the look) and the matcher load by path, so the map and the snapshot cannot drift apart by a copy. `sync.py` still self-tests that rule against the atlas on disk before it writes anything, because a posted map may have been written by an older build. Canvas ids and live URLs are attachments, never identity.

## graph/structure.jsonl (deterministic layer)

One JSON object per line. Records, by `kind`:

- `{"kind":"course", "key", "canvas_id", "name", "term", "start_at", "backbone": "modules|pages_wiki|files_tree|mixed|time_only", "source_run"}`. `backbone` records how the teaching team actually uses Canvas, for the answering session; it never changes how the atlas is organised.
- `{"kind":"container", "container_type": "module|folder", "key", "canvas_id", "title", "position", "parent_key", "items_count"}`: modules and file folders, metadata only. A folder's `title` is its full path (`course files/Anatomy/Anatomy 1`).
- `{"kind":"item", "key", "canvas_id", "type": "page|assignment|quiz|file|external_url|discussion_announcement|calendar_event", "title", "container_key", "released_at", "week", "published", "due_at", "unlock_at", "lock_at", "hidden", "url", "mime_type", "size", "track", "source_run"}`: **every** content object in the course, whether or not a module references it: all pages, all files (the folder tree walked), all assignments, all quizzes, module items, announcements, calendar events. Type-specific extras may appear and readers ignore what they do not use: `points`, `submission_types`, `has_description` (assignments); `quiz_type`, `question_count`, `time_limit` (quizzes); `filename` (files); `start_at`, `end_at` (calendar events). One extra is a rule, not a detail: `locate_only: true` marks a file or page of student personal data (a roster, or a table, group, room or partner list; playbook rule 2a), set by the title rule in `keys.py` (`LOCATE_ONLY_RE`), which `crawl.py` applies when it writes a row. `resolve.py` applies the same rule to rows without the flag (a v1 atlas, an item renamed since), and the answering skills point to such a document and never read it. `url` is the item's address in the source offering as Canvas shows it to someone enrolled there: the live link a person opens in the browser, never a fetch address. It is the object's `html_url` for pages, assignments, quizzes, announcements, calendar events and module links, and `<base>/courses/<course id>/files/<file id>` (the file's preview page) for files. It never carries a file download `verifier`, which would open the file for anyone holding the link; answers never use it, since every link a student gets comes from the snapshot (G2). Readers fetch by `canvas_id` through the API, a file's download address coming fresh from `GET /api/v1/courses/:id/files/:fid` (`docs/canvas-playbook.md`).

Rules: built only from playbook-sanctioned GETs (no grades, no submissions, no discussions); written wholesale by `crawl.py` on every build or scoped re-run; never hand-edited. Nothing else writes it.

**`released_at`, the resolved release timestamp,** is the canonical sequencing field, computed per item by the availability gate in this order: `hidden`, then `locked` (without `unlock_at`), then `unlock_at`, then `lock_at`, then the published or created date. A file also takes the hiding, unpublishing and schedule of every folder above it. An item held in a published module, as a published module item, opens no earlier than the earliest such module's `unlock_at`. `crawl.py` and `sync.py` both apply these two rules (the folder part through `keys.py`'s `folder_states`), and both skip calendar events whose `workflow_state` is `deleted`. At sync time, Canvas's own `hidden_for_user` and `locked_for_user` for the person syncing close an item whatever its dates say, and the row keeps `unlock_at` only while that date is still ahead. An outside link in a module (`external_url`) has no date of its own in Canvas: when the link and a module holding it are published and no module unlock date gates it, its `released_at` is the earliest `released_at` among the other items in its published modules, else the course start. `week` is the integer week of `released_at` counted from the course start (`start_at`, falling back to term start): 0 for pre-course releases, null only when no date exists at all. Coverage takes an explicit `as_of` date, so any moment in the semester can be reconstructed.

### `track` (v2, optional)

The discipline or thread an item belongs to, as a lowercase slug (`anatomy`, `immunology`, `clinic`). The rule, exactly: try each folder-path component below the course's root files folder, outermost first, then the item's title (only files have a folder path; every other item is tried by its title alone). Slug each candidate with the stable-key normalization above and match it against `TRACK_RE`, `(?:20\d\d-)?(<a DISCIPLINE spelling>)(?=-|\d|$)`: the discipline must open the name, after an optional year, and end at a hyphen, a digit or the end. The first candidate that matches wins, mapped through the `DISCIPLINE` table to its canonical slug (`fa` and `anatomy` both give `anatomy`); when none matches, the track is null. So a file in `RAE Images/CBB 4` is `cbb`, "Path 7 Reading" is `pathology`, and "Pathway overview", "Faculty directory" and Canvas's own buckets such as `Uploaded Media` give nothing. `keys.py` holds the rule (`DISCIPLINE`, `TRACK_RE`, `track_for`); `sync.py` (snapshot rows), `crawl.py` (item rows) and `weave.py` (`derive_track`, for `migrate`) all load it, so a change there reaches the three writers at once. Every reader takes `track` from the item row, the week entry or the snapshot row, treats a missing or null `track` as unknown, and never derives one by any other rule.

## weeks/NN.md (canonical home of descriptions)

One file per release week (`00.md` for pre-course material). Frontmatter: `week`, `date_range`, `source_run`, `concepts:` (keys introduced this week), `containers:` (modules and folders whose items land here, informational). Body: one `### <title>` block per resource with a fixed field list:

```
### Bayes' Rule Primer
- key: page:bayes-rule-primer
- type: page
- role: primary            # primary | supplementary | assessment | administrative
- week: 4
- track: biostatistics     # v2, optional: copied from the item row; omitted or null when unknown
- what_it_is: >            # 1 sentence, what kind of thing this is
- what_it_teaches: >       # 2 to 3 sentences, the substance
- use_it_when: >           # 1 sentence, when a student should reach for it
- key_terms: [...]
- learning_objectives:     # observable verbs, 1 to 4 items
- bloom: understand        # remember|understand|apply|analyze|evaluate|create
- teaches: [concept:bayes-rule, ...]
- assumes: [concept:conditional-probability, ...]
- confidence: 0.9          # the describer's own confidence, 0 to 1
- needs_review: false      # the describer's own low-confidence flag
- source_run: "2025"
```

- `needs_review: true` is set by the describer itself when it could not stand behind its reading (a sampled or partly unreadable source, ambiguous content). Readers treat that entry's `teaches` and `assumes` as tentative. No later stage sets or clears it.
- `confidence: 0.3` marks an entry that failed the structural check twice and was reduced to its verified facts (`what_it_is`, `key_terms`, type, week, `teaches: []`).
- The matcher reports both as one flag on a source row, `thin`: the description is not enough to answer from.
- **What changes an entry after its describer.** `weave.py apply` (`/atlas-build` step 5) rewrites every entry's `teaches` and `assumes` through the concept weave's rename map, dropping keys that no longer resolve in `concepts.jsonl`, and regenerates each file's frontmatter `concepts:` as the concepts whose `week_introduced` is that week. `/atlas-build` step 6 may reduce a failing entry to its verified facts, and `weave.py migrate` adds `track`. Nothing else edits a week file after the describer.
- **Templated entries.** Quizzes, graded wrappers, calendar logistics and locate-only documents (rosters, table and group assignments) get entries filled from Canvas metadata, not from their content: `role: assessment` or `administrative`, no objectives. Their `bloom` is a placeholder (`remember`), never a judgement about the assessment; only `primary` and `supplementary` entries carry a `bloom` a describer judged.

**Describe, don't reproduce.** No verbatim span longer than **25 words** from any source, anywhere in the atlas. Descriptions characterise; the answering session fetches the real material from Canvas when depth is needed.

## graph/concepts.jsonl

`{"key":"concept:bayes-rule", "name":"Bayes' rule", "aliases":["bayes theorem"], "definition":"<1 to 2 sentences>", "week_introduced":4, "importance":0.8, "source_run":"2025"}`

Canonicalisation: one node per idea; aliases merged by the concept weave; `key` from the canonical name. `week_introduced` is the earliest week a resource teaching the concept was released. Every key in every entry's `teaches` and `assumes` resolves here. The matcher no longer reads `week_introduced`: every date it gives comes from this year's Canvas. Concepts a copy adds live in its overlay, never here.

## graph/links.jsonl

`{"src":"page:bayes-rule-primer", "rel":"teaches", "dst":"concept:bayes-rule", "weight":0.9, "confidence":0.9, "provenance":"describer|weaver", "source_run":"2025"}`

Relations, by the ends they join (`check.py` S5 enforces this): `teaches` runs from a resource to a concept; `prerequisite_of`, `builds_on` and `part_of` join two concepts; `related_to` and `example_of` start at a concept or a resource (a question image that is an example of an idea) and end at a concept. Every link ends at a concept. `weave.py apply` stores any other relation proposed from a resource as `related_to` (a resource can illustrate an idea, not order it), and keeps one `related_to` link per pair, since it has no direction. Prerequisite edges must be acyclic; module order is a strong prior for their direction. Items new this year never enter the atlas; a copy's overlay links them.

### Prerequisite relations (what the matcher walks)

There is no stored prerequisite summary. For a concept C, the matcher's `prerequisites` walks exactly these, one hop:

| Source | Reads as | X is a prerequisite of C when |
|---|---|---|
| `assumes` on a week entry | "this resource expects X" | an entry that `teaches` C lists X in `assumes` |
| link `X prerequisite_of C` | "X comes before C" | the link exists |
| link `C builds_on X` | "C rests on X" | the link exists |

It then keeps the prerequisites with at least one `released` teaching resource. `related_to`, `part_of` and `example_of` are never read as prerequisites. A thin prerequisite spine is normal; `assumes` usually carries more signal than the links.

## TEACHING.md (v2, optional): the teaching note

The instructor's "how this course wants to be taught", written by `/atlas-build` step 7 from a short conversation with the instructor and rewritten alone by `/atlas-build --teaching-note`. Frontmatter plus free prose under exactly these seven headings, in this order; any heading may be empty:

```
---
written_at: 2026-08-01T15:20:00Z
written_by_role: instructor
source_run: "2025"
---
## How strict about topics not yet reached
A brief placeholder and the date, then offer what it builds on. Never more.

## Tone with students
Warm and precise; treat them as colleagues in training.

## Emphasize
Mechanism before mnemonic, and the links between tracks.

## Steer away from
Board-exam shortcuts before the course has taught the idea.

## How this course is organised (what Canvas does not show)
Sessions are numbered within each discipline, not by date; small-group sessions meet in fixed teams.

## What to say about exams and assessments
Readiness quizzes are formative; point students to the posted practice sets.

## Anything else
```

Rules:

1. **Lead each heading with a one-line gist.** The session hook surfaces the first non-empty line under "Tone with students" and "How strict about topics not yet reached"; later lines elaborate.
2. **Readers.** Every answering skill reads it before composing (the matcher's `teaching_note` field says it exists). It shapes behaviour; it is never quoted or shown to a student.
3. **It can tighten, and loosen only the placeholder.** A note may be stricter than the answering guide (for example, a date only for future topics, no placeholder). The one thing it may loosen is G4.1: the placeholder may widen to one short paragraph of orientation (what the topic is and why it matters, still no mechanism, pathway, steps or named players). It never relaxes G1 (released only), G3 (coach, never produce), G4.6 (outside knowledge never fills the gap) or G6 (never performance). Where a note asks for that, the guide wins silently.
4. **Contents.** The instructor's own words about teaching. No student names or data, and no verbatim span over 25 words from course material.
5. **Absent file.** No teaching note: the answering skills use the guide's defaults (placeholder, date, offer).

## timeline.md

One section per week: the materials count, tracks, containers and the most central concepts introduced. Ends with a coverage table (week, concepts introduced, resource count). Derived from the files above and regenerated at finalize by `weave.py render`.

## MAP.md: the answering session's entry point

Written for the LLM that will answer questions. It must contain:

- the course's one-paragraph shape, **including its detected backbone** (for example, "this course is a wiki of pages plus a files tree; modules hold only weekly quizzes; navigate by time, not by module");
- **the source kind and what it means for dates**: built from last year's complete offering (`source_kind: prior`, the map's weeks are last year's and never said as this year's) or from this year's fully staged course (`staged`, the weeks are exact); either way scheduling answers use this year's dates from the snapshot;
- directly under the "Built from" line, **two fixed lines, exactly one of each pair, in this order** (written by `/atlas-build` step 8.2; `--teaching-note` rewrites only the first): whether `TEACHING.md` exists, `Teaching note: yes (read TEACHING.md before composing).` or `Teaching note: none yet (the instructor can add one with /atlas-build --teaching-note).`; and the source kind, `Source: the prior offering (its dates are that offering's; this year's come only from the live course).` or `Source: this year's course, fully staged (dates are exact; the live course still has the final word).`;
- navigation recipes: where a concept is taught (grep `concepts.jsonl` for the term, take the key, grep `links.jsonl` for `teaches` edges, open the week file at that heading); deadlines (the snapshot, never `structure.jsonl`, whose dates are the source offering's); week questions (`timeline.md`);
- the traps specific to this course (duplicate records, answer-key pairs, locate-only documents), each with what to do;
- the cross-offering states and what they mean for answering, citing `docs/answering-guide.md` by G-number;
- the reminder that depth comes from transient Canvas fetches, not from the atlas.

## This year's course: the snapshot and the per-copy overlay

The atlas is usually built from a prior complete offering (`source_run: "2025"`). Each copy reconciles it with this year's course itself, from what its own account sees; the atlas and its format above are untouched by that. How that works: `docs/architecture.md`, "Keeping pace with the term"; the matcher's output is described at the top of `resolve.py`.

### The snapshot (`state/snapshot/`)

The look (`reconcile.py look`, which runs `sync.py`) writes this year's listing as this account sees it, one line per item in `state/snapshot/current.jsonl`, keyed by this year's own title:

`{"key","canvas_id","url","type","state":"released|unreleased|unlisted","released_at","unlock_at","due_at","lock_at","points","week_current","week_due","title","track"?,"size"?,"modified_at"?,"folder"?,"unlisted"?: true}`

An `unlisted` row is a map item of a kind Canvas would not list for this account (a course can hide its Pages or Files from students): written under the map's key, with `canvas_id` and `url` null, the map's `title`, `track` when known, `unlisted: true` and no dates. It is unknown rather than absent, so answering neither opens nor dates it (`docs/answering-guide.md` G1).

A row's `released_at` is resolved by the same availability gate as the map's own `released_at`, using this year's dates: the item's unlock date (a page's scheduled publish date, its `publish_at`; a quiz's earliest unlock across its dates) when there is one, else its created date (a quiz's from its assignment twin), and null while it is hidden or unpublished with no future date to open on. A calendar event's is its start. As in the crawl, a file takes on the hiding, unpublishing and schedule of every folder above it. `week_current` is the week of that timestamp, the week an item opens this year and never the week it was uploaded: for a calendar event, the week it takes place; for an assignment or quiz, the week it opens, which is usually a week or two before it is due. `week_due` is the week of `due_at` (null when there is none). Both count like meta's `current_week`: week 1 is the seven days from `course_start` (UTC), and 0 is anything earlier. A due-date list selects by `week_due`, never by `week_current`. `unlock_at`, when Canvas states one, lets the matcher count an item as released once that time has passed, without a look. `lock_at` (quizzes and assignments) is this year's closing time: past it the item stays `released`, since its page still opens, and the matcher reports it as closed rather than coming. `size` and `modified_at` (files; pages carry `modified_at`) are the stamp the reconciliation compares, and `folder` is a file's folder path. Every link an answer gives comes from a snapshot or matcher row's `url` (G2): this year's link (a file's is its preview page). `read_source.py` fetches by the row's `canvas_id`, never by this `url`.

`state/snapshot/meta.json`: `{"checked_at","course_id","atlas_slug","course_name","course_start","current_week","counts","newly_posted": null | {"<type>": <count>},"atlas_update_available": null | {"version","file_id","size","display_name"},"unlisted": [<type>, ...]}`. `checked_at` is when the listing was taken; when the next look is due is decided from `state/reconcile/look.json`. `course_name` is the current offering's name in Canvas; `newly_posted` counts, by item type, the rows that became released since the snapshot it replaced, except a quiz or assignment already past its lock date and a row the replaced snapshot held as `unlisted` (unknown then, so not news now), and is null on a first look; `atlas_update_available` is set when the course's files hold a higher `v<N>` than this atlas's manifest `version`. `unlisted` names the item types whose listing Canvas refused for this account on this look (for example `["page"]`), and is empty when every listing answered; `counts` counts those rows under `unlisted`. The snapshot is derived, per-person state: regenerated by every look, never part of the distributed atlas.

### The per-copy overlay (`state/reconcile/`)

`reconcile.py` compares the snapshot with the map and keeps, per copy: `ledger.jsonl` (one verdict per item of this year's listing, settled by script where it can be and, for a page or file that is new or changed, by a reader when a question first touches it), `entries.jsonl` (the description of each material read here, with the concepts it teaches) and `concepts.jsonl` (concepts this copy added). The matcher reads them beside the atlas. Every description written here follows the entry rules above, the 25-word rule included, and comes only from a released material, never a locate-only one. Nothing in the overlay enters `atlas/`, `manifest.json` or a post, so a copy never looks newer than a posted map, and a newer posted map is reconciled the same way. Deleting `state/reconcile/` starts a copy from nothing.

## manifest.json

```json
{
  "course_slug": "foundations-of-medicine",
  "course_name": "Foundations of Medicine",
  "term": "Fall",
  "backbone": "files_tree",
  "source_course_id": 12345,
  "source_run": "2025",
  "source_kind": "prior",
  "atlas_spec_version": 2,
  "version": 3,
  "built_at": "2026-08-01T14:02:00Z",
  "teaching_note": true,
  "counts": {"containers": 0, "resources": 0, "described": 0, "templated": 0, "never_released": 0, "concepts": 0, "links": 0, "weeks": 0},
  "flags": {"needs_review": 0},
  "model_tiers": {"resource_summarizer": "haiku", "week_describer": "sonnet", "concept_weaver": "opus"},
  "files": {"MAP.md": "<sha256 hex>", "graph/concepts.jsonl": "<sha256 hex>"}
}
```

- `course_slug`: the atlas folder name under `atlas/`, lowercase letters, digits and hyphens, starting with a letter or digit (`[a-z0-9][a-z0-9-]*`). `crawl.py`, `publish.py` and `atlas-fetch.py` all enforce this one grammar; `weave.py render` fills it from the folder name when absent.
- `source_kind`: `prior` (last year's complete offering; the student side never gives the map's dates as this year's) or `staged` (this year's course, fully staged; exact). Recorded by `/atlas-build` preflight.
- `version`: positive integer, set by `publish.py` to one past the higher of this manifest's `version` (0 when absent) and any `atlas-<slug>-v<N>.zip` already in the course (`--dry-run` counts the local manifest alone), before zipping (`docs/packaging.md`, Versioning). An atlas never published has no `version`; readers treat that as 0.
- `files`: every file in the published zip except `manifest.json` itself, as a path relative to `atlas/<slug>/` with forward slashes, mapped to its lowercase hex sha256. Set by `publish.py`; `graph/staging/` is never included. `atlas-fetch.py` verifies every member against it before extracting: a mismatch, a member the map does not list, a listed file missing from the zip, or a listed path outside the directory layout above fails the whole fetch.
- `teaching_note`: true when `TEACHING.md` exists. Set when the note is written or removed; a reader that needs certainty checks for the file itself.
- `flags.needs_review`: the count of entries the describers flagged themselves.
- `model_tiers`: the model each build stage ran on.

## Provenance

Every stochastic record carries `source_run` (for example `"2025"`, `"2026-live"`, `"2026-w5-update"`) so year-over-year carry-forward and scoped re-builds stay traceable.

## v1 to v2

Every v2 addition is optional, so readers never require migration: a missing `track` is unknown, a missing `source_kind` is read as `prior`, a missing `teaching_note` means "check for the file", a missing `version` is 0. `weave.py migrate --atlas atlas/<slug>` upgrades a v1 atlas in place and does exactly this, nothing else:

1. sets `atlas_spec_version` to 2 in `manifest.json`;
2. adds `track` where it is derivable and missing, on `structure.jsonl` item rows and on the matching week entries (the same rule `crawl.py` uses);
3. adds `source_kind: "prior"` and `teaching_note` (true when `TEACHING.md` exists, else false) to `manifest.json` when they are absent.
4. replaces every `url` that carries a download `verifier` (v1 crawls stored a file's Canvas download link, which opens the file for anyone holding it) with the address a v2 crawl writes, `<scheme and host of the old link>/courses/<source_course_id>/files/<canvas_id>`, or with null when either id is missing.

Everything else (descriptions, concepts, links, old manifest keys, `MAP.md`) is left untouched, and running it twice changes nothing the second time.
