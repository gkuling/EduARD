# How EduARD works

For educational researchers, maintainers, and anyone who wants to know what happens between a student's question and the answer. This file explains the design and how the pieces are coordinated; the rules the companion follows while it runs live in the files linked where they apply.

## The problem: one bot per subject

Many schools now give students a course chatbot built as a custom assistant: a general language model with written instructions and a set of uploaded course files it searches when answering. Three problems recur.

1. **The knowledge base is small.** One assistant holds a limited set of files, too few for a whole course.
2. **It is not connected to the learning management system.** It searches a separate copy of the files, which staff upload by hand after posting them to Canvas, and it does not know what the course has released or when each topic is taught.
3. **The workaround is many bots.** One per subject or task. Students must pick the right bot, and a question that spans subjects falls between bots.

These matter for learning. A student who picks the wrong bot gets no help at the moment of asking, and the questions that connect one subject to another are the ones no single bot can answer. In an *interleaved* course, where topics from different disciplines alternate week by week, those questions are common.

## The design: one companion on an agentic harness

EduARD is one assistant for the whole course, built on an **agentic harness** (Claude Code, or OpenAI's Codex): a program in which a language model works through a task in many steps, reading files, running tools and handing parts of the work to helper agents, all under written instructions. That gives three things a custom assistant lacks:

- **No fixed upload.** The harness reads course files from Canvas when a question needs them, with the person's own access, so staff upload nothing twice.
- **The course as released.** It works from what the course has released, as it is released, and knows what is still to come.
- **Teaching set out in advance.** Because the assistant follows written instructions, how it should teach can be written down: for each kind of request, the companion is told how a good tutor would respond (`docs/answering-guide.md`).

At the centre is the **curriculum map**: a graph of the topics the course teaches, when each is taught, which materials teach it, and how the topics connect. It is built once, before the term, from a complete offering of the course. As the weeks pass, each person's copy lines every newly released file up with the map (at once by script when it matches last year's, by reading it once when it is new or changed), so the companion knows what has been covered and what is still to come. When a student asks a question, the map finds the files and pages that answer it, the companion reads them, and it answers from them.

![A student question goes to the topic matcher, fed by the curriculum map and this year's links, then to a skill, fed by released materials read live from Canvas. The skill's work splits into the answer to the student and background tasks that link newly released files to the map and record topics in the notebook.](figures/answer-path.svg)

*How a question is answered. The matcher finds the topics and materials the question touches and which are released; a skill answers at once, and background tasks link other newly released files to the map and record the conversation's topics in the student's notebook.*

## The pieces and how they are coordinated

The product is a folder of plain files, in four layers: hooks that run on every turn, a student side that every copy uses, an instructor side that only an instructor's copy runs, and Canvas between them, through which the curriculum map passes from one side to the other (the figure below). Everything real lives once in `.eduard/`; `scripts/sync_platforms.py` writes the thin copies Claude Code and Codex look for ("Claude Code and Codex", below).

| Kind | What it is | Where |
|---|---|---|
| Instructions | The hard rules and the routing every turn needs | `AGENTS.md` (Codex reads it; `CLAUDE.md` imports it) |
| Skills | Written procedures the harness loads when a request fits: four that answer students, two for both roles, three for instructors | `.eduard/skills/` |
| Helper agents | Narrow sub-assistants a skill dispatches, each with its own tool list and a model tier pinned at every dispatch (haiku, sonnet, opus) | `.eduard/agents/` |
| Hooks | Scripts the harness runs by itself, so the steps that must never be skipped do not depend on the model remembering them | `.eduard/hooks/` |
| Tools | Small Python files (standard library only) that do every deterministic step; run by the assistant, never by a person | `.eduard/tools/` |
| The atlas | The curriculum map and the instructor's teaching note, distributed through Canvas, never through git | `atlas/<slug>/` |
| Per-person state | The picture of what is released, this copy's links for this year's files, the notebook, an instructor's analyses | `state/`, `notebook/`, `insights/` |

![The hooks run on every turn above two columns. The student side has six skills, its helper agents (source-reader, item-describer, the practice roundtable), its tools and the student's copy. The instructor side has three skills, the three map-building agents and their tools. Canvas passes the posted map from the instructor side to the student's copy.](figures/coordination.svg)

*How the parts are coordinated. Hooks run on every turn and pass the matcher's result to whichever skill answers; each skill calls its tools and dispatches its helper agents, pinning the model size for each. The instructor side builds the map and posts it to Canvas, where every student's copy picks it up.*


Three principles run through it:

- **Tools over prose.** Where a decision can be computed, a tool computes it and prints the result: whether a look at Canvas is due (`reconcile.py check`), which topics a question touches and whether each is released (`resolve.py`), which files must be read before answering, and the date a student may be told. Models do only what needs reading or judgement.
- **Hooks for what must not be skipped.** The session hook runs the check on every message and, when no look is due, the matcher; the after-reply hook records a student's notebook and, under Claude Code, sends a reply back once if it was written before a must-read file was read; the before-reader hook (Claude Code only) refuses a reader that would make the student wait for a file the answer does not need.
- **One way in to Canvas.** Every read goes through `canvas_http.py`, GET only by construction; the one sanctioned write (the map post) is built in `publish.py` alone. Every read of a course material goes through `read_source.py`, which refuses anything not released.

## Building the curriculum map

Courses repeat from year to year. Before the term, an instructor runs `/atlas-build` over a complete offering of the course in Canvas: last year's in the usual case, or this year's if every material is already in place. The build turns the course text into a graph in three passes of language models, in the manner of LLM-built knowledge graphs (Edge et al., 2024; Pan et al., 2024), with scripts before and after:

```mermaid
flowchart TB
    SRC[("Canvas: a complete offering<br/>last year's, or this year's if staged")]
    CR["crawl.py + extract.py<br/>course skeleton, text, work batches<br/>no model"]
    RS["resource-summarizer · haiku<br/>a factual capsule per material"]
    WD["week-describer · sonnet<br/>per week: entries, topics taught,<br/>proposed links"]
    WV["weave.py + concept-weaver · opus<br/>one graph: merges, names, importance,<br/>prerequisites"]
    CK{"check.py<br/>no dangling links, no cycles,<br/>schema, 25-word rule"}
    TN["teaching-note conversation<br/>with the instructor"]
    PUB["atlas-publish: publish.py<br/>numbered zip + one course page"]
    CUR[("Canvas: this year's course")]
    STU["each copy's course-init<br/>atlas-fetch.py, checksum verified"]

    SRC --> CR --> RS --> WD --> WV --> CK
    CK -->|"cycles, dangling links: repairs"| WV
    CK -->|"entry failures: that week again"| WD
    CK -->|"clean"| TN --> PUB --> CUR --> STU
```

1. **Crawl** (`crawl.py`): the course's skeleton (every page, file, assignment, quiz and calendar event, with its release date), and the text of every material a script can extract. Time is the spine: the unit of description is the release week, whatever the course's own folders look like (`docs/atlas-spec.md`).
2. **Read** (`resource-summarizer`, a small model): one short factual capsule per material.
3. **Describe** (`week-describer`, a mid-sized model, one per week): the week's entries, the topics each material teaches and assumes, and proposed links.
4. **Weave** (`concept-weaver`, a large model, once): merges the weeks into one graph of topics, with links from each topic to the materials that teach it and to the topics it builds on. It returns decisions only; `weave.py` applies them.
5. **Check** (`check.py`): no circular prerequisites, no links to missing items, a valid schema, no quoted run over 25 words. Failures go back to the responsible step once.
6. **Teaching note.** The companion asks the instructor a few questions, the way a new teaching assistant would before the first day: how strict to be about topics not yet reached, what tone to take, what to emphasise or steer away from, what to say about exams. The answers become `TEACHING.md`, which every student's companion follows.
7. **Post** (`/atlas-publish`, after the instructor's yes): one checksummed zip in the course's Files and one course page that points to it, the only thing EduARD ever writes to Canvas (`docs/packaging.md`).

The result is a curriculum map in the sense of medical education (Harden, 2001): what is taught, when, and how the parts relate. It only needs to be good enough for navigation and connections; the real content stays on Canvas and is read live per question. The map's own weeks and dates belong to the offering it was built from and are never told to a student as this year's.

## Keeping pace with the term

A posted map is never changed by a copy. Instead each copy keeps its own record of how this year's course lines up with the map, under `state/reconcile/`.

**The look.** At the start of each session, and when the last attempt is more than six hours old, the session hook says a look at Canvas is due; the assistant runs `reconcile.py look`, which lists what this person can see in this year's course (`sync.py`, titles, dates and release states only). The hook decides when; the look itself runs outside the hook, so a slow Canvas can never lose the turn.

**Linking this year's files to the map.** Each item of this year's listing gets a verdict, kept in a ledger and never redone unless the item changes on Canvas:

```mermaid
flowchart LR
    L["the look: sync.py<br/>this year's listing,<br/>as this person sees it"] --> ST["reconcile.py settle<br/>script, whole course, milliseconds"]
    ST -->|"same · renamed · moved"| KEEP["keeps last year's topic links<br/>with this year's id, session and date"]
    ST -->|"new video, audio, archive<br/>or locate-only document"| TITLE["listed by title and session,<br/>never read"]
    ST -->|"new or changed page or file"| UND["undecided:<br/>waits for a reader"]
    UND -->|"a question touches it,<br/>or it is posted for this week or next"| ID["item-describer<br/>reads it once, links it to topics"]
    ID --> ADD[("state/reconcile/<br/>this copy's additions")]
```

A file that matches one from last year (the same, renamed or moved) is linked at once by a script. A new or changed page or file is read once by a helper agent, which records the topics it teaches. Each student's copy reads for itself; descriptions are never shared between students, and nothing a copy reads changes the posted map.

**Topic states.** With those links, every topic on the map is, for this person at this moment:

| State | Meaning | What the student gets |
|---|---|---|
| `released` | a released material of this year teaches it | the answer, from that material, with a link |
| `held` | no released material of this year teaches it | a short placeholder, the date only when this year's Canvas gives one, and an offer to review what it builds on (G4) |
| `unread` | only newly posted material, not read yet, may teach it | an answer from what the map says, labelled as such, with the material named as not read yet; read straight after (G1, R1) |
| `unlisted` | the course hides the list that would show it | the rest of the answer, and one clause that it may already be open in the course's Modules (G4.7) |

A question whose topics are partly released gets the released part in full and the placeholder shape for the rest (`part_held`, G4.5). "Dropped this year" and "not released yet" look the same to a student account, so the companion claims neither.

## Finding the answer: the matcher

`resolve.py` is a lexical retriever with no model call and no network. It turns the question's words into topics: each word is stemmed, stop words and the wrapper of a study request ("quiz me on", "week 5") are dropped, and the rest are scored against each topic's name and aliases (weighted twice) and definition, weighting rare words more (an inverse-document-frequency score in the spirit of BM25; Robertson and Zaragoza, 2009). The week files' key terms, objectives and descriptions are indexed too, since they use the course's own vocabulary. Every topic within half of the best score is kept (`FLOOR`); there is no fixed count. It then follows the map's links from those topics to the materials that teach them and, for a topic not open yet, to the released topics it builds on.

Its output, one JSON object, carries everything the answer needs before a model token is spent: the topics and their states, the released materials to read (each with the reader tier it needs: haiku for text, sonnet for an image, none for a video or an outside link), what is listed but still closed and when it opens, the prerequisites of a held topic, due dates on the matched sessions, the student's notebook shading for each topic, and the turn's shape (`no_picture`, `read_first`, `held`, `part_held`, `released`). Word matching can miss a paraphrase, so the skills re-run it once with `--concept` or `--session` when the topics plainly miss the question. Its full output is described at the top of `resolve.py`.

## Answer first, read after

The matcher also sorts the new or changed files a question touches by whether reading them can change the answer:

| List | What it holds | When it is read |
|---|---|---|
| `read_first` | may be the only released source of a matched topic (without it the topic would read as held), and the reading fits a one-minute budget | before the answer, all together |
| `deferred` | the same kind, over the budget | after the answer; a two- or three-sentence follow-up only if it changes it |
| `read_after` | adds to a topic that already has a released, described source | after the answer, silently |
| `read_ahead` | posted for this week or next, found by the look | in the background, never waited for |

The budget comes from this copy's own measured read times (a conservative default until three reads of a kind are timed), and a three-minute hard cap moves anything still unread to `deferred`, so a slow reader never holds the answer. One question, start to finish:

```mermaid
sequenceDiagram
    autonumber
    actor S as Student
    participant SC as session-context.py
    participant M as resolve.py
    participant K as Answering skill
    participant ID as item-describer
    participant RS as source-reader or direct read
    participant BR as before-reader.py
    participant AR as after-reply.py
    participant C as Canvas

    S->>SC: a message
    SC->>SC: for a student, record the previous question if missed<br/>attach finished background reads<br/>is a look due?
    alt look due
        SC-->>K: run the look, then the matcher
        K->>C: reconcile.py look (titles, dates, release states)
        K->>M: resolve.py with the question
    else no look due
        SC->>M: resolve.py with the message
        M-->>K: matcher output, read whole
    end
    opt turn is read_first
        K->>ID: one per read_first row, in one message
        ID->>C: read_source.py, released only
        K->>M: resolve.py --attach, then match again
    end
    K->>RS: read the released sources that carry the answer
    RS->>C: GET as the student
    K-->>S: the answer in the first lines, with links
    Note over BR: a foreground reader for a read-after file<br/>before the reply is refused (Claude Code)
    K->>ID: deferred, read_after, read_ahead, in the background
    AR->>AR: send back once if read_first was skipped (Claude Code only)<br/>stamp the reply, record a student's notebook
    K-->>S: a short follow-up only if a deferred read changes the answer
```

Each question goes to one of four skills: `/course-lookup` (dates, places, what a session covered), `/course-explain` (understanding, topics still ahead, and the thinking half of any request for work to hand in), `/study-coach` (practice and study strategy; practice questions go through a three-agent roundtable that writes, checks every item against the materials, and applies learning science) or `/course-notebook` (what the companion has noticed about the student, and their corrections). The student never needs to name one; routing is in `AGENTS.md`.

## The answering guide's teaching rules

Every answer follows one guide, `docs/answering-guide.md`. Its rules, and the teaching research they follow:

| Rule | In the guide | Grounded in |
|---|---|---|
| Use only released materials; never teach a topic ahead of the course, from any source | G1, G4.6 | |
| Answer from those materials; general knowledge only as one short, labelled aside | G2 | |
| Coach rather than produce graded work: answer recall, definitions and mechanisms directly, guide the student through higher-order questions | G3, G3.4 | when to give and when to withhold help (Koedinger and Aleven, 2007); scaffolding (Wood, Bruner and Ross, 1976) |
| End on one engaging question or offer, never a recap; a higher-order question is handed back as a question the student can answer from what was just shown | G8, G3.4, G4.4 | active engagement (Chi and Wylie, 2014) |
| Real feedback on every practice answer: what is right, what is missing, where to look | G4.4, `/study-coach` | feedback (Hattie and Timperley, 2007) |
| For a topic not open yet: a short placeholder, the date only when this year's Canvas gives one (never "coming later" without one), and an offer to review what it builds on | G4 | |
| The answer in the first lines; the question sets the length | G8 | cognitive load (Sweller, 1988) |
| Never grades, scores or submissions, the student's own included | G6 | |
| Remember quietly, and let the student correct the record at once | G7, `docs/notebook.md` | |

The instructor's teaching note can make these stricter, or widen the placeholder to a short orientation; it never relaxes them.

## Claude Code and Codex, macOS and Windows

The same folder runs in Claude Code or Codex, on macOS or Windows. Everything real lives once in `.eduard/`; each program discovers skills, agents and hooks in its own folders, so `scripts/sync_platforms.py` writes thin copies there (`.claude/`, `.agents/`, `.codex/`). A maintainer edits `.eduard/`, runs `python3 scripts/sync_platforms.py`, and checks with `--check` before committing; a generated file is never edited by hand. What differs at runtime is in `docs/codex.md` and `docs/windows.md`, which the assistant reads once per session where they apply.

### Known gaps

Unverified as of December 2026:

- Codex cannot narrow one agent's tools, so each Codex agent file states its limits as rules the model keeps.
- The before-reader hook is registered for Claude Code only; under Codex, answer-first is an instruction alone. The after-reply hook runs under Codex but its send-back is switched off there, since Codex's handling of it is unchecked.
- Starting the sign-in window from inside Codex's sandbox may need the person's approval.
- Windows has no built-in PDF text engine, so PDFs go to the model's file reader, which is slower; building the map on Windows takes noticeably longer.
- The Codex model ids for each tier are set in `CODEX_MODELS` in `scripts/sync_platforms.py`.

## Words used here

- **Course companion**, or **companion**: the product as a person experiences it, and the word used in everything a user reads. **EduARD** is the project's name.
- **Curriculum map**: the graph of topics, connections and timing. Always this phrase in anything a user reads.
- **Atlas**: the folder that holds the curriculum map, the material descriptions and the teaching note; distributed through Canvas, never through git.
- **Teaching note**: the instructor's "how this course wants to be taught" file inside the atlas.
- **The look**: a check of what this person can see in this year's Canvas course.
- **Notebook**: a student's private record, in their own copy, of what they have asked and practised and how solid each topic looks.
- **Your copy**: the downloaded folder on one person's computer, with their connection, their notebook or their analyses.

## Where to read more

| Question | File |
|---|---|
| The hard rules and how a question is routed | `AGENTS.md` |
| The rules every answer follows | `docs/answering-guide.md` |
| Privacy and security, risk by risk | `docs/privacy.md` |
| Signing in to Canvas and the instructor's access key | `docs/auth.md`, `docs/canvas-playbook.md` |
| The curriculum map's file format | `docs/atlas-spec.md` |
| Posting and fetching the map | `docs/packaging.md` |
| The notebook | `docs/notebook.md` |
| How the companion talks | `docs/voice.md` |

Design decisions and change records from earlier versions are in the git history.

## References

- Chi, M. T. H., and Wylie, R. (2014). The ICAP framework: linking cognitive engagement to active learning outcomes. *Educational Psychologist.*
- Edge, D., et al. (2024). From local to global: a graph RAG approach to query-focused summarization. arXiv:2404.16130.
- Harden, R. M. (2001). AMEE Guide No. 21: Curriculum mapping. *Medical Teacher* 23(2).
- Hattie, J., and Timperley, H. (2007). The power of feedback. *Review of Educational Research.*
- Koedinger, K. R., and Aleven, V. (2007). Exploring the assistance dilemma in experiments with cognitive tutors. *Educational Psychology Review.*
- Pan, S., et al. (2024). Unifying large language models and knowledge graphs: a roadmap. *IEEE TKDE* 36(7).
- Robertson, S., and Zaragoza, H. (2009). The probabilistic relevance framework: BM25 and beyond. *Foundations and Trends in Information Retrieval.*
- Sweller, J. (1988). Cognitive load during problem solving: effects on learning. *Cognitive Science.*
- Wood, D., Bruner, J. S., and Ross, G. (1976). The role of tutoring in problem solving. *Journal of Child Psychology and Psychiatry.*
