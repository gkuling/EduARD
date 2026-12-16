# Packaging and distribution

How a finished atlas travels from the instructor's copy to every student's: one versioned zip, posted to the **current** Canvas course's files by `/atlas-publish` together with one course page (`eduard`) that links it, picked up by each student's `/course-init`, and offered again after a look when a newer version appears. Canvas is the only channel: the atlas never goes through git, email or any other service, and a course file is visible only to people enrolled in the course.

| Where | What |
|---|---|
| `atlas/<slug>/` | the atlas itself (`docs/atlas-spec.md`), on the instructor's machine and, after the fetch, on each student's |
| `dist/atlas-<slug>-v<N>.zip` | the package, on the instructor's machine (gitignored, like every `*.zip`) |
| `dist/atlas-<slug>-v<N>.zip.sha256` | its checksum in `shasum -a 256 -c` format; stays local, never uploaded |
| course files, folder `eduard` | the posted copy, `atlas-<slug>-v<N>.zip`, one file per version |
| course page `eduard` (title EduARD) | the pointer: one link to the current posted file and its sha256; rewritten on every post, readable by any enrolled student even when the course hides its Pages and Files navigation |

## The zip

Built by `.eduard/tools/publish.py` with Python's `zipfile`, no other tooling. Members sit at the zip's root, named exactly as they are relative to `atlas/<slug>/` (forward slashes, no leading folder): `manifest.json` first, then every other file in sorted path order (`MAP.md`, `TEACHING.md` when present, `graph/concepts.jsonl`, `graph/links.jsonl`, `graph/structure.jsonl`, `timeline.md`, `weeks/00.md` and so on).

The package is byte-deterministic: the same atlas at the same version always produces the same bytes and the same sha256. Every member carries the manifest's `built_at` as its timestamp (1980-01-01 when absent), Unix permissions `0644`, and deflate level 9. That is what lets a leftover package be recognised and reused rather than rebuilt (see Versioning).

Before packaging, the tool refuses a map a student's copy could not load, with one plain line naming the problem: a missing `manifest.json`, `MAP.md`, `graph/structure.jsonl`, `graph/concepts.jsonl` or `graph/links.jsonl`; a `.jsonl` line that is not valid JSON; a `course_slug` that differs from `--slug`; two names differing only in capitals; any other file outside the atlas layout (only `MAP.md`, `TEACHING.md`, `timeline.md`, `graph/structure.jsonl`, `graph/concepts.jsonl`, `graph/links.jsonl` and `weeks/NN.md` travel beside `manifest.json`), since the student side refuses a map that carries one; a Canvas download link carrying a `verifier` anywhere in the map, since it would open that file for any student holding the map, released or not (only an atlas migrated from an older build before `weave.py migrate` replaced those links carries one).

A post carries only the map the instructor built. What any copy, the instructor's included, has learned from this year's course lives in its `state/reconcile/`, outside the atlas, and never travels.

## What is never in the zip

- `graph/staging/`: extracted text, batches and the build's transient Python environment. Left out even when present, with a note on stderr; the skill treats its presence as an unfinished build and asks before posting.
- Dotfiles and dot-folders (`.DS_Store`), `__pycache__/`, `*.pyc`, `*.tmp`.
- Anything outside `atlas/<slug>/`, by construction: `state/`, `notebook/`, `insights/`, `dist/` itself. Only the atlas folder is walked.
- Symbolic links: one anywhere in the atlas stops the run rather than follow it, since its target could be any file on the machine.

## The manifest

`publish.py` embeds the atlas's `manifest.json` with three keys set and everything else kept as the build wrote it:

- `version`: the new version number (below).
- `files`: every other member, path relative to `atlas/<slug>/` mapped to its lowercase hex sha256. `manifest.json` never lists itself.
- `teaching_note`: `true` exactly when `TEACHING.md` is in the package.

It also fills `course_slug` from `--slug` when the build left it out or set it to null, because the student side refuses a package whose manifest names no course. The field definitions are in `docs/atlas-spec.md` ("manifest.json").

After Canvas holds the file, the instructor's local `manifest.json` is replaced with exactly the embedded bytes, so the instructor's copy and every student's copy agree byte for byte. `--dry-run` never touches the local manifest; it prints the `version`, `teaching_note` and `files` it would write under `would_write`.

## Versioning

- A version is a positive integer. An atlas never published has no `version`; readers treat that as 0.
- The next version is one past the higher of the local manifest's `version` and any `atlas-<slug>-v<N>.zip` already in the course's files (Canvas's `-1` rename suffix still claims its number). So two instructors publishing from different copies never reuse a number. `--dry-run` cannot see the course and counts the local manifest alone.
- Every version is a new file. Nothing on Canvas is ever overwritten, renamed or deleted by the tool; older versions stay in the folder until the instructor tidies them by hand.
- `dist/` is never overwritten either. A leftover package with the same number is reused when it is byte-identical to what would be built, and refused when it differs. In a real run that can only be a copy that never reached the course, since the course's own versions were counted, so moving it aside and running again is safe.
- The local manifest records the version as soon as Canvas holds the file, even if the visibility check that follows finds a problem, so this machine never offers its own posted map back to itself as an update.

## The upload

The system's one sanctioned write (`docs/canvas-playbook.md` rule 1), run only inside `/atlas-publish`, only for `role: instructor`, only after the instructor's yes to the skill's one consent question. From the repo root:

```bash
python3 .eduard/tools/publish.py --slug <slug>
python3 .eduard/tools/publish.py --slug <slug> --dry-run   # package only: no Canvas, no key
```

The tool reads the Canvas address and the course from `state/auth.json` (`docs/canvas-playbook.md`, Configuration). The target is that course, `course_id`, this year's course, even when the map was built from last year's. When the manifest says last year's (`source_kind` `prior`, or absent) and `source_course_id` equals `course_id`, the course connection still points at the source course, so the tool refuses before any Canvas contact and posts nothing. The sequence, with the details in the playbook's "The sanctioned upload":

1. **Look (GET).** `GET /api/v1/courses/:id/folders` for a top-level `eduard`; `GET /api/v1/courses/:id/files?search_term=atlas-` for versions already posted (an instructor may list files whatever the course hides from students).
2. **Folder, only when absent.** `POST /api/v1/courses/:id/folders` with `name=eduard&parent_folder_path=/`. This is part of the one upload write, not a separate one.
3. **Announce.** `POST /api/v1/courses/:id/files` with `name`, `size`, `content_type=application/zip`, `parent_folder_path=eduard`, `on_duplicate=rename`.
4. **Send.** A multipart `POST` to the returned `upload_url`: the returned `upload_params` in order, then the file last. No bearer header, since that address may be a storage host.
5. **Confirm.** `GET` the returned `Location`, with the bearer only when it is on the course's Canvas address.
6. **Record** the version in the local manifest (above).
7. **Verify (GET).** `GET /api/v1/courses/:id/files/:fid`: the size matches, the name is exactly `atlas-<slug>-v<N>.zip`, and neither the file nor the folder is unpublished (`locked`), hidden, not yet open or already closed.
8. **Point (PUT).** `PUT /api/v1/courses/:id/pages/eduard`, an upsert: title `EduARD`, published, no update notification, and a body holding one link to the posted file and `sha256 <digest> <name>`. Then `GET` the page back. This is the last step of the same write. Students' copies read this page and fetch the linked file by id, so a course that hides its Files page from students needs nothing changed. Any remaining problem (an unpublished file, folder or page, a renamed file) is reported in `why_not_visible` and changes nothing: fixing it would be a third write, so the skill tells the instructor how to set the item to Published. A course that requires usage rights on its files can leave a new upload unpublished until the instructor sets them there.

`publish.py --slug <slug> --relink` posts no file: it finds the highest `atlas-<slug>-v<N>.zip` already in the course, reads it back for its sha256, and rewrites the page to point at it. It exists for a map posted before the page did.

POSTs are never retried, since a repeat could post a second copy. GETs follow the playbook's backoff. The bearer header is attached unredirected and only to the base URL.

stdout is one JSON object: `version`, `zip`, `sha256`, `size`, `file_count`, `reused_zip`, `staging_left_out`, `dry_run`, `uploaded`, `file_id`, and after an upload also `display_name`, `course_id`, `folder_created`, `page_url`, `page_html_url`, `page_published`, `size_matches`, `visible_to_students`, `why_not_visible`, `manifest_written` (`--relink` prints `version`, `relinked`, `file_id`, `sha256`, the page fields, `visible_to_students` and `why_not_visible`). Exit 0 done, 1 refused or failed (one plain `publish:` line on stderr), 2 usage, or no course connected (run `/course-init`). A size mismatch prints the JSON and then exits 1: the posted copy is damaged, and the instructor deletes it from the Files page before trying again.

With no access key stored on the computer, the tool refuses before any Canvas contact, and `/atlas-publish` routes the instructor to `/course-init` to set one up.

## The student-side fetch

Inside `/course-init`, after the connection is verified, `.eduard/tools/atlas-fetch.py` picks the map up with the person's own access key, read-only:

```bash
python3 .eduard/tools/atlas-fetch.py [--update]
```

1. `GET /api/v1/courses/:id/pages/eduard`, then `GET /api/v1/courses/:id/files/:fid` for each file the page links (both readable by any enrolled student, whatever navigation the course hides); the sha256 the page states beside the file's name is kept for step 3. When the course has no such page (a map posted before it existed), `GET /api/v1/courses/:id/files?search_term=atlas-` instead. Either way, keep the files named exactly `atlas-<slug>-v<N>.zip` that a student can open (the same availability reading as `sync.py`), and take the highest version of this machine's map, else the latest posted map.
2. Skip when this copy is already current, has a higher version, or is a local build made after the posted file was uploaded. That last test holds at any version, because a rebuild keeps the version of the map it started from, and it is the same rule `sync.py` uses before offering an update.
3. Download into the scratchpad (`CA_SCRATCH` when set, else the system's per-user temporary folder; always outside the repo), never into the repo; when the page stated a sha256 for it, the bytes must match it.
4. Verify before anything reaches `atlas/`: the embedded `manifest.json` names the same slug and version as the file name; every member is listed in `files`, every listed file is present, and every listed path is one of the atlas layout's files (so a `CLAUDE.md`, `AGENTS.md`, a `.claude/`, `.agents/`, `.codex/` or `.eduard/` folder, or `graph/staging/` is refused: Claude Code or Codex would read the first six as instructions); every sha256 matches; no member is absolute, climbs with `..`, is a link, or clashes by capitals.
5. Unpack into a temporary folder, swap it into `atlas/<slug>/` (the old map stays until the new one is in place), delete the download, and write the `- atlas folder: <slug>` and curriculum map lines in `state/status.md`.

stdout: `{"slug","version","files","counts","fetched","reason"}`. Exit 0 picked up or already current, 1 Canvas refused or unreachable, a build is in progress here, or a local write failed, 2 usage or missing settings, 3 no curriculum map posted yet (the skill says so plainly and suggests asking the instructor), 4 the download failed verification, 5 the course has no `eduard` page and does not let this account list its files.

## Updates

The look's `sync.py` looks for `atlas-<slug>-v<N>.zip` files a student can open in the course on every sync: in the file listing when the course allows it, else through the `eduard` page and the file it links. The same sync checks the map's pages by name and the files those pages link by id when the course refuses its listings, so a course that hides Pages and Files from students still gets a full picture of what is open. When one is newer than the local manifest's `version`, and was posted after the local build (so an instructor's unpublished rebuild is never replaced by an older posted copy), it writes `atlas_update_available: {"version", "file_id", "size", "display_name"}` into `state/snapshot/meta.json`; otherwise `null`. The companion then offers the update in one sentence, once per conversation. On yes it runs `/course-init --update` (`atlas-fetch.py --update`, which considers only the map already on this machine) and looks again so the picture matches the new map, which the copy then reconciles like the old one. Nothing a copy adds is written into the atlas or `manifest.json`, so a copy never looks newer than a posted map.

The companion's own posted file is never mistaken for course material: `sync.py` leaves anything named `atlas-<slug>-v<N>.zip` (or its `.sha256`), and anything in the top-level `eduard` folder, out of the picture of the course, so no student is offered it as "new this year"; the `eduard` page is left out the same way, by `sync.py` and by `crawl.py`.
