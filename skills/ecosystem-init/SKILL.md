---
name: ecosystem-init
description: Initialize per-project .ecosystem.json, register projects in projects.json for auto-tagging (including zero-touch --register-only onboarding and optional --no-obsidian plain-folder mode), and scaffold a unique-tag Obsidian project folder (including Guides/) with zero duplicate note collisions.
---

# Ecosystem Project Initializer

Use this skill whenever the user wants to activate the Google ecosystem workflow on a new project/repository (`install once globally, activate per project`) or bootstrap a new project from an unmatched `_Inbox/` plan.

## What It Creates & Updates
1. `<REPO_DIR>/.ecosystem.json` — project manifest storing `project_name`, `tag`, `obsidian_enabled`, `vault_root`, `vault_project_folder`, `handoff_dir`, `handoff_mode`, optional `hub_repo` (`<owner>/<repo>` for `1A-github` / `1A-hf`), optional `handoff_bucket`, `drive_handoff_folder`, optional `gcp_project_id`, optional `notebook_id`, and `hygiene_scheduler`. (With `--no-obsidian`, `.ecosystem.json` sets `obsidian_enabled: false` and `handoff_dir` to `<REPO_DIR>/.handoff/` with `old/`, skipping vault scaffolding.)
2. `~/.config/google-ecosystem/projects.json` (overridable via `ECOSYSTEM_REGISTRY_PATH`) — local ground-truth registry mapping `<project-slug>` → `tag`, `repo`, `obsidian_enabled`, `vault`, `folder`, `handoff_dir`, optional `handoff_mode` & `hub_repo`, enabling `handoff-sync` to auto-tag plain-name plans on landing. (`--register-only` updates only this registry with zero files created in the repo or vault.)
3. `<OBSIDIAN_VAULT>/<PROJECT_NAME>/` — standard folders and linked notes when Obsidian is enabled (`Work/`, `Diary/`, `Lessons/`, `Guides/`, `Decisions/`, `Templates/`, `old/`, `<TAG> Start here.md`, `Record - <Project>.md`, `<TAG> Files map.md`, `<TAG> Tools and access.md`).
4. `<OBSIDIAN_VAULT>/_Handoff/old/` (or `<REPO_DIR>/.handoff/old/` with `--no-obsidian`) — ensured present for plan handoffs (`1A-github`, `1A-hf`, `1A-cloudrun`, or `1B` Drive).

## Rules (Never Violate)
1. **Pick a unique 2–5 uppercase letter `<TAG>`** (`^[A-Z]{2,5}$`): scan `<OBSIDIAN_VAULT>` first so zero note basenames collide across projects. `ecosystem-init` aborts before writing if any basename collides.
2. **Never copy repository code into Obsidian:** link external files using `` `[name](file:///absolute/path)` ``.
3. **Zero secrets or AI vendor/model names in Obsidian prose:** never write tokens, keys, `.env` values, or model/vendor names (`gemini`, `claude`, `gpt-*`, `qwen*`, `deepseek`, `llama*`, etc.) in generated notes.
4. **Supported handoff modes:** `1A-github` (GitHub Hub repo, `--hub-repo`), `1A-hf` (HF Dataset hub repo, `--hub-repo`), `1A-cloudrun` (Cloud Run Hub, `--handoff-bucket`), or `1B` (Google Drive `AGY-Handoff`, global `$0` default).

## Commands
Initialize a project:
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-init \
  --repo "<TARGET_REPO_DIR>" \
  --project "<Project Name>" \
  --tag "<TAG>" \
  --vault "<OBSIDIAN_VAULT_PATH>" \
  --handoff-mode 1B
```

Zero-touch registration for an existing live repo (`--register-only`, zero files created):
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-init \
  --register-only \
  --repo "<TARGET_REPO_DIR>" \
  --project "<Project Name>" \
  --tag "<TAG>" \
  --vault "<OBSIDIAN_VAULT_PATH>" \
  --handoff-mode 1A-github \
  --hub-repo "<owner>/agy-handoff-hub"
```
*(Add `--no-obsidian --handoff-dir "<TARGET_REPO_DIR>/.handoff"` for non-Obsidian repos.)*

Bootstrap a brand-new project directly from an unmatched `_Inbox/` plan:
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-init \
  --from-inbox "<LOCAL_INBOX_PLAN_MD>" \
  --repo "<TARGET_REPO_DIR>" \
  --tag "<TAG>" \
  --vault "<OBSIDIAN_VAULT_PATH>"
```

Rebuild `projects.json` from existing `.ecosystem.json` repos:
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-init \
  --scan-repos "<WORKSPACE_ROOT>" \
  --json
```

Validate links, uniqueness, secrets, model-name hygiene, and Status card freshness:
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-check \
  --vault "<OBSIDIAN_VAULT_PATH>" \
  --folder "<OBSIDIAN_VAULT_PATH>/<Project Name>" \
  --prefix "<TAG>" \
  --master "Record - <Project Name>.md"
```

Activate **without Obsidian** (plain `<repo>/.handoff/old/` folder, `--tag` optional):
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-init \
  --repo "<TARGET_REPO_DIR>" \
  --project "<Project Name>" \
  --no-obsidian \
  --handoff-mode 1A-github \
  --hub-repo "<owner>/agy-handoff-hub"

uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-init run --frozen --python 3.12 ecosystem-check \
  --plain-folder "<TARGET_REPO_DIR>/.handoff"
```

Refresh Mode 2 `hub-watcher` grants (when Auto-Handoff is enabled):
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync render-schedule \
  --target antigravity-sidecar --wake review --install
```
*(Enable or manage **Ecosystem Hub Auto-Handoff** in `sidecar://dashboard`; never edit `~/.gemini/config/config.json` directly.)*
