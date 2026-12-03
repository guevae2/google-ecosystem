---
name: handoff-hygiene
description: Weekly Obsidian _Handoff/ hygiene: archive implemented notes > 14 days old into _Handoff/old/ (zero deletes), flag stale drafts, and run vault doc checks.
---

# Weekly Handoff Hygiene

Use this skill weekly (either via Antigravity `/schedule` across Linux/macOS/Windows or via a Linux `systemd --user` timer) to keep `<OBSIDIAN_VAULT>/_Handoff/` clean without ever deleting notes.

## What It Does
1. Scans `<OBSIDIAN_VAULT>/_Handoff/*.md` (never recurses into `_Handoff/old/`).
2. Moves `status: implemented` notes older than `14` days to `_Handoff/old/` using collision-safe timestamps (zero deletions).
3. Flags `status: draft` notes older than `14` days for owner review without moving them.
4. Runs `ecosystem-check` on the configured project folder (and fails non-zero if any broken link, duplicate note name, secret, banned model word, or stale Status card appears).

## Preview (`--dry-run`)
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --python 3.12 ecosystem-hygiene \
  --handoff-dir "<OBSIDIAN_VAULT_PATH>/_Handoff" \
  --vault "<OBSIDIAN_VAULT_PATH>" \
  --project-folder "<OBSIDIAN_VAULT_PATH>/<Project Name>" \
  --master "Record - <Project Name>.md" \
  --dry-run --json
```

## Live Run
Remove `--dry-run` to archive eligible `implemented` notes into `_Handoff/old/`.

## Scheduling Options
- **Cross-platform (Antigravity `/schedule`):** Create a weekly cron schedule prompting: *"Run `handoff-hygiene` against my Obsidian vault `_Handoff/` folder, summarize archived and stale draft notes, and report `ecosystem-check` status."*
- **Linux headless (`systemd --user` timer):** Add a weekly `.service` + `.timer` invoking the `ecosystem-hygiene` command above so each project keeps its own isolated timer without modifying other projects' timers.
