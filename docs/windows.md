# On Windows

Read once per session when the computer runs Windows (`AGENTS.md` sends you here). Background: `docs/architecture.md`, "Claude Code and Codex, macOS and Windows".

- **Shell.** Codex runs commands in PowerShell; Claude Code runs them in Git Bash. The commands in this repo are plain `python3 <tool> <args>` lines (with the interpreter `state/auth.json` records: `py -3`, else `python`), which work in both. Avoid `rm`, `ls`, `test`, `mkdir -p`, pipes into `head` or `tail`, and `&&` chains when a tool or one Python line does the job. The matcher's output is never piped, filtered or redirected, by any shell or a `python3 -c` line: it is read whole, and `state/reconcile/match.json` with the file-reading tool. Where a skill shows such a command, do the same thing with a one-line `python3 -c` or the PowerShell equivalent (`Remove-Item -Force`, `Remove-Item -Recurse -Force`, `Get-ChildItem`, `Test-Path`).
- **Paths.** Forward slashes work for every tool here. Quote any path that may contain a space.
- **PDFs.** Windows has no built-in PDF text engine, so `extract.py` hands most PDFs to the model's file reader (`needs_read_tool`). It works, at more time and tokens per material.
