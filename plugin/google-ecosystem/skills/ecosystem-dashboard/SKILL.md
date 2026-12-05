---
name: ecosystem-dashboard
description: Open the interactive Google Ecosystem dashboard in Antigravity's side pane or global sidebar to inspect projects, run 0-token Hub Sync Now, generate Track B prompts, or toggle Review-first vs Auto-build preferences.
---

# Google Ecosystem Dashboard

Call the `open_ecosystem_dashboard` MCP tool whenever the user asks to:
- Open or view the **Google Ecosystem** dashboard / side pane
- Check registered projects, pending `_Handoff/` or `.handoff/` plans, or quarantined dispatches
- Trigger an immediate 0-token `Sync Now` Hub poll or change polling cadence (`1m`, `5m`, `15m`, `manual`)
- Generate a Track B web-planner prompt (`Generate Prompt` in the Research tab)

Arguments (all optional; pass `{}` by default):
- `project_slug`: optional lowercase slug to pre-select a project
- `tab`: one of `projects`, `inbox`, `research`, `builds`, `settings`
