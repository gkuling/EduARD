---
name: course-init
description: Connect the course companion (Claude Code or Codex, on macOS or Windows) to the user's Canvas and pick up the course's curriculum map. The user signs in to Canvas themselves in a browser window the tools open (Chrome, Edge, Brave or Chromium), and a student needs no access key. Saves the school's Canvas address, the course and the user's role in state/auth.json, fetches the curriculum map the instructor posted (checksum-verified, safely unpacked), sets up a student's notebook, and takes a first look at the course. An instructor also stores a Canvas access key they create themselves, for the build, post and insights skills. Use when the user runs /course-init, $course-init or /course-init --update, wants to connect, log in, sign in or sign in again to Canvas, set up, install, start or initialize the course companion, get, download or pick up the curriculum map or a newer version of it, or when a tool reports that the connection was refused, the sign-in window is closed, or an access key has expired.
---

# Course Init: sign in to Canvas and pick up the curriculum map

Done = the Summary shows **READY**. If a gate cannot be passed, stop at it and print the Summary with what remains; never leave a half-configured state.

`<python>` is the interpreter that works on this computer: `python3` on macOS; on Windows `py -3`, else `python` (the first whose `--version` answers 3.9 or newer). Find it once and use it for every command. Canvas access follows `docs/canvas-playbook.md`. This skill writes only through its tools: `state/` (`connect.py`), the course's folder under `atlas/` (`atlas-fetch.py`), a student's `notebook/` (`notebook.py`).

## Rules

- **N1 Signing in is the user's.** `connect.py signin` opens a browser window and waits. Never click, type or read anything in that window or on any sign-in page, never use a browser or screen tool on it, and never ask for a password or a code (AGENTS.md rule 1).
- **N2 A student gets no access key.** Never offer one or walk a student through creating one, even when sign-in fails.
- **N3 Read-only.** Every Canvas request this skill makes is a GET.
- **N4 Never guess a school.** No Canvas address saved means ask (step 1); never substitute one.
- **N5 The map is verified or it is not used.** Only `atlas-fetch.py` downloads, checks and unpacks the curriculum map. Never unzip, copy or edit it by hand. A failed check leaves the previous map exactly as it was.
- **N6 Nothing is installed.** No Chromium browser on the computer is a stop, and installing one is the user's choice.

**Voice.** `docs/voice.md` governs every sentence said to the user, through the last one. The user does two things: sign in, and pick their course. This skill's plain words: "the Canvas window" (the sign-in window), "your course connection settings" (`state/auth.json`), "the curriculum map" (the atlas), "a first look at what's posted in your course" (the first look), "private notes on what we work on" (the notebook, step 8 only).

## Steps

Plain `/course-init` runs steps 1 to 8 in order, then the Summary. `/course-init --update` is described after step 8.

### 1. Canvas address

`state/auth.json` has a non-empty `canvas_base_url`: go to step 2. Otherwise ask for the school's Canvas web address: "the address at the top of your browser when you're using Canvas, something like `canvas.school.edu`." A long address with extra parts is fine. Check and save it in one call:

```
<python> .eduard/tools/connect.py check-address "<what the user gave>"
```

`"canvas": true`: saved, go on. `"canvas": false`: wrong address, ask again (N4).

### 2. Already connected?

```
<python> .eduard/tools/connect.py whoami
```

- `"connected": true`: say the name and go to step 4.
- `reason` is `signed_out`, `no_key` or `refused`: go to step 3. Remember `refused`: it means an instructor's access key has expired or been removed, and step 6 replaces it.
- `reason` is `unreachable`: Canvas cannot be reached. Try once more, then stop as BLOCKED.

### 3. Sign in (hard gate: the user does it)

Say this first, so the user reads it while the window opens:

> I'm opening a browser window with your school's usual Canvas sign-in. Please sign in there the way you always do, including any phone or two-step confirmation. I can't see or touch anything you type there; signing in is entirely between you and your school. Keep that window open while we work. You can move it out of the way.

Then run this. It opens the window and waits up to 90 seconds:

```
<python> .eduard/tools/connect.py signin
```

| Answer | Do |
|---|---|
| `"signed_in": true` | "You're connected: Canvas recognizes you as `<name>`." Save: `<python> .eduard/tools/connect.py save user_id:=<id> "user_name=<name>" "python=<python>"` |
| `"signed_in": false`, `"window": "open"` | The user is still signing in. Run it again, up to three times. Then ask them to tell you when they can see Canvas in that window, and run it once more when they do. |
| `"signed_in": false`, `"window": "closed"` | The window was closed. Say so in one line and run it again. |
| `"error": "no_browser"` | BLOCKED (N6): "This needs Chrome, Edge or Brave on this computer. Once one of them is installed, run `/course-init` again." |
| `"error": "no_window"` | Run it once more. Under Codex the sandbox may have stopped the browser from starting: ask the user to approve the command, then run it again. Still failing: BLOCKED, with the plain reason. |

**The user cannot get signed in in that window** (their usual way to confirm is not offered there): ask whether they teach the course or are taking it. Teaching it: read `instructor-key.md` beside this file and follow its "Without the Canvas window" path, then continue at step 4. Taking it: BLOCKED (N2): "I couldn't get you signed in in that window, so I've stopped here and changed nothing. Please let your instructor know."

**Signing in again later.** When any tool, in any skill, reports that the connection was refused and names `connect.py signin`, run this step alone, opened by one line ("Canvas has signed you out, so I'm opening the Canvas window again."), then repeat the read once.

### 4. Course

`state/auth.json` has a `course_id`: go to step 5. Otherwise list the user's active courses:

```
<python> .eduard/tools/connect.py courses
```

Show the course **names** with their dates, so offerings from different years are tellable apart, and let the user pick. The number is yours to track. Save the choice:

```
<python> .eduard/tools/connect.py save course_id=<number> "course_name=<exactly as Canvas names it>" course_chosen_at=<now, ISO 8601 UTC>
```

(`key=value` saves text, `key:=value` a number or null; quote any pair that has a space.) This is the **current** offering. A map built from an earlier year is `/atlas-build`'s input, chosen there.

### 5. Connection test and role

```
<python> .eduard/tools/connect.py course
```

Success is the expected course's name. Normalize `enrollment_types`: `teacher`, `ta` or `designer` is **instructor**; `student` or `observer` is **student**. Mixed types: any instructor-side type wins. Empty list: ask the user which they are. Save both:

```
<python> .eduard/tools/connect.py save "enrollment_type=<raw type(s)>" role=<instructor or student>
```

### 6. Access key (instructors only)

Student: skip (N2). Instructor: run `<python> .eduard/tools/token_store.py status`. `"stored": true` and the key works (step 2 did not say `refused`, or the key was created since): skip, it is in place. Otherwise read `instructor-key.md` beside this file and follow it. An instructor may say no: the row reads "not set up yet", and the build, post and insights skills ask again when they need it.

### 7. Curriculum map

Who runs it:
- **Student**: always.
- **Instructor**: only when this computer has no map yet (no `atlas/*/graph/structure.jsonl`). When one is here, skip the fetch so a local build is never replaced: its `manifest.json` has no `version` is row **✓ built here**; it has one is row **✓ already here (version N)**.

Say one line first: "Next I'll pick up your course's curriculum map: the outline of what the course teaches, how the topics connect, and when each one arrives." Then:

```
<python> .eduard/tools/atlas-fetch.py
```

stdout is one JSON object `{"slug","version","files","counts","fetched","reason"}`; stderr carries one plain line on failure.

| Exit | Meaning | Say | Row |
|---|---|---|---|
| 0, `fetched: true` | picked up | "I've picked up your course's curriculum map." | ✓ picked up (version N) |
| 0, `fetched: false` | the map here is current (`already_current`, `none_posted`, `no_newer_version`, `local_is_newer`), or this computer's own build is newer (`local_build_is_newer`) | nothing extra | ✓ already here (version N); for `local_build_is_newer`, ✓ built here |
| 3 | nothing posted yet | student: "Your instructor hasn't posted the curriculum map for this course yet." Instructor: nothing now | student: not posted yet; instructor: not built yet |
| 4 | the download failed a check; nothing here changed | run once more; if it fails again: "The copy of the curriculum map in your course didn't arrive intact, so I left things as they were." | couldn't be picked up: it didn't arrive intact |
| 5 | the course has no EduARD page and does not let this account list its files | "Your course doesn't let me look through its files with your access, and it has no EduARD page pointing at the curriculum map yet, so I couldn't find it. Your instructor can fix that by posting the map again from their companion." | couldn't be picked up: the course has no pointer to it yet |
| 1 | read the stderr line: Canvas unreachable (wait a moment, run once more); connection refused (step 3 once, then run again); a build in progress here ("You have a curriculum map build in progress here, so I left it alone.") | as described | couldn't be picked up: `<plain reason>` |
| 2 | malformed call | fix the command and re-run; never mention it | |

Never describe the map as present unless this step, or the instructor skip above, says so.

### 8. Notebook and a first look

- **Student.** Run `<python> .eduard/tools/notebook.py init`. On `"created": true`, say once: "I'll also keep private notes on what we work on together, on this computer only, so each session can pick up where the last one left off. Ask me any time what I've noticed." On `"created": false` or any failure, say nothing and carry on.
- **Instructor.** No notebook.
- **Both, when a map is now here** (step 7's row starts with ✓): opened by one line ("Taking a first look at what's posted in your course right now."), run `<python> .eduard/tools/reconcile.py look`. It records what is posted and reads no material. A newer posted map it reports is not offered here: step 7 has just fetched the latest. If it fails, do not retry and add nothing to the Summary; the hook asks for the look again when one is due.

### `/course-init --update`: a newer curriculum map

Run when `/graph-update` has offered a newer posted map and the user said yes, or when the user asks for it.

1. Step 2's check. `signed_out`: run step 3, then go on. Anything else that is not connected: say so in one line and run the whole skill instead.
2. Step 7's command with `--update` appended, for either role. It looks only for a newer version of the map already here, and never replaces a build in progress (exit 1) or a newer local build.
3. One plain sentence and no Summary. `fetched: true`: "I've picked up the newer curriculum map (version N)." `fetched: false`: "You already have the latest curriculum map." Exit 4: "The newer curriculum map didn't arrive intact, so I kept the one you have." Other exits: step 7's wording. After `fetched: true`, take a fresh look silently: `<python> .eduard/tools/reconcile.py look`.

## Summary

Always end with this table (except `--update`). The labels stay plain:

| Check | Status |
|-------|--------|
| Course connection settings | ✓ saved / needs your school's Canvas address |
| Canvas sign-in | ✓ signed in, in the Canvas window / ✓ with your access key / not signed in yet |
| Connected as | `<name>` / not yet |
| Course | `<name>` / not chosen yet |
| Your role | instructor / student / unknown, asked you |
| Connection test | ✓ everything works end to end / failed: `<plain reason>` |
| Access key (instructors only; leave the row out for a student) | ✓ in your computer's secure storage, works until `<date>` / not set up yet / not possible at your school |
| Curriculum map | ✓ picked up (version N) / ✓ already here (version N) / ✓ built here / not posted yet / not built yet / couldn't be picked up: `<plain reason>` |

Then the verdict, one plain sentence, and stop:

- **READY**, student, map ✓: "You're all set; ask me anything about your course. Keep the Canvas window open while we work."
- **READY**, student, map not posted yet: "You're connected. Your course's curriculum map isn't posted yet, so ask your instructor about it; once it's up, run `/course-init` again and I'll pick it up."
- **READY**, either role, map couldn't be picked up: step 7's plain reason, then "run `/course-init` again in a little while."
- **READY**, instructor, map not built yet: "Your course is connected; when you're ready, say build the curriculum map."
- **READY**, instructor, map ✓ built here: "Your course is connected and your curriculum map is here; when you want your students to have it, say post the curriculum map."
- **READY**, instructor, map ✓ picked up or already here: "Your course is connected and its curriculum map is in place; ask me anything about your course."
- **BLOCKED**: what is needed, in one plain sentence, then "run `/course-init` again when ready."

An instructor with no access key is still READY; add "Building and posting the map will need the access key first."

The verdict is the last thing said. No postscript about files, where things were saved, or anything technical (`docs/voice.md` rule 7).
