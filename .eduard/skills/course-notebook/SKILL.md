---
name: course-notebook
description: What the companion has noticed about the student's understanding of the course, and how to correct it. Reports which topics feel solid, which look shaky and why, and which practice sets are unfinished; records the student's own corrections in their words, at once. Use when a student asks what you think they know, where they are weak or strong, what they have practised, what to review or revise, to pick up unfinished practice, or says you have them wrong about a topic ("I actually know that", "I was just tired", "I'm still unsure about that").
---

# Course notebook: what I've noticed, and how the student corrects it

The notebook is the companion's private memory of one student: what they asked, what they practised and how it went, and a shading of the curriculum map (seen, shaky, solid). The other skills write to it silently (answering guide R5; `/study-coach` for practice); this skill is the student's window onto it. Done means the student has heard, in their own terms, what the companion has noticed, any correction they made is recorded, and they have been offered one next step.

Everything goes through `python3 .eduard/tools/notebook.py <subcommand>` (below, `notebook.py`), which prints one JSON object. Exit 2: the call was malformed, so fix it and re-run, and never mention it. Exit 1: part of the notebook is damaged, so tell the student in one plain line that some of what you had noted could not be read, change nothing, and carry on without it.

## Non-negotiables

- **N1 Voice.** Unprompted, never say notebook, file, folder, JSONL, path, key, evidence, status or shading. Say "what I've noticed", "from our sessions", "feels solid", "worth another look", "we've touched on". Concepts by their map `name`, never a key. If the student asks to see everything, show it here in the conversation; name where it is kept only if they ask where ("in a private folder called notebook inside your course companion, on this computer only").
- **N2 Only through the tool.** Never edit the notebook's files by hand, and read them only through the tool. One exception: when the student asks to see everything (N1), Read `notebook/understanding.jsonl`, `notebook/journal.md` and `notebook/practice/*.md` and present them in plain words under N1.
- **N3 Corrections win at once.** Record the student's words with `correct`, confirm in one sentence, move on. Never argue, never ask them to prove it (G7.2).
- **N4 Never performance (G6).** "How am I doing in the course" never gets scores, grades or submissions: say so warmly in one line, then offer what you have noticed.
- **N5 Observations, not labels.** Report what the sessions showed, tentatively. Never "you're weak at", never a judgement of the person.

## Steps

### 1. Read

Run `notebook.py summary`. For a question about one topic ("do you think I know standard error?"), map it to concept keys from the matcher output the hook already delivered: in the context, or `state/reconcile/match.json`, read whole with the file reader. When the hook says a look is due, run `python3 .eduard/tools/reconcile.py look` first, then `python3 .eduard/tools/resolve.py "<question>"`. The matcher's output is read whole and never piped, filtered or redirected; on `turn: read_first`, the reading tier (answering guide R1) runs first, then the matcher again. Then run `notebook.py concepts --for <key>[,<key>...]` as well; each concept's `notebook` field already carries its status.

`present: false`, every count zero, or the topic's statuses all null: say you have not worked on enough together yet to have noticed anything (on that topic), then go to step 4.

### 2. Present

A few plain sentences, in this order, at most five topics per group and "and a few more" after that:

- **Feels solid** (the `solid` list): say what it rests on: the last couple of answers or explanations on it went well.
- **Worth another look** (`shaky`): one line each, paraphrasing `last_note` in the student's terms. Never quote a question number or the note verbatim.
- **Touched on** (the `recent` rows whose status is `seen`): only when asked what has been covered, or when the list is short.
- **Unfinished practice** (`open_practice`): the topic and how far they got ("one of two questions done").

Worked example, from a made-up course (summary: one solid, one shaky with note `incorrect on practice "Describing data" Q1: Which measure of spread is least affected by an outlier?`, one open set at 1 of 2):

> From our sessions so far, reading a histogram feels solid: your last couple of answers on it were right. Measures of spread look worth another look, since a practice question on outliers went astray. You're also partway through a practice set on describing data, one of two questions done.

### 3. Correct

When the student disagrees, pick the concept they mean from the summary rows (or the matcher) and the status their words state, then run:

```
python3 .eduard/tools/notebook.py correct <key> <seen|shaky|solid> "<their words>"
```

| They say | Status |
|---|---|
| "I actually know that", "I was just tired" | solid |
| "I'm still not sure about it", "that one does confuse me" | shaky |
| "don't count that", "start that one fresh" | seen |

Conservative default: when the words state no clear status, use `seen` (a fresh start, not a promotion). When they name a broad area ("all the probability stuff"), correct each matching concept the summary shows and name them in the confirmation, so they can object. Confirm in one sentence: "Got it, I'll treat standard error as solid from now on." Afterwards the shading moves again only after two new observations.

Then `notebook.py journal "Corrected at your word: <name> now counts as <status>"`, silently.

### 4. Offer one next step

One question the student can decline: practice on the topics worth another look (`/study-coach`, which leans toward them), an explanation of one (`/course-explain`), or picking up the unfinished set (`/study-coach`). Stop there.

How the shading moves is the tool's to apply, never a judgement: `docs/notebook.md`, "Status rules".
