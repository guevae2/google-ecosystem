---
name: handoff-hygiene
description: Weekly Obsidian _Handoff/ and plain --no-obsidian .handoff/ hygiene: archive implemented notes > 14 days old into old/ (zero deletes), flag stale drafts, and run doc checks.
---

# Weekly Handoff Hygiene

Use this skill weekly (either via Antigravity `/schedule` across Linux/macOS/Windows or via a Linux `systemd --user` timer) to keep `<OBSIDIAN_VAULT>/_Handoff/` or `<TARGET_REPO_DIR>/.handoff/` clean without ever deleting notes.

## What It Does
1. Scans `<OBSIDIAN_VAULT>/_Handoff/*.md` or `<TARGET_REPO_DIR>/.handoff/*.md` (never recurses into `old/`).
2. Moves `status: implemented` notes older than `14` days to `old/` using collision-safe timestamps (zero deletions).
3. Flags `status: draft` notes older than `14` days for owner review without moving them.
4. Runs `ecosystem-check` on the configured project folder (or `--plain-check` on `<TARGET_REPO_DIR>/.handoff/`) and fails non-zero if any broken link, duplicate note name, secret, banned model word, or stale Status card appears.

## Preview (`--dry-run`)
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-hygiene \
  --handoff-dir "<OBSIDIAN_VAULT_PATH>/_Handoff" \
  --vault "<OBSIDIAN_VAULT_PATH>" \
  --project-folder "<OBSIDIAN_VAULT_PATH>/<Project Name>" \
  --master "Record - <Project Name>.md" \
  --dry-run --json
```

## Plain-Folder Mode (`--no-obsidian`)
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-hygiene \
  --handoff-dir "<TARGET_REPO_DIR>/.handoff" \
  --plain-check \
  --dry-run --json
```
Remove `--dry-run` for the live run (moves `status: implemented` notes older than `14` days to `<TARGET_REPO_DIR>/.handoff/old/` and runs plain-folder `ecosystem-check`).

## Live Run
Remove `--dry-run` to archive eligible `implemented` notes into `_Handoff/old/`.

## Scheduling Options
- **Cross-platform (Antigravity `/schedule`):** Create a weekly cron schedule prompting: *"Run `handoff-hygiene` against my Obsidian vault `_Handoff/` folder, summarize archived and stale draft notes, and report `ecosystem-check` status."*
- **Linux headless (`systemd --user` timer):** Add a weekly `.service` + `.timer` invoking the `ecosystem-hygiene` command above so each project keeps its own isolated timer without modifying other projects' timers.
