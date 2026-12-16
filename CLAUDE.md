@AGENTS.md

## Claude Code only

- Skills and agents are found in `.claude/skills/` and `.claude/agents/`, generated from `.eduard/` by `scripts/sync_platforms.py`; never edit them, edit `.eduard/` and re-run the script.
- Dispatch agents with the Agent tool, passing `model` exactly as the skill says (haiku, sonnet, opus); the agent files carry their tool allowlists.
- Canvas never opens in the browser pane, where the user is not signed in. Sign-in and showing a material both use the tools' own window: `connect.py signin` (`/course-init` step 3) and `connect.py open` (`docs/answering-guide.md` R6).
- The session scratchpad named in your system context is the scratchpad these instructions mean.
