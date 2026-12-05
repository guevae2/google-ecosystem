# Google Ecosystem Plugin Guardrails

- **Home base & side pane:** Use `open_ecosystem_dashboard` when the user asks for the Google Ecosystem dashboard, Hub sync status, or project execution mode switches.
- **No secret leaks:** Never write API tokens, keys, `.env` credentials, or private keys into Hub plans, snapshots, Obsidian notes, or plugin configs. Store only env-var names in helper settings.
- **Trunk & worktree safety:** Never push directly to `main`, `master`, or `trunk`, and never bypass `.env` or secret-file guards inside isolated worktrees.
- **Never touch consumer credentials:** All Google Notebook / Workspace integrations use standard ADC or official OAuth clients; never inspect or copy internal Antigravity auth files.
