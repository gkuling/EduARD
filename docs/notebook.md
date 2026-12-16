# The notebook: a student's private memory

The notebook is how the companion remembers one student: what they have asked, what practice they have done and how it went, and how solid each concept in the curriculum map looks for them (a shading of the map: seen, shaky, solid). It lives in the student's own copy of the folder and nowhere else. This document is the format and the rules; `.eduard/tools/notebook.py` implements them, and the answering skills follow `docs/answering-guide.md` G7.2 when they use it.

## Layout

```
notebook/                      # gitignored, chmod 700, created by notebook.py init (run in /course-init)
├── journal.md                 # append-only session log, newest at the bottom
├── understanding.jsonl        # one line per concept the student has touched
└── practice/
    └── YYYY-MM-DD-<slug>.md   # one practice set, outcomes filled in as the student works
```

**Who reads and writes it.** Only `notebook.py` writes. The journal line and the `seen` marks for an ordinary question are written by its `record-turn` command, which the after-reply hook (`.eduard/hooks/after-reply.py`) runs after each reply to a student, from the matcher's last run on the message (`state/reconcile/turn.json`), once; the session hook runs it too before the next message, in case a reply was missed. No model call decides them. The model still writes `note` and `correct`, which need judgement. Two tools read it directly and never write: the session hook (`.eduard/hooks/session-context.py`, counts and the shaky names for its one line) and the matcher (`notebook` on concepts and prerequisites). No skill edits these files by hand, and none reads them by hand except `/course-notebook` when the student asks to see everything: skills read through `summary`, `concepts`, `practice list`, `practice recent-stems` and `practice show`. Any writing subcommand creates the notebook if it is missing, so recording never fails because setup was skipped.

**How it is used.** Silently (G7.2): the answering skills record evidence after a turn that shows something, and never mention the notebook or where it lives unless the student asks; the only unprompted mention is the one sentence `/course-init` says when it first creates the notebook, which names no folder or file. It shapes answers: practice leans toward shaky concepts and says so, explanations start where the student is, and the prerequisite offer for a future topic can be personal ("you found A shaky last week", G4.3). `/course-notebook` shows it to the student and takes their corrections.

## understanding.jsonl

One JSON object per line, one line per concept (wrapped here for reading):

```json
{"concept": "concept:hepatic-portal-circulation", "name": "Hepatic portal circulation", "status": "shaky",
 "evidence": [{"at": "2026-09-25T14:02:00Z", "kind": "practice", "direction": "down", "note": "incorrect on practice \"Abdominal circulation\" Q3: <the item's stem>"},
              {"at": "2026-09-25T14:20:00Z", "kind": "conversation", "direction": "down", "note": "thought portal blood bypasses the liver"}],
 "updated": "2026-09-25T14:20:00Z"}
```

- `concept` is a key from the map's `concepts.jsonl`, or one this copy added (`state/reconcile/concepts.jsonl`); `name` is its name (what the student is shown, never the key). A concept that later leaves the map leaves its row here unused, harmlessly.
- `kind`: `practice` (an attempt on a saved practice item), `conversation` (something the student said or explained), `correction` (the student's own statement about where they stand).
- `direction`: `up` (their words carried the substance), `down` (a misconception or a wrong answer), `neutral` (partial, or a touch with no signal). A correction stores its stated status in its direction: `solid` as `up`, `shaky` as `down`, `seen` as `neutral`.
- `note`: one line, at most 200 characters, in plain words. No course content over 25 words, no grades or scores. `practice attempt` writes `<outcome> on practice "<topic>" Q<n>: <stem>`, cut at 200 characters.
- `status` is a cache: `notebook.py` replays the whole evidence list on every write, so the evidence is the truth.

## Status rules

Deterministic, implemented in `notebook.py`, never decided by judgement at answer time:

1. **Enters as `seen`** the first time the concept appears in a matcher result for a question the student asked, or in a set they practised. Entering adds no evidence.
2. **Two entries at least.** Every rule counts only the evidence since the most recent correction, and fires only once there are two such entries. One observation never moves the shading.
3. **`shaky`** when the two most recent entries are both `down`, or one of the last three is `down` and none of the last three is `up`.
4. **`solid`** when the two most recent entries are both `up` and none of the last three is `down`.
5. **Otherwise the status holds.** One good answer does not clear `shaky`; one slip does not undo `solid`.
6. **A correction sets the stated status at once**, and afterwards an automatic change needs two fresh entries (rule 2 restarts from the correction). Never argue with a correction.
7. **Nothing decays** with time in this release.

Worked example, one concept, in order (these statuses are what `notebook.py` computes for this sequence):

| # | What happened | Evidence | Status | Why |
|---|---|---|---|---|
| 1 | The student asks a question the concept matches | none | seen | rule 1 |
| 2 | Practice item answered incorrectly | practice, down | seen | one entry, rule 2 |
| 3 | In conversation, shows the same misconception | conversation, down | shaky | last two both down, rule 3 |
| 4 | Practice item answered correctly | practice, up | shaky | last two are down, up: nothing fires, rule 5 |
| 5 | "I actually know that, I was just tired" | correction, solid | solid | rule 6 |
| 6 | Practice item answered incorrectly | practice, down | solid | one fresh entry since the correction, rule 2 |
| 7 | Practice item partly right | practice, neutral | shaky | a down in the last three, no up, rule 3 |
| 8 | Practice item answered correctly | practice, up | shaky | an up and a down in the last three: nothing fires |
| 9 | Explains it correctly in their own words | conversation, up | solid | last two up, no down in the last three, rule 4 |

Practice outcomes map to evidence as `correct` up, `incorrect` down, `partial` neutral; a skipped item adds no evidence.

## journal.md

A header line, then one `## YYYY-MM-DD` heading per day (local date, created when the day's first line arrives) with one `- ` line per entry: the student's questions and requests, in their words (no answers), and corrections made through `/course-notebook`. Lines are free text, written as the skills pass them. Titles only; never course content beyond titles.

```
# Study journal

## 2026-09-25
- where is the reading for the iron lecture
- how does the kidney handle acid
- quiz me on renal acid handling
- Corrected at your word: Bicarbonate buffer system now counts as solid
```

## practice/YYYY-MM-DD-<slug>.md

One file per practice set, written by `notebook.py practice new` from the roundtable's output, updated by `practice attempt` as the student works, and read back by `practice show`. The date is the day the set was made; a second set with the same slug that day gets `-2`. Frontmatter carries the set; each item is a `### Q<n>` block of `- field: value` lines. Plain one-line text is written bare; lists, objects and anything that would not read back unchanged are written as JSON.

```
---
topic: Renal acid handling
concepts: ["concept:renal-acid-handling", "concept:bicarbonate-buffer-system"]
sources: ["page:renal-4-acid-base", "file:renal-4-slides-pdf"]
formats: ["mcq", "short-answer"]
created: 2026-09-27
roundtable: {"engineer": "<model id>", "content": "<model id>", "pedagogy": "<model id>"}
---

# Practice: Renal acid handling

### Q1
- format: mcq
- bloom: apply
- concepts: ["concept:renal-acid-handling"]
- stem: <the question>
- options: ["<A>", "<B>", "<C>", "<D>"]
- answer: <the keyed answer>
- why: <why, grounded in the source>
- source: {"key": "file:renal-4-slides-pdf", "pointer": "slides 14 to 18"}
- student_attempts: [{"at": "2026-09-27T14:05:00Z", "text": "<their answer>", "outcome": "incorrect"}]
- outcome: incorrect
```

- Frontmatter: `topic`, `concepts` (map keys), `sources` (resource keys the set was built from), `formats`, `created`, `roundtable` (the model id each of the three roundtable voices ran on).
- Item fields, all present on every item: `format`, `bloom`, `concepts`, `stem`, `options` (`null` except for multiple choice), `answer`, `why`, `source` (`key` and a `pointer` inside it), `student_attempts`, `outcome` (`unattempted`, `correct`, `partial` or `incorrect`).
- `why` rests on a released source read when the set was built, and stays under 25 verbatim words from it. `practice recent-stems` returns the stems that touched a concept in the last 60 days, so a new set does not repeat them.
- A set is open while any item is `unattempted`; a skip is recorded in `student_attempts` and leaves the item open. Sets can be resumed in a later session: `practice list --open` finds the open ones, and `practice show <path>` returns one set's items with their outcomes and `next_item`, the first unattempted one.
- Practice records the student's own practice, never course performance: no grades, scores or submissions are ever written here (G6).

## Privacy

The notebook is one student's data about themself, on their own machine. It is gitignored and `chmod 700`, never enters the atlas, never reaches Canvas, and is never uploaded, emailed or exported by the tool. The student can read anything in it at any time, either by opening it or by asking "what do you think I know?", and can correct it in plain words. It is shared with an instructor only if the student chooses to send it themself; instructors have no way to see it otherwise. Deleting the folder erases it; `/course-init` starts a fresh, empty one.
