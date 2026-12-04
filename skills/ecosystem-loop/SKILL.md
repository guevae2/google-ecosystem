---
name: ecosystem-loop
description: Use when onboarding an Antigravity project window into the Google AI Ecosystem v2 loop, checking active registry/snapshot state in ~/.config/google-ecosystem/projects.json, publishing milestone snapshots, or starting a mid-build research detour to Gemini Notebook or Web App.
---

# Ecosystem Loop (Antigravity Workspace Coordinator)

Use this skill to auto-detect how the currently open repository connects to **Obsidian**, the **Unified Hub / Drive bridge**, and **Gemini Notebook**, and to hand off smoothly to `ecosystem-init`, `handoff-sync`, or `handoff-hygiene` without re-pasting prompt boilerplate.

## Step 1 — Detect Active Project from `projects.json` (Read-Only)
1. Read `~/.config/google-ecosystem/projects.json` (or `$ECOSYSTEM_REGISTRY_PATH`) and look up entries whose `"repo"` matches the open workspace path (or fallback to `<workspace>/.ecosystem.json`).
2. Prefer the **canonical** matching entry (the record without `"alias_of"`) so `push-snapshot` always targets a single canonical project slug rather than creating duplicate alias snapshots. Extract: `project`, `tag`, `vault`, `folder`, `handoff_mode`, optional `hub_repo`, and `notebook_id`.
3. **If NOT registered yet:**
   - **Existing live repo + existing Obsidian folder (zero files added to repo or vault):**
     Run `ecosystem-init --register-only --repo "<REPO>" --project "<PROJECT>" [--alias "<ALT_NAME>"] --tag "<TAG>" --vault "<VAULT>" [--vault-folder "<FOLDER>"] [--handoff-mode <1A-github|1A-hf|1A-cloudrun|1B>] [--hub-repo "<OWNER/REPO>"] [--notebook-id "<NOTEBOOK_ID>"]`.
   - **Brand-new project:** Follow the [`ecosystem-init`](../ecosystem-init/SKILL.md) skill.

## Step 2 — Run the v2 Loop Cleanly
Follow the detailed rules in [`handoff-sync`](../handoff-sync/SKILL.md) without duplicating or overriding them:
1. **Pull plans from GitHub / HF / Cloud Run / Drive:** When starting a planned task or asked to sync, run `handoff-sync pull` targeting the project's configured backend (`--github-repo`, `--hf-repo`, `--bucket "$HANDOFF_GCS_BUCKET" --include-inbox`, or Drive `AGY-Handoff`). Auto-tagged plans (keeping their `-YYYYMMDD-HHMM` datetime suffix) land in `<VAULT>/_Handoff/<TAG> plan - <slug>.md` (or `<handoff_dir>` such as `<repo>/.handoff/` when `--no-obsidian` is configured). Optional zero-token background sync (`Mode 1` quiet pull, or opt-in `Mode 2` review wake) is available via `handoff-sync auto-pull` and `render-schedule`.
2. **Respect existing live notes:** Never overwrite existing `Master` / `Start here` / `Diary` notes outside `_Handoff/` unless explicitly requested by the owner.
3. **Publish 1-page Snapshot after verified milestones:** Push a `<= 16 KiB` lint-clean summary via `handoff-sync push-snapshot` so Gemini Web App always reads live state on the next session, then refresh the project's Gemini Notebook (`list_sources` dedup check before `create_source` on `notebooks/<notebook_id>`).
4. **Mid-build research detour:** Upload the focused error/context Markdown source to `notebooks/<notebook_id>`, push a fresh Snapshot, and pause cleanly (`0` builder quota burned) while the user researches in Gemini Notebook / Web App.
5. **Weekly hygiene:** Defer to [`handoff-hygiene`](../handoff-hygiene/SKILL.md) (`old/` archiving, zero deletes).
