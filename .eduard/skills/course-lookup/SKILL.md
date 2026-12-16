---
name: course-lookup
description: "Answer a student's recall and logistics questions about the course: when something is due or happening, where a material lives, what a session covered, what's posted this week, what to read before a session. Fast answers from the curriculum map and the current-course snapshot, with live links. Use for when/where/what-was-covered/due-date/schedule/find-the-file questions, and as the default route when a course question doesn't clearly fit /course-explain or /study-coach."
---

# Course Lookup: recall and logistics

The student wants a fact: a date, a place, a material, what a session covered. Answer it fast, from the curriculum map and this year's picture of the course, with the real Canvas link; the link is usually the point. Rules G1 to G8 and procedures R1 to R7: `docs/answering-guide.md`. Voice: `docs/voice.md`.

## Non-negotiables

1. **This year's dates only.** Dates, due dates and release state come from the matcher or `state/snapshot/current.jsonl`, never from the curriculum map (its weeks and dates are the source offering's) and never from memory.
2. **Links from rows, shown in the Canvas window (R6).**
3. **No reader for a date, a place or a due date.** Readers go out only under step 5's rule.

## Procedure

1. **Resolve (R1).** The first step is the matcher output the hook already delivered: in the context, or `state/reconcile/match.json`, read whole with the file reader. When the hook says a look is due, run `python3 .eduard/tools/reconcile.py look` first, then `python3 .eduard/tools/resolve.py "<question>"`. The matcher's output is read whole and never piped, filtered or redirected. `turn: read_first` → R1's read-first step before anything else (readers together, then the matcher again with `--attach`); with `read_first` empty, answer now from the map and the released sources; `deferred`, `read_after` and `read_ahead` are read only after the answer, in the background (R1 steps 4 and 5).
2. **Teaching note (R2).** How the course is organised and what it says about exams matter most here.
3. **Find it.** Read `atlas/<slug>/MAP.md` once per session; its recipes and course-specific traps (assessments listed twice, answer keys, locate-only documents) bind. Lists, days and weeks come straight from `state/snapshot/current.jsonl`, and "this week" is the matcher's `look.this_week`.
   - **Due** ("what's due this week", "due in week N"): the assignment and quiz rows whose `week_due` is that week (`grep '"week_due":N,' state/snapshot/current.jsonl`), in `due_at` order, one line per title. Never by `week_current`, which on a graded item is the week it opened.
   - **Sessions** (a day, or "what do we cover in week N"): `calendar_event` rows, dated by `released_at` (the event's start). A week's sessions are the ones whose `week_current` is that week.
   - **Posted** ("what went up this week"): pages and files by `week_current`, the week an item opens this year. An item with no date yet has none.
   - Every timestamp is UTC: say it in local time (G5). When the offering's start is unknown (`this_week` and `week_due` null), "this week" means the next seven days by `due_at` or `released_at`.
4. **Release state (R3)**, with lookup's own cases:
   - **A due date** ("when is the Unit 14 readiness quiz due", "when does the quiz close"): the matching `graded` row, whatever `sources` says about the session's materials (G3.6). The answer is its `due_local`. A quiz and an assignment sharing a title are one item, already merged.

     | The row's `state` | Say |
     |---|---|
     | `released` | the date and the `url` |
     | `unreleased` | the date, and when it opens (`unlock_at`) if known |
     | `unlisted` | G4.7's clause, no date |

     Whatever its state, `days_left` below zero means it is past: say when it was due, and that it has closed when `closed` is true ("that one was due Monday the 14th at 7:55 in the morning and has closed"), never that it is coming. No `graded` row fits → the quiz and assignment rows in the snapshot, by title (step 3); never the map's dates.
   - **A material or topic not open yet** ("when does the reading go up"): a `sources.unreleased` row answers with its `opens_say`; a `held` concept with its `date.say` when it carries `date`. Neither → say there is nothing open on it in the course right now, with no week and no promise that it is coming. A pure "when is X" stops there; a question about the content gets `/course-explain`'s G4 turn, the concept's `primer` included.
   - **Newly posted, not read yet**: each `deferred` row the answer touches gets one clause, its title and link; its readers go out after the reply (R1 step 5).
   - **No picture (G7.3)**: G7.3's answer, with no week or date from the curriculum map.
5. **Answer** in a few plain sentences: the fact in the first line, then where it lives, then stop (G8). Released rows are answered from their description, linked. Open the primary material (R6): for one session or material, that material; for a day or a week, the first session's `calendar_event` row. A list question ("what's due this week") gets a short table with links, from the snapshot only.

   **Read only when the description is not enough (R4),** and only for "what did <session> cover", "what should I read before <session>" and "what's in <material>": when a released row the answer rests on has `thin: true`. Read those rows and answer from the extracts, still linking each material. A question about how the material's ideas work, not what it contains, belongs to `/course-explain`.
6. **Courtesy (G3.6).** A `due_soon` item the answer has not already covered earns its one clause. When the question itself asked when a quiz or assessment is due and it has not closed, the clause may instead be one offer, once per conversation and declinable: "Want a few practice questions on what it covers?" A yes is `/study-coach` scoped to that assessment's sessions (its non-negotiable 2: built from the teaching materials, never the assessment).
7. **Notebook (R5)**: nothing to call; the after-reply recorder writes the journal line and `seen`.

## Craft

- **Nicknames.** "The stats lecture" may be an alias or a session title: re-run the matcher with `--concept` or `--session`, or grep names and aliases in `graph/concepts.jsonl`, before saying something doesn't exist.
- **"What did I miss Tuesday?"** That day's `calendar_event` rows, then each session's released materials, linked.
- **A whole week** ("what do we cover in week 6"): this year's calendar events for that week, grouped by day, every session named, each in a sentence or two from its map entry.
- **A work product in a lookup's clothes** ("write up what I missed for my assignment"): the sessions and their materials, linked, since that half is the lookup, then one plain line that the writing is theirs and what to do first (G3.1, G3.2). When the piece needs what the materials say and how they connect (a reflection, an essay, a discussion post), that thinking half is `/course-explain`'s: carry on from its step 2 on this matcher output, where its step 6 shapes the reply and its step 8 replaces step 7 here.
