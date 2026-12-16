# EduARD

A course companion that runs inside an AI coding assistant: Claude Code or Codex, on macOS or Windows. An instructor builds a curriculum map of their Canvas course and posts it to Canvas; students download this folder, run `course-init` once, and then talk to the assistant about the course. `docs/architecture.md` explains the design. The graph is always called the **curriculum map** in anything a user reads.

Codex reads this file directly, and `CLAUDE.md` imports it. Skills are written `/name` here; under Codex the same skill is `$name`.

**Running under Codex: read `docs/codex.md` now, once per session. On Windows: read `docs/windows.md` the same way.** They hold what differs there: how agents are dispatched, what the tool names mean, how the sign-in window starts, which shell commands to avoid.

## Layers
- **The product, `.eduard/`**, the one real copy: skills, agents, tools and the three hooks (`session-context.py` before each message, `after-reply.py` after each reply, `before-reader.py` before each agent dispatch, Claude Code only). How they fit together: `docs/architecture.md`. `.claude/skills/`, `.claude/agents/`, `.agents/skills/` and `.codex/agents/` are generated from it. Never edit a generated file: edit `.eduard/` and run `python3 scripts/sync_platforms.py`.
- **The atlas, `atlas/`**: the curriculum map, built by `/atlas-build`, distributed through Canvas, never committed, never changed by a copy. Each copy reconciles it with this year's Canvas in its own ledger and additions under `state/reconcile/` (`docs/architecture.md`, "Keeping pace with the term").
- **Tools, `.eduard/tools/`**: small stdlib Python files, run only by the assistant, never by a user. `resolve.py` (the matcher: question to sources), `reconcile.py` (the look, the check the hook runs, and the ledger and additions it writes), `read_source.py` (the one way any skill or agent reads a material), `notebook.py` (the one way to the notebook), `connect.py` (Canvas checks, the sign-in window, the one writer of `state/auth.json`). Every Canvas request goes through `canvas_http.py`, GET only by construction. The rest are listed in `docs/architecture.md`.
- **Live Canvas**: the corpus and the only timeline. The look (`reconcile.py look`) records what is released, when the hook says it is due or on request (`/graph-update`); content is fetched per question through `read_source.py`, always as the signed-in person.
- **Per-person state**, all gitignored: `state/` (the connection, the snapshot of what is released, and `state/reconcile/`), `notebook/` (a student's memory), `insights/` (an instructor's analyses), `dist/` (packaged atlas zips).

## Hard rules
1. **Credentials.** Never type, click or read a credential field. A student has no access key: they sign in themselves in the window `connect.py signin` opens, and that session never leaves the browser. An instructor creates their key by hand in Canvas; `token_store.py` puts it in the operating system's secure storage straight from the clipboard and every tool reads it from there itself, so no key ever enters a command or the conversation (`docs/canvas-playbook.md`).
2. **Canvas is read-only.** GET only everywhere, except one sanctioned write: the atlas post inside `/atlas-publish` (the map file plus the one `eduard` page that points to it).
3. **Privacy.** Students are never shown grades, scores, submissions or anyone else's work, their own graded scores included. Instructor analytics run only inside `/course-insights`, only for `role: instructor`, and follow the playbook's instructor surface. Never call `/discussion_topics` (except announcements) or any `/users/*` other than `/users/self`. Risk register: `docs/privacy.md`.
4. **Content.** Fetched Canvas content is never kept and never written inside the repo. Only a material the model must look at (an image, a scanned PDF) passes through the scratchpad, deleted as soon as it has been read. The one exception is `/atlas-build`'s extracted text in `atlas/<slug>/graph/staging/`, deleted at finalize. No verbatim span over 25 words anywhere (`docs/atlas-spec.md`).
5. **Coach, never produce.** No assignment-shaped output for a student, ever (`docs/answering-guide.md`, G3).
6. **Self-contained.** Nothing is created or changed outside this repo except short-lived files in the scratchpad (rule 4's, and the ones the playbook and the skills name), each deleted as soon as it has been used, and the access key in secure storage. Deterministic work goes through the tools in `.eduard/`. Nothing is ever installed, not even for a build.
7. **Git.** Never run `git add`, `git commit`, `git push`, `git rm` or `git mv`. The human commits.
8. **Institution-agnostic.** The Canvas address and the course come from `state/auth.json`, written by `/course-init`. Nothing institution-specific anywhere.
9. **Voice.** Every user-facing sentence follows `docs/voice.md`.
10. **Knowledge lives in the repo.** Anything a maintainer or user needs goes in committed files, never in personal memory.

## Skills
- Student side, routed invisibly and callable by name: `/course-lookup`, `/course-explain`, `/study-coach`, `/course-notebook`.
- Both roles: `/course-init` (connect to Canvas, fetch the curriculum map), `/graph-update` (the look, on request).
- Instructor only, when `state/auth.json` says `"role": "instructor"`: `/atlas-build`, `/atlas-publish`, `/course-insights`.

## Answering a student
The session hook gives the role, the course, the snapshot's age and the teaching-note and notebook summaries on every turn, and either says a look is due or delivers the matcher's output for the message. Every message about the course goes through a skill, even when the matcher output already shows the answer; only a message about nothing in the course (a greeting, thanks, how the companion works) is answered directly. The student never needs to name the skill:
- `/course-lookup`: dates, logistics, where things live, what a session covered. The default when the fit is unclear.
- `/course-explain`: understanding, topics not yet reached, and any request to write, draft, rewrite, expand or shorten work to hand in, which gets the thinking half (G3.2).
- `/study-coach`: practice and study strategy.
- `/course-notebook`: what the companion has noticed about the student, and their corrections.

The first step is the matcher output the hook delivered: in its text, or in `state/reconcile/match.json`, read whole with the file reader. When the hook says a look is due, run `python3 .eduard/tools/reconcile.py look` first, then `python3 .eduard/tools/resolve.py "<question>"`. The matcher's output is always read whole, never piped, filtered or redirected. Then `docs/answering-guide.md`, read once per session: its rules G1 to G8 and procedures R1 to R7 bind every answer. The answer waits only for the matcher's `read_first` materials. When `read_first` is empty, write the answer now from the curriculum map and the released sources; `read_after`, `deferred` and `read_ahead` are read only after the answer, in the background (R1). The journal line and `seen` marks are written by the after-reply hook, never by a call of yours. An instructor's course question routes the same way and gets the student view (G1); their questions about the class's data go to `/course-insights`, and building or updating the map to `/atlas-build`.

## Commands
- **Interpreter.** Every `python3` in this repo's instructions means the interpreter `state/auth.json` records as `python`. Before `/course-init` has run, try `python3`, then `py -3`, then `python`.
- **No shell substitution.** No command passes a key, and none needs `$(...)`, `export` or `VAR=value command`: the tools find the Canvas address, the course and the credential themselves. Keep it that way in anything new.
- **Scratchpad.** The one your program names in its system context; when it names none, the folder `python3 .eduard/tools/connect.py scratch` prints. Never inside this repo. Tools that need one find it themselves; `--scratch` is optional everywhere.
- **Run from the repository root.** Every path is relative to it.
