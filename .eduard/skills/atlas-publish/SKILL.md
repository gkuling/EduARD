---
name: atlas-publish
description: "Instructor-only: package the course's curriculum map as a numbered version and post it to the current Canvas course, where every student's setup picks it up automatically. Builds a checksummed package of the atlas (build leftovers never included), uploads it after one yes to the course's Files in folder eduard (the one sanctioned upload), and checks that students can see it. Use when an instructor runs /atlas-publish or asks to post, publish, share, upload, release or send out the curriculum map (or course map, knowledge base) to the course or to students, to re-post it after changing the teaching note, or when /atlas-build offers to post it."
---

# Atlas Publish: post the curriculum map to the course

Puts the finished curriculum map where students' companions can find it: one new file in the **current** course's Files, folder `eduard`, and one course page, EduARD, that points at it. The page is how a student's copy finds the file, even in a course that hides its Files and Pages from students. Each student's `/course-init` picks it up from there, and students already set up are offered a newer version the next time their companion looks at the course. Mechanics, format and the student side: `docs/packaging.md`.

What you cannot do: change anything on Canvas beyond posting that one file and writing that one page (and creating the eduard folder when it is absent, P2). If Canvas shows the file or the page unpublished or hidden, the instructor fixes that on the Files or Pages page; you never publish, hide, rename or delete a Canvas file or page, and never change a course setting. A course that hides its Files page from students needs no change: the page is the route.

## Non-negotiables

- **P1 Instructor only.** `state/auth.json` must say `"role": "instructor"`. Otherwise decline in one warm sentence and offer the student side: "Posting the curriculum map is something your instructor does; I can help you find anything in the course, though." `publish.py` refuses too.
- **P2 One write, one yes.** The post is the one sanctioned write (`docs/canvas-playbook.md` rule 1 and "The sanctioned upload"): the file, the EduARD page that points at it, and the `eduard` folder when it is absent are all part of it, and nothing else is ever written. Ask step 3's question verbatim and run the upload only after a clear yes in this conversation. A yes covers one run; posting again later asks again.
- **P3 The shipped tool, never re-authored.** `publish.py` packages, uploads and verifies. Never hand-build an upload with curl. It reads the access key from the operating system's secure storage itself; never pass it on the command line.
- **P4 The current course.** `course_id` in `state/auth.json` is this year's offering, even when the map was built from last year's course (`manifest.json` `source_course_id`). Never repoint it at the source course to post.
- **P5 Never overwrite, never remove.** Every version is a new file with its own number. Older versions stay in Canvas and in `dist/`; the instructor may tidy Canvas themselves.
- **P6 Voice** per `docs/voice.md`. Canvas's own words (Files, Pages, folder, published) are fine; never say zip, checksum, manifest, dist, JSON, file id or version control.

## Steps

1. **Preflight (no Canvas contact).**
   - P1 gate on `state/auth.json`. Missing: run `/course-init` first. Then the access key, `python3 .eduard/tools/token_store.py status`. `"stored": false`: "Posting the curriculum map needs a secure access key for your Canvas, which isn't set up on this computer yet." and `/course-init`, whose step 6 walks them through it; stop.
   - The map: the `- atlas folder: <slug>` line in `state/status.md`, else the single folder under `atlas/` holding a `manifest.json`. Two and no line: one plain question ("Which course's map should I post: A or B?").
   - `atlas/<slug>/graph/staging/` present means `/atlas-build` has not finished. Say the map is still being put together and offer to finish that first. Conservative default: do not post until the build finishes, unless the instructor says to post it as it stands.
   - Note whether `atlas/<slug>/TEACHING.md` exists, for the report.

2. **Called from `/atlas-build`.** Its step 9 asks no question of its own: it says one lead-in sentence and hands over here. Run steps 1 to 5 in full; step 3's question is the offer and the consent together, asked once, and it says exactly what will change in their course.

3. **Consent (hard gate).** Ask exactly this, then stop and wait:
   > This posts the curriculum map as one file in your course's Files, in a folder called eduard (I'll make that folder first if it isn't there yet), and writes one course page called EduARD that tells each student's companion where that file is. Students don't need the Files page for this; the page is enough. Nothing else in your course changes. Go ahead?

   Anything but a clear yes: post nothing, and say they can ask any time ("say post the curriculum map whenever you're ready").

4. **Run the tool** from the repo root (it reads the Canvas address and course from `state/auth.json` itself):
   ```bash
   python3 .eduard/tools/publish.py --slug <slug>
   ```
   Before any Canvas contact it checks that the map is whole and that the connected course is not the last-year course the map was learned from (P4). Then it numbers the new version one past the highest found here or in the course, packages `dist/atlas-<slug>-v<N>.zip`, creates `eduard` if absent, uploads, records the version in this machine's `manifest.json`, writes the EduARD page, and reads both back. stdout is one JSON object: `version`, `zip`, `sha256`, `size`, `uploaded`, `file_id`, `display_name`, `folder_created`, `page_url`, `page_published`, `visible_to_students`, `why_not_visible` (plain reasons), `size_matches`. `--dry-run` packages only (no Canvas, no manifest change); use it when the instructor wants the package without posting. `--relink` posts no file: it rewrites the page to point at the highest version already in the course, for a map posted before the page existed; it is also the sanctioned write, so step 3's consent applies to it, with the question's first clause changed to "This writes one course page called EduARD that tells each student's companion where the posted curriculum map is".

5. **Report**, three short sentences at most: the version and where it is, how students get it, and whether the teaching note travels with it. Add "I made that folder for it; nothing else in your course changed." when `folder_created` is true. Then stop.
   - Good: "Done: version 3 of the curriculum map is in your course's Files, in the eduard folder. Each student's setup picks it up automatically, and students already set up will be offered it the next time their companion checks the course. Your notes on how the course should be taught travel with it."
   - Bad: "Uploaded atlas-foundations-v3.zip (file 88213, 426 KB, sha256 85ab...) to eduard; manifest.json bumped to v3."
   - No teaching note: end with "It doesn't carry any notes on how you'd like the course taught yet; say update the teaching note whenever you'd like to add them."
   - `visible_to_students` false: say it is posted but students cannot pick it up yet, and give the fix in Canvas's words from `why_not_visible` (file or folder unpublished or hidden: "Open Files in your course, find the eduard folder and the curriculum map inside it, and set both to Published."; the page unpublished: "Open Pages in your course, find the page called EduARD, and set it to Published."). Never change it yourself (P5).

6. **Re-posting** after `/atlas-build --teaching-note` or a scoped re-run is the same procedure, consent included; the new version gets the next number and companions take the highest.

## Failure modes

The tool prints one plain line on stderr beginning `publish:` and exits 1 (2 for a usage or settings problem). Nothing is overwritten in any of these.

- `not connected`, `did not accept the stored connection (401)`: the connection needs a refresh; run `/course-init`, then step 3 again.
- `refused ... not allowed to do that` (Canvas answers 401 or 403 here): the connection works, but this Canvas account's role cannot add files to the course. Do not route to `/course-init`; it would not help. Say so plainly: posting needs a teacher, TA or course designer enrollment in this year's course whose role may add files; the course's teacher or Canvas administrator can grant that, or a teacher can post it.
- `404`, or `no Canvas course is connected on this copy`: the course connection points somewhere else; route to `/course-init` to fix it (P4).
- `learned from last year's course`: the connected course is the map's `source_course_id` while `source_kind` says last year's (P4). Nothing reached Canvas. Ask one plain question, with the course name from `state/status.md`: "You're connected to <course name>, the course I learned the map from. Is that last year's course, or this year's?" Last year's: remove `course_id` and `course_name` from `state/auth.json` (Read, edit, Write back, every other field kept) and run `/course-init`, which asks which course is this year's; then step 3 again, since the course has changed. If this year's course is not in Canvas yet, say the map can be posted as soon as it is. This year's (the map was learned from this year's course but labelled as last year's): set `source_kind` to `"staged"` in `atlas/<slug>/manifest.json` and set MAP.md's Source line (`/atlas-build` step 8.2) to `Source: this year's course, fully staged (dates are exact; the live course still has the final word).`, then step 4 again; no new consent is needed.
- `is missing`, `not valid JSON`, `half-written`: the map is incomplete; offer to finish or re-run `/atlas-build`. Never post a partial map.
- `opens the file for anyone`: the map was upgraded from an older build and still carries direct download links that would let any student open last year's files, released or not. Run `python3 .eduard/tools/weave.py migrate --atlas atlas/<slug>` (it swaps them for ordinary course links and changes nothing else), then step 4 again. No new consent is needed; nothing reached Canvas.
- `already exists with different contents`: an earlier packaging attempt left a different copy under the same number, and that number is not in the course yet (the tool counted what the course holds). Move both leftovers aside, `mv dist/<name> dist/<name>.stale` for the package and its `.sha256`, and run step 4 again. No new consent is needed; nothing reached Canvas.
- `is a link to somewhere else`: stop and describe it to the instructor plainly; do not guess which file belongs there.
- `is not part of the curriculum map`: a file that does not belong to the map sits in its folder (the tool names it), and every student's copy would refuse the whole map because of it. Tell the instructor plainly that an extra file is in the way and offer to move it out of the map's folder. Move nothing without their yes, and never delete it; then run step 4 again (no new consent is needed, since nothing reached Canvas).
- `could not reach`, `asked for a pause ... (rate limit)`, or `answered 5xx`: try again later. A re-run numbers past anything already in the course, so even an upload that landed before the failure is never overwritten.
- `did not say which file it made`: ask the instructor to look in Files, eduard, before trying again; a second run would post a second copy under the next number.
- The file posted but `writing the EduARD page` was refused (this account may add files but not edit pages): the file is there and the version is recorded; students in a course that hides Files cannot find it until the page exists. Ask a teacher of the course to run `/atlas-publish` with `--relink`, which writes only the page.
- `no atlas-<slug>-v<N>.zip is in the course yet` under `--relink`: nothing to point at; run without `--relink` to post one.
- `holds N bytes ... not M`: the posted copy is damaged. Ask the instructor to delete it from Files (never do it yourself), then run step 4 again.
