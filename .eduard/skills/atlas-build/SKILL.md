---
name: atlas-build
description: "Instructor-only: build the course's curriculum map from a complete Canvas course (last year's offering, or this year's if fully staged), have a short conversation about how the course should be taught, and post the result to Canvas. Reads every released material, describes each week, weaves the ideas and how they connect, checks the structure, writes the teaching note every student's companion follows, and reports in plain words. Use when an instructor runs /atlas-build or asks to build, create, update or refresh the curriculum map, the course knowledge base, or the teaching note (`--teaching-note` rewrites only that), or to set the course up or get it ready for students."
---

# Atlas build: drawing the curriculum map

This runbook turns one complete Canvas course into the atlas at `atlas/<slug>/` (format: `docs/atlas-spec.md`, v2): the course skeleton, one description file per release week, the concepts and their connections, `timeline.md`, `manifest.json`, `MAP.md` and the teaching note `TEACHING.md`. Done means `check.py` exits clean, `graph/staging/` is gone, the instructor has confirmed the teaching note, and they have been offered the post to Canvas. The map only has to be good enough for navigation and connections; the build favours speed and cost over review gates.

**Modes.** No atlas on this machine: a full build, steps 1 to 9. An atlas exists and the instructor asks to update or refresh it: the scoped re-run, step 10; when unclear, ask once ("Shall I update the curriculum map with what's changed in the course, or rebuild it from scratch?"; conservative default: update). `/atlas-build --teaching-note`: step 1's role gate, step 7 against the existing atlas, then step 9.

**What you cannot do here.** Write anything to Canvas (the one upload belongs to `/atlas-publish` and its own consent, reached through step 9); read grades, submissions, discussions or quiz questions (B2); start reading before the instructor's yes at step 2; touch a sign-in page.

**Voice.** `docs/voice.md` governs every sentence the instructor reads (rule 9: an expert in their subject, new to the tooling). Say "the curriculum map", "your course's materials", "a short note on how you'd like it taught". Never say file, folder, script, agent, JSON, staging, crawl, snapshot, key or commit, and never name the models doing the work (step 1's cost note names only the app's own model menu). One plain line per phase; the last thing they read is the result and an invitation.

## Non-negotiables

- **B1 Instructor only.** `state/auth.json` must say `"role": "instructor"`. Otherwise decline in one warm sentence and stop: "Building the curriculum map is something your instructor does, but I'm glad to help with the course itself. What are you working on?" No `state/auth.json`, or no `canvas_base_url` and `course_id` in it: one plain line routing to `/course-init`.
- **B2 The playbook binds.** Canvas access per `docs/canvas-playbook.md`: GET-only (this skill writes nothing to Canvas), blocklist 2a, quiz questions never fetched (7a), locate-only documents recorded by purpose only, fetched content transient, no verbatim span over 25 words anywhere in the atlas. No command carries the access key: the tools read it themselves (rule 3).
- **B3 Tiers pinned in every dispatch.** Every Agent call passes `model` explicitly: `haiku` for resource-summarizer, `sonnet` for week-describer, `opus` for concept-weaver; never the frontmatter or the session default. Tripwire: every agent returns the model id it ran on; check a wave's returns before dispatching the next, and on any id outside the intended family stop and tell the instructor: "Something in how I'm running the reading isn't right, so I'm pausing before it gets expensive. Nothing is lost; I'll pick up where I stopped."
- **B4 Transient tooling.** Extracted text, batches, capsules, proposals and weave files live only in `atlas/<slug>/graph/staging/` and are deleted at finalize (step 8). Nothing is installed for a build: the shipped extractor uses what the computer already has (AGENTS.md rule 6). Checkpoints live there too: a batch is done when its `capsules-<id>.jsonl` exists, a week when its `proposals-wNN.jsonl` exists, the weave when `weave-decisions.jsonl` exists. The Python steps are cheap and simply run again.
- **B5 Writes stay in `atlas/` and `state/`.** Downloads go to the session scratchpad and are deleted at once. The instructor never reviews, approves or commits a file.
- **B6 The orchestrator stays lean.** Everything in your context is re-billed every turn. Dispatch a phase's lanes as one wave, every Agent call in a single message, at most 12 per wave; check a wave with one batched shell command; confirm finished work by listing and counting (`ls`, `wc -l`, `grep -c`), never by reading it back.

## Steps

### 1. Preflight

1. Role gate (B1). With `--teaching-note`, go to step 7 now (it needs no Canvas); no atlas on this machine means there is no map to attach a note to yet, so offer the build instead.
2. Connection check. Reading a whole course needs the instructor's access key, so check for it first: `python3 .eduard/tools/token_store.py status`. `"stored": false`: "Building the curriculum map needs a secure access key for your Canvas, which isn't set up on this computer yet. Let's do that first." and `/course-init`, whose step 6 walks them through it; stop. Otherwise run the auth check below. `"connected": false`: "Your Canvas connection needs a quick refresh first" and `/course-init`; stop.
   ```
   python3 .eduard/tools/connect.py whoami
   ```
3. **Slug.** An existing atlas keeps its slug (the `- atlas folder:` line in `state/status.md`, else the single folder under `atlas/`). A first build slugs the course code without year or term (`foundations-of-medicine`, never `fall-2026-foundations`), so it stays the same every offering. A slug is lowercase letters, digits and hyphens, starting with a letter or digit (no `_`, no spaces); `crawl.py`, `publish.py` and every student's fetch accept nothing else.
4. **Source** (one plain question): "Which course should I learn from: last year's complete offering (the usual choice), or this year's course, if everything is already posted?" For last year's, list the instructor's courses by name and dates (`python3 .eduard/tools/connect.py courses` and `... courses completed`, since last year's enrollment has usually ended) and let them pick; the id is yours to track. Conservative default: unsure whether this year's is fully posted means last year's. Record in `atlas/<slug>/manifest.json` (create it with just these keys, or edit only these): `source_course_id`, `source_run` (the source offering's year, `"2025"`), `source_kind` (`"prior"` for last year's, `"staged"` for this year's). `weave.py render` keeps keys it does not own. If the instructor picks last year's and it is the connected course (`course_id` in `state/auth.json`), the course connection points at last year's, where this year's students will not look: say so in one plain line ("You're connected to last year's course; students will look for the map in this year's, so let's connect to that one first."), remove `course_id` and `course_name` from `state/auth.json` (Read, edit, Write back, every other field kept), run `/course-init` (it asks which course is this year's), then continue here with last year's as the source. If this year's course is not in Canvas yet, build anyway; `/atlas-publish` will not post into the course the map was learned from.
5. **Cost note.** If this session runs on an Opus-class model, say once: "The build works the same either way, but it costs noticeably less if you switch this conversation to Sonnet first, in the model menu. The parts that need careful judgment run separately." Continue with whatever they choose.
6. `mkdir -p atlas/<slug>/graph/staging atlas/<slug>/weeks`. A full rebuild over an existing map (the instructor chose it) also clears the old week files: `rm -f atlas/<slug>/weeks/*.md`; `TEACHING.md` stays. Leftover staging from an interrupted build: resume at the first missing checkpoint (B4).

### 2. Crawl and extract (hard gate)

One line: "Reading the course's shape and collecting its materials. This takes a few minutes." Then:

```bash
python3 .eduard/tools/crawl.py --slug <slug> --source-run <source_run> --course <source_course_id>
```

The crawl needs nothing installed. On a computer with no PDF reader, no PDF text is staged (`extract-report.json` says `not_readable`, reason "no PDF reader on this computer"), and the resource-summarizer (step 3) fetches each PDF transiently through `read_source.py --from-map` and looks at its pages with the file reader instead: slower, still correct.

`crawl.py` writes `graph/structure.jsonl` and, in staging, the extracted text, `extract-report.json`, the templated `shells-wNN.md` and the `batch-<id>.txt` work orders; it is resumable, so a rerun skips what exists. Its stdout is the scope summary (counts, weeks, unreadable items). From it, ask and **stop until the instructor says yes**:

> "I've found <N> materials across <W> weeks of <course name>. <U> of them, such as videos, I can list but not read. Reading and mapping the rest takes a while; keep this window open and I'll check in as I go. Shall I start?"

On no: "No problem. Whenever you're ready, say build the curriculum map and I'll carry on from here."

### 3. Read

`resource-summarizer`, one per `graph/staging/batch-<id>.txt`, `model: "haiku"`, in waves (B6). Prompt: the slug, the batch file, "read docs/canvas-playbook.md first". Each return must carry `self_check: "pass"` and a Haiku-family `model` (B3). Then spot-check two or three capsules from across the wave in one command:

```bash
tail -q -n 1 atlas/<slug>/graph/staging/capsules-<id>.jsonl ... | head -n 3 | cut -c 1-700
```

Look for a detail only the source could give, an honest `fetch_status`, no names or emails, keys copied verbatim. A failing batch: delete its capsule file and re-dispatch it once with the failure named. One line per wave: "Reading the materials: <done> of <total> so far."

### 4. Describe

`week-describer`, one per week in the scope summary's `weeks.items_per_week`, `model: "sonnet"`, in waves. Prompt: the slug, the week number, "your items are the `graph/structure.jsonl` item rows with this week; capsules are in `graph/staging/capsules-*.jsonl`, found by key; merge `graph/staging/shells-wNN.md`". Each return must carry a Sonnet-family `model`; keep `low_confidence` for the report. Count check: `ls atlas/<slug>/graph/staging/proposals-w*.jsonl | wc -l` equals the weeks dispatched. One line: "Describing each week of the course."

### 5. Weave

1. `python3 .eduard/tools/weave.py consolidate --atlas atlas/<slug>`. Its JSON gives `worksheet_rows` and `shards`.
2. `concept-weaver`, `model: "opus"`, once. `shards` empty: one dispatch writing `weave-decisions.jsonl`. `shards` non-empty (over 600 rows): one dispatch per shard in one message, each given its `from` and `to` keys and writing `weave-decisions-<n>.jsonl`; then `cat atlas/<slug>/graph/staging/weave-decisions-*.jsonl > atlas/<slug>/graph/staging/weave-decisions.jsonl`.
3. `python3 .eduard/tools/weave.py apply --atlas atlas/<slug>`. It writes the concepts and links, rewrites the week files' `teaches` and `assumes` through the merges, and reports `cycles`, `dangling` and `clean`.
4. `clean` false: one more `concept-weaver` dispatch, `model: "opus"`, in repair mode with only `cycles` and `dangling`; it writes `atlas/<slug>/graph/staging/weave-repairs.jsonl`, which `apply` reads beside the decisions, so nothing is appended to `weave-decisions.jsonl`; `apply` again. Still not clean: no third dispatch. Append the repairs to `weave-repairs.jsonl` yourself: a `{"kind":"downgrade","src","rel","dst"}` line for the edge in each remaining cycle that points backwards in time (the later-introduced concept claimed as prerequisite of an earlier one), copied from the cycle's `edges`, and a `{"kind":"drop","key"}` line for each remaining dangling `key`, then `apply` once more.

One line: "Connecting the ideas across weeks."

### 6. Check

`python3 .eduard/tools/check.py --atlas atlas/<slug>`: exit 0 clean; exit 1 prints one plain line per failure, naming its check; exit 2 is a usage error to fix, not a failure.

- **S1** dangling references in links or concepts and **S2** prerequisite cycles: back to step 5.3 and 5.4 (apply, then repairs).
- **S1** an entry whose key is not in the course skeleton, **S3** a primary resource that teaches nothing, **S4** a missing week stamp, **S5** a schema slip, **S6** a suspected verbatim run: the responsible `week-describer` once, `model: "sonnet"`, all affected weeks in one wave, each given only its week's lines. Then `consolidate` and `apply` again (the decisions stand; no new weaver dispatch) and re-check.
- **S6** on a concept definition (`graph/concepts.jsonl <key> definition`): no describer can fix it, since `apply` writes it. Append to `weave-repairs.jsonl` a copy of that concept's line from `weave-decisions.jsonl` (or `{"canonical":"<key>","merge":[],"importance":<its importance>}` when it has none) with a fresh `definition` in your own words (`apply` reads the repairs after the decisions, and a later line for the same canonical wins), then `apply` again.
- Anything still failing, or named in a describer's `unfixed`: reduce the entry yourself, with a targeted edit, to its verified facts: `key`, `type`, `role`, `week`, `track`, `what_it_is`, `key_terms`, `teaches: []`, `assumes: []`, `learning_objectives: []`, `confidence: 0.3`. Re-check.
- **S7** possible duplicate ideas are advisory: they never block and never loop.

At most three check runs. One line: "Checking that everything connects."

### 7. The teaching-note conversation

Be a new TA who wants to get this right before students arrive: warm, brief, curious, one question per message, waiting for each answer. "Skip" is a fine answer to any of them.

**Prepare, silently.** Two or three concrete observations about how the course runs that Canvas does not make obvious. On a build, from what you are about to write into MAP.md (the course record's `backbone`, container titles, title patterns counted with `grep -c`); with `--teaching-note`, from the existing MAP.md. Worked example, for an integrated course: "Sessions seem to be numbered within each discipline (Anatomy 5, Immunology 3) rather than by date." "The modules hold only practice quizzes; the teaching materials live in the files, organised by discipline." "Each consolidation exercise appears twice, once as a quiz and once in the gradebook; I'll treat those as one." With `--teaching-note` and an existing `TEACHING.md`, skip the full interview: read the note, sum it up in two or three sentences, ask "What would you like to change?", and ask only about what they name; everything else stays as it is.

**Open** (a trust moment, voice rule 5), with question 1 in the same message:

> "Before students start using this, I'd like to ask you a few quick questions, the way a new TA would before the first day. Your answers become a short note that every student's companion follows. Students can open that note in their copy, so keep it to things you'd be happy for them to see. Say skip to anything."

**Ask, in this order:**

1. "When a student asks about something the course hasn't reached yet, what should I do? My default is a sentence or two so the idea has somewhere to sit, the date it's coming, and an offer to strengthen the earlier topics it builds on. I can be stricter, just the date, or give a little more orientation: a short paragraph on what it is and why it matters, never how it works. Which feels right?"
2. "How would you like me to come across with students? Some instructors want warm and encouraging, some brisk and precise, some like a senior colleague."
3. "Is there anything you'd like me to keep coming back to? Mechanism before memorising, say, or the links between disciplines."
4. "Anything you'd like me to steer away from? Exam shortcuts before an idea has been taught, for instance, or outside resources."
5. "A few things I noticed about how the course is set up; tell me if I have them right. <the observations>. Is there anything else about how the course runs that Canvas doesn't make obvious?" A correction here also goes into MAP.md.
6. "When students ask about exams or quizzes, what would you like me to say? Which ones count, how to prepare, where the practice lives."
7. "Anything else you'd like me to know before students start asking?"

**Limits.** The note may tighten the answering guide, and may loosen only the placeholder, to question 1's orientation paragraph (G4.1); it never loosens G1 (released only), G3 (coach, never produce), G4.6 (outside knowledge never fills the gap) or G6 (never performance) (`docs/atlas-spec.md`, TEACHING.md rule 3). When an answer asks for one of those, say so once, gently, and write the nearest allowed version. Worked example. Instructor: "It's fine to just give them the consolidation answers, they're low stakes." You: "I'll always coach rather than write answers they'd hand in; that holds for every course. I can walk them through the thinking and point them to the practice, and I'll tell them the exercises are low stakes when they worry." Written under exams: "Consolidation exercises are low stakes; reassure, coach, point to the practice sets." A request to explain future topics fully becomes the orientation paragraph from question 1, offered as a question. A student named in an answer is left out of the note, with one clause saying why.

**Write** `atlas/<slug>/TEACHING.md`: frontmatter `written_at` (now, UTC, ISO 8601), `written_by_role: instructor`, `source_run` (the manifest's), then exactly the spec's seven headings in order: `## How strict about topics not yet reached`, `## Tone with students`, `## Emphasize`, `## Steer away from`, `## How this course is organised (what Canvas does not show)`, `## What to say about exams and assessments`, `## Anything else`. Each heading leads with a one-line gist (the session hook shows the first line under tone and strictness, cut at 140 characters), then a few lines in the instructor's own words, lightly tidied. A skipped question leaves its heading empty; choosing the default writes "The default: a brief placeholder and the date, then offer what it builds on." and choosing orientation writes "Orientation: a short paragraph on what it is and why it matters, never how it works; then the date and the offer." No verbatim course material over 25 words.

**Read back and confirm:**

> "Here's what I'll carry into every student conversation: <two or three plain sentences>. Does that sound right?"

On a change, edit only that heading, read back only that part, and ask again. When the instructor would rather skip the whole conversation, write no note, say the companion will use its defaults and that they can add one any time with `/atlas-build --teaching-note`, and move on.

With `--teaching-note` (no render follows): set `"teaching_note": true` in `manifest.json`, change MAP.md's teaching-note line to `Teaching note: yes (read TEACHING.md before composing).`, apply any question-5 corrections to MAP.md, then step 9. On a build, step 8.

### 8. Finalize

1. `python3 .eduard/tools/weave.py render --atlas atlas/<slug>`, while staging still exists (it counts the templated entries there): `timeline.md`, and `manifest.json` with counts, `atlas_spec_version: 2` and `teaching_note` from the file.
2. **Author MAP.md.** A finished build's MAP.md is the model (the current one, when this machine has one); the required contents are in `docs/atlas-spec.md` ("MAP.md"). Cite the answering guide by G-number. Directly under the "Built from" line, these two lines, exactly one of each pair:
   - `Teaching note: yes (read TEACHING.md before composing).` or `Teaching note: none yet (the instructor can add one with /atlas-build --teaching-note).`
   - `Source: the prior offering (its dates are that offering's; this year's come only from the live course).` or `Source: this year's course, fully staged (dates are exact; the live course still has the final word).`
   Gather facts by counting and grepping (B6); never read whole files back.
3. `rm -rf atlas/<slug>/graph/staging`: text, batches, the reading setup if any, everything.
4. **`state/status.md`**: set exactly two lines and keep every other line: `- atlas folder: <slug>` and `- curriculum map: built from the <term> offering, <W> release weeks` followed by `, version <N>` when `manifest.json` has an integer `version`, where `<term>` is `manifest.json`'s `term` (else its `source_run`), the wording `sync.py` and `atlas-fetch.py` write. Replace any existing line that starts with `- atlas folder:` or `- curriculum map:` in place; otherwise put the two lines directly under the `- course:` line (a missing file starts as `# EduARD status` and a blank line). The rest of the file belongs to `sync.py`, which every look runs and which rewrites it, so write nothing else there. Then run `python3 .eduard/tools/reconcile.py look`, so the picture of the course matches the new map at once (a first build gets its first picture here).
5. **Build report**, this table, labels as written:

| Build | Result |
|---|---|
| Learned from | <course name>, <term> |
| Materials | <described> described from their content, <templated> recorded from their details |
| Ideas connected | <concepts> ideas and <links> connections across <W> weeks |
| Couldn't read | <count and kinds, e.g. 12 videos, 7 scanned documents: listed by title only> / nothing |
| Teaching note | written and confirmed / skipped: add one any time |

Then one plain sentence. Every check clean: "Your curriculum map is ready."; entries reduced in step 6: "Your curriculum map is ready. A few materials are listed by title and type only, because I couldn't describe them reliably; students can still find them." Then one gentle observation from what the build saw, never a judgement of the teaching ("One thing that stood out: most of the teaching lives in the files, organised by discipline, so I'll guide students there rather than to the modules."). No technical postscript.

### 9. Offer to publish (hard gate)

Ask no question of your own here: the offer is `/atlas-publish`'s one consent question, so the instructor answers once. Say one lead-in sentence, then follow `.eduard/skills/atlas-publish/SKILL.md` steps 1 to 5 in full; its step 3 question, asked verbatim, is both the offer and the gate for the upload.

> "One last step, whenever you like: sharing it with your students."

After `--teaching-note`, say this lead-in instead: "Your note is saved; students' companions start following it once the updated map is shared with them." The post goes to the connected course in `state/auth.json`, whichever course the map was built from. Anything but a clear yes: `/atlas-publish` step 3 posts nothing and says how to ask later. Stop.

### 10. Scoped re-run (update)

For materials added or changed in the same source course since the last build; a different source course is a full build.

1. Step 1's checks; the source and slug come from `manifest.json`. A new `source_run` label (`"2026-w5-update"`). A version-1 atlas (`atlas_spec_version` 1 or absent) is upgraded first: `python3 .eduard/tools/weave.py migrate --atlas atlas/<slug>`.
2. Run step 2's commands with the new label. Replacing the old skeleton, the crawl writes `graph/staging/structure-diff.json` (`added`, `removed`, `changed` keys) and puts their counts in the summary's `diff_vs_previous`. Ask step 2's question with those counts ("<A> new and <C> changed materials since the last build"); nothing changed means say so and stop, deleting staging.
3. Keep only the added and changed keys that the crawl's own work orders list, since the crawl batches only materials a reader may open (never templated, never-released or locate-only items, whose entries come from `shells-wNN.md`): `cat atlas/<slug>/graph/staging/batch-*.txt | sort > atlas/<slug>/graph/staging/readable.txt`, then remove the work orders (`rm atlas/<slug>/graph/staging/batch-*.txt`) and write the added and changed keys found in `readable.txt` to `graph/staging/batch-update-<n>.txt` (about 20 keys each; one large file is a batch of its own). Run step 3 on those.
4. Step 4 only for the weeks holding added, changed or removed keys, each dispatch naming its keys by kind (the describer's update mode rewrites only those entries).
5. Carry the existing graph into the weave, then steps 5 and 6 as in a build: `cat atlas/<slug>/graph/concepts.jsonl atlas/<slug>/graph/links.jsonl > atlas/<slug>/graph/staging/proposals-w-carried.jsonl` (`consolidate` reads every `proposals-w*.jsonl`; without this file it would rebuild the concepts from the changed weeks alone). Dangling links from removed materials are expected and already left out; they do not count against `clean`.
6. Step 7 only if the instructor wants it (one line: "Anything you'd like to change in how I talk with students?"; default: keep the note). Then step 8 (MAP.md edited for what changed, not rewritten) and step 9.

## Failure modes

- The instructor's access does not cover the source course: show what it does cover, pick again.
- `crawl.py` exit 1: Canvas refused or could not be reached; its stderr line says which (an expired connection names `/course-init`), and rerunning resumes. Exit 2 naming another run's crawl: staging holds an unfinished build of a different source; ask whether to finish that one or start over (`rm -rf atlas/<slug>/graph/staging`).
- Extraction failures in `extract-report.json`: those items get metadata-only capsules and appear under "Couldn't read".
- Canvas rate limits (HTTP 429, or 403 Rate Limit Exceeded): drop reader waves from 12 lanes to 6, then 3.
- A malformed agent return: re-dispatch once with the expected shape quoted; a second failure reduces that batch's or week's items to their verified facts, named in the report.
- A killed run (usage limits, interruption): finished work stands; resume at the first missing checkpoint (B4), never re-running completed batches, and verify by listing and counting.
- The connection expires mid-build: `/course-init`, then resume.
