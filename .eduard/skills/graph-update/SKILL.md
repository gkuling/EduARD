---
name: graph-update
description: "Check Canvas on request: what has been newly posted in the course and whether the instructor has posted a newer curriculum map. Takes a fresh look at titles, dates and release states, settles what can be settled without reading, and reports in plain words; it reads no material and changes no map. Use when the user runs /graph-update or asks what's new, what just went up, whether something is posted yet, to check, refresh or sync the course, or whether there is a newer curriculum map."
---

# Graph Update: what is newly posted

The hook schedules a look at Canvas on its own when one is due; this skill is the same look when the person asks for it. The look reads titles, dates and release states only, never content. It reads no material and attaches nothing: a material is read when a question touches it (answering guide R1).

## Non-negotiables

- **U1 One command.** `python3 .eduard/tools/reconcile.py look`, from the repo root. It finds the Canvas address, the course and the connection itself, runs the listing, stamps the look and settles what a script can. GET only; `docs/canvas-playbook.md` binds.
- **U2 The student view (G1),** even for an instructor.
- **U3 Quiet** (`docs/voice.md`). One short line before, the report after. Never say sync, snapshot, script, key, file, JSON or agent. The newer-map offer is one sentence, once per conversation, and declinable.

## Steps

1. **Look.** One line first ("Checking Canvas for anything newly posted."), then the command. Its output is read whole and never piped, filtered or redirected.
2. **Report** in two sentences at most: what is newly posted since the last look, by kind in plain words (pages, documents, assignments, quizzes, announcements, calendar, links): "New since the last look: 3 pages and 1 assignment." Nothing new: say so. When the output says a kind is not listed for this account, add one sentence, once: "Your course doesn't show its list of pages to your account, so for those I'll point you to the course's Modules."
3. **Offer the newer map** only when the output says one is posted, after the report: one sentence, phrased for the role. Student: "Your instructor has posted a newer curriculum map; want me to pick it up? It takes about a minute." Instructor: "There's a newer curriculum map posted in the course than the one on this machine; want me to pick it up?" On yes, `/course-init --update`, which takes the fresh look itself. On no, or no reply, drop it for the rest of the conversation. Stop.
4. **No map on this machine.** Instructor: "There's no curriculum map here yet; say build the curriculum map when you're ready." (`/atlas-build`). Student: run `/course-init`, which fetches the class's map, or say the instructor has not posted it yet if that is what it finds.

## Failure modes

A failed look is stamped, so it is not retried on every question, and the previous picture stands.

| The tool says | Do |
|---|---|
| the connection was refused, naming `connect.py signin` | `/course-init` step 3 alone, then step 1 once more |
| the connection was refused, naming `/course-init` | Say so plainly and run it |
| `401`, `403` or `404` for the course itself | The course in the settings is not reachable with this person's access. Say the course connection needs updating, list their current courses by name and dates (`python3 .eduard/tools/connect.py courses`), let them pick with one plain question, and save the choice with the `connect.py save` line of `/course-init` step 4 |
| Canvas unreachable, busy or down, or sent something other than a Canvas answer | Say the course could not be checked just now, and how old the last look is ("going by what was posted as of this morning") |
| `no Canvas course is connected on this copy` | Say in one plain line that the course connection needs setting up, and run `/course-init` |
| anything else (a listing too long, a redirect to another host, keys that do not reproduce) | Say the course could not be checked just now; tell the maintainer the tool's line as printed. Never loosen a check |

A `[skip]` line for one kind of listing is not a failure: the course hides that list from this account, and step 2's sentence covers it.
