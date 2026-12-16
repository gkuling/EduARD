# Authentication

How EduARD connects to Canvas, in Claude Code or Codex, on macOS or Windows. There are two ways in, and `mode` in `state/auth.json` says which one a copy uses. The runbook is `.eduard/skills/course-init/SKILL.md`; this document is the design record behind it.

| | `mode: browser` | `mode: token` |
|---|---|---|
| Who | every student, and an instructor until they store a key | an instructor |
| What proves who they are | their own Canvas sign-in, in a browser window the tools open | an access key they created in Canvas |
| What the tools hold | nothing: the session stays inside that browser | the key, in the operating system's secure storage |
| How long it lasts | until the window is closed or Canvas ends the session | 90 days, or until the instructor removes it |
| What the assistant writes to Canvas to set it up | nothing | nothing |

Everyone starts in the window, because a person's role is only known once Canvas answers as them. A student stays there. An instructor is then walked through creating a key, the copy switches to `mode: token`, and the window is closed.

## The sign-in window (`mode: browser`)

`.eduard/tools/browser.py` is the only file that talks to the browser. `connect.py signin`, `status`, `open` and `signout` are its commands.

1. **Open.** It finds an installed Chromium browser (Chrome, Edge, Brave or Chromium; nothing is installed) and opens a window on a profile of its own in `state/browser/`, on the school's Canvas address. The browser picks a port on 127.0.0.1 for the control channel and writes it into that profile.
2. **Sign in.** The person signs in the way they always do, on their school's own pages. The tool only waits. Every few seconds it asks Canvas who it sees (`GET /api/v1/users/self`) from a tab that is on the Canvas address. It never runs a script on a sign-in page, and never reads a form or a cookie.
3. **Read.** `canvas_http.py` sends every read of the Canvas address through the window: an address under `/api/` by a `fetch` with no method inside a tab on the Canvas address, a file by the browser's own loader, streamed over the channel into memory. Backoff, paging, the off-address rules and the per-tool allowlists are the same code as for a key. An address off the Canvas address is fetched bare, as before.
4. **Signed out.** When the window is closed or the session has ended, a read raises `SignedOut`. The skill that was reading runs `/course-init` step 3 alone, the person signs in again, and the read is repeated once.
5. **Show.** `connect.py open <address>` puts a Canvas page in front of the person in a new tab of the window (answering guide R6), which is the one place they are signed in. Only an https address on the Canvas address is opened. A closed window is started on that page; Canvas asks for sign-in and then shows it. No script runs in that tab and nothing on it is read. To Canvas it is a visit by the person, like a link they click.

**GET only, by construction.** `browser.py` offers one read, one way to open a page for the person, and nothing that writes. There is no click, no typing and no navigation of a tab the person opened.

Why it is built this way:

- **Its own profile.** Chromium refuses the control channel on a person's everyday profile. Attaching to their running browser instead was tried on 2026-11-18 and ruled out: it needs a developer switch and an Allow click every session, and it opens the whole browser, every profile and site, while it is on.
- **No developer key.** An OAuth sign-in needs a key issued by the institution's Canvas team. The design does not depend on one.
- **No key for a student.** A key is as capable as the student's own sign-in and outlives the session. The window leaves nothing behind when it closes.

What the test showed (2026-11-18, macOS, Chrome 157, an instructor account). The read routes were proved on a browser the person was already signed in to; the shipped `browser.py` makes the same calls.

| Read | A tab on Canvas fetches it (`/api/` addresses) | The browser's own loader (files) |
|---|---|---|
| Module listing, 10 modules and 89 items | 0.9 s; paging and rate-limit headers readable | not needed |
| PDF, 16.9 MB | 2.4 s, every byte | 1.2 s, every byte |
| Slide deck, 25.3 MB | 4.1 s, every byte | 1.7 s, every byte |
| Four copies of the PDF at once | 3.2 s, all complete | not run |

- Handing the session cookie to Python also worked, and was rejected: it picks up about 45 cookies where one matters, and the cookie leaves the browser. The two routes above never touch a cookie.
- A real download to a folder was never needed, so nothing is written to disk.
- **A known risk at sign-in.** In that test the window's blank profile was offered only a passkey that lived in the person's everyday browser profile, with no way to the usual two-step check, so sign-in failed. The owner judged that a fault of that one account's setup and went ahead (2026-11-18). A school or an account that offers only a passkey would stop a student at `/course-init` step 3, which says so and changes nothing.
- A Chromium browser is required: Chrome, Edge, Brave or Chromium. A Mac with only Safari needs one installed.

Not yet verified with a signed-in student account on every platform; see `docs/architecture.md`, "Known gaps".

## The instructor's access key (`mode: token`)

The build, post and insights tools (`crawl.py`, `canvas.py`, `publish.py`) read with a key: a build runs long and unattended, and the map post is a write. Moving them to the window is possible later; `publish.py`'s POST and PUT would then need the session's CSRF header. The steps are in `.eduard/skills/course-init/instructor-key.md`.

1. **Consent.** The instructor is told what the key is, what the tool will and will not do with it, and when it stops working, and says yes.
2. **Create, by hand.** In Canvas Settings, Approved Integrations, the instructor clicks **+ New Access Token**, sets the purpose and an expiry 90 days out, and copies the key Canvas shows once. The assistant makes no request. Until 2026-11-18 a button placed on the page made the key in one click; it was removed, so the assistant now writes nothing to Canvas except the map post.
3. **Clipboard to secure storage.** `python3 .eduard/tools/token_store.py store-from-clipboard` reads the clipboard itself, refuses anything not shaped like a Canvas key (letters, digits and `~`, 20 to 200 characters, so a password copied by mistake is never stored), stores it (macOS: the login keychain through `security -i`, fed its command on standard input so the key is in no process's argument list; Windows: `CredWriteW` through ctypes), reads it back to confirm, and only then clears the clipboard. Its output says only whether a key is stored.
4. **Switch and verify.** `connect.py save mode=token ...` records metadata only, then `connect.py whoami` must answer as the instructor.

**Expiry.** The key lasts 90 days, the cap some Canvas instances enforce; where a school allows less, the instructor picks the latest date Canvas accepts. The session hook reads `expires_at` and warns a week ahead. An expired or removed key makes `whoami` answer `refused`, and `/course-init` signs the instructor in through the window and offers a new key.

**Scoping honesty.** Canvas keys cannot be scoped down; a key carries its owner's full capability. Read-only use and the role-scoped grades rule are enforced by this repo's rules, not by the key, and every user-facing promise is phrased that way ("I will never", not "it cannot").

## Threat model

| Threat | Defense |
|---|---|
| Credential capture (password, multi-factor) | The assistant never interacts with a sign-in page (`AGENTS.md` rule 1). Sign-in happens between the person and their school, in the window. |
| A key or a session in the transcript or model context | A student has no key, and the session cookie never leaves the browser: `browser.py` never reads it. An instructor's key goes clipboard to secure storage inside `token_store.py`, and the tools read it from there in-process, so no command or output carries it. |
| Other software on the computer using the window | The control channel listens on 127.0.0.1 only. The window's profile holds Canvas and nothing else, and `connect.py signout` closes it. Residual: software running as the same person could drive that window while it is open. |
| Silent account or course changes | Reads are GET-only by construction in both modes. The only write is the instructor's consent-gated map post inside `/atlas-publish`. |
| Key misuse if leaked (instructors) | User-scoped, expiring in 90 days, removable at any time in Canvas Settings. |
| Grade and academic-record exposure | For every skill except `/course-insights`, grades, scores and submissions are blocklisted at the request layer (playbook rule 2a). `/course-insights` runs only for `role: instructor` and reads only the instructor surface (rule 2b). Neither a session nor a key is scoped by Canvas, so enforcement is tool-side. |
| Wrong or malicious Canvas address | The saved address is user-supplied and checked against the API. A key is never sent off it, and the window reads nothing off it (playbook rule 5). |

Residual risks are tracked in `docs/privacy.md`.

## Cross-platform

| | macOS | Windows |
|---|---|---|
| Sign-in window | Chrome, Edge, Brave or Chromium in `/Applications` | the same browsers in Program Files or the user's local app data; Edge ships with Windows |
| Secure storage (instructor key) | login keychain, account `eduard`, service `canvas-token` | Credential Manager, generic credential `eduard/canvas-token` |
| Clipboard read and clear | `pbpaste`, `pbcopy` | Win32 clipboard through ctypes |

Standard library only. For the key store, Linux is out of scope (decided 2026-10-27).

## State contract

`state/auth.json` holds metadata only, never a secret:

```json
{"canvas_base_url": "https://canvas.example.edu", "mode": "browser" | "token", "user_id": 0, "user_name": "...", "python": "python3", "course_id": "12345", "course_name": "...", "course_chosen_at": "...", "enrollment_type": "student", "role": "instructor" | "student", "minted_at": "...", "expires_at": "...", "token_id": null}
```

`canvas_base_url` is written first (`/course-init` step 1), before anyone signs in, so it may be the only field for a while. `mode` is written by `connect.py signin` (`browser`) or by the key steps (`token`); no `mode` means not connected. `course_id` and `course_name` come from step 4, `role` from the person's own enrollment in step 5: teachers, TAs and course designers are `instructor`; students and observers are `student`; mixed types resolve to instructor. The last three fields exist only on an instructor's copy with a key. Every write merges into the file, so no step drops another's fields. The file is `chmod 600` on macOS; on Windows the per-user profile folder protects it.

`state/browser/` is the window's profile. It is gitignored with the rest of `state/` and can be deleted at any time; the next sign-in recreates it.
