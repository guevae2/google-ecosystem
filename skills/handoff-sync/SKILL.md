---
name: handoff-sync
description: Pull, auto-tag, lint, archive, publish snapshots (with projects/INDEX.md), run Auto-Handoff polling (auto-pull, render-schedule), inspect Hub inboxes directly (list-inbox, read-inbox), run read-only Hub CI linting (lint-hub), and sync research across GitHub Hub (1A-github), Hugging Face Hub (1A-hf), Cloud Run Hub (1A-cloudrun), Google Drive AGY-Handoff (1B), and Gemini Notebook.
---

# Handoff Sync (GitHub, HF, Cloud Run, Drive & Research Loop)

Use this skill whenever the user asks to pull, sync, publish a snapshot, log a Colab Run Card, detour to research mid-build, or refresh research notebooks.

## Rules (Never Violate)
1. **Scope isolation:** Only write synced plans into `<OBSIDIAN_VAULT>/_Handoff/` (or the project's registered `<handoff_dir>` such as `<repo>/.handoff/` when `--no-obsidian` is used). Never touch `.obsidian/` or unrelated project folders when syncing handoffs.
2. **Unique `<TAG> ` local filename prefix + datetime suffix:** Every note landed locally MUST match `^[A-Z]{2,5} [A-Za-z0-9][A-Za-z0-9 _.-]*\.md$` (e.g., `EX plan - auth-fix-20261203-2045.md`). Keep the `-YYYYMMDD-HHMM` suffix from `inbox/` so the latest plan is obvious. Remote plans are auto-tagged locally on landing via `~/.config/google-ecosystem/projects.json`.
3. **Consumer coexistence (`inbox/` routing):** Leave `handler: bcb`, `target_bot:` (unless `handler: antigravity`), `handler: manual`, and `bot_execution_id` loop-guard items untouched in Hub `inbox/` (`skipped_delegated`).
4. **Fail closed on unmatched projects:** If a remote `projects/<slug>/inbox/`, `_Inbox/`, or Drive plain-name plan has no matching valid folder in `projects.json`, NEVER invent a tag. Report the unmatched plan and guide the user through `ecosystem-init --from-inbox`.
5. **Max size:** Reject plans `> 200 KiB` (`204,800` bytes) and reject 1-page Snapshots or Colab Run Cards `> 16 KiB` (`16,384` bytes).
6. **Zero secrets:** Reject any API keys, bearer tokens, private key blocks, or `.env` secret assignments before writing.
7. **Zero AI vendor/model names in vault prose:** Strip or replace model/vendor names (`gemini`, `claude`, `gpt-*`, `qwen*`, `deepseek`, `llama*`, etc.) outside markdown link URLs with role names (`"the planner"`, `"the builder"`, `"the checker"`).
8. **Never delete:** Move prior local copies to `old/` and archive consumed remote plans to `inbox/old/` or `_Inbox/old/` (timestamped on collision).

---

## Path 1A-github — Private GitHub Hub Repo (`$0`, Recommended)
Stores each project in `projects/<project-slug>/{snapshot.md, inbox/, inbox/old/, runs/}` plus auto-maintained `projects/INDEX.md`:
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync pull \
  --github-repo "<owner>/agy-handoff-hub" \
  --dest "<OBSIDIAN_VAULT_PATH>/_Handoff" \
  --status approved \
  --doc-check
```
*(Uses `GITHUB_TOKEN`, `GH_TOKEN`, or `gh auth token`.)*

---

## Path 1A-hf — Private Hugging Face Dataset Repo (`$0`)
Same `projects/<project-slug>/` + `projects/INDEX.md` layout in a private HF Dataset repo with 1-click Chrome OAuth:
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync pull \
  --hf-repo "<owner>/agy-handoff-hub" \
  --dest "<OBSIDIAN_VAULT_PATH>/_Handoff" \
  --status approved \
  --doc-check
```
*(Uses `HF_TOKEN`, `HUGGING_FACE_HUB_TOKEN`, or `~/.cache/huggingface/token`.)*

---

## Path 1A-cloudrun — Optional Cloud Run Hub (`_Inbox/`, `_Snapshots/`, `_Runs/`)
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync pull \
  --bucket "$HANDOFF_GCS_BUCKET" \
  --dest "<OBSIDIAN_VAULT_PATH>/_Handoff" \
  --status approved \
  --include-inbox \
  --doc-check
```

---

## Path 1B — Pull from Google Drive (`AGY-Handoff`, `$0` Global Fallback)
1. Locate `AGY-Handoff` using the connected `gdrive` plugin CLI.
2. List matching Google Docs (`<TAG> plan - <slug>` OR plain-name `<Project Name> - <Title>`).
3. If plain-name, resolve `<TAG>` from `~/.config/google-ecosystem/projects.json` (fail closed if unmatched and offer `ecosystem-init --from-inbox`).
4. Export Markdown via `gdocs` / `gdrive`, normalize frontmatter (`status`, `updated`, `source: gdocs-bridge`), strip secrets and banned model words in prose.
5. Ensure `<OBSIDIAN_VAULT>/_Handoff/old/` exists, archive any changed local copy first, and write `<TAG> plan - <slug>.md`.
6. Run `ecosystem-check` (or `VAULT_DOC_CHECK_SCRIPT`) and confirm zero issues before implementing.

---

## Publish Live 1-Page Project Snapshot (`push-snapshot`)
After verified builds or milestones, write a concise `<= 16 KiB` status/decisions/metrics summary (no raw code walls, secrets, or banned prose model words) and push it so web planning chats see live project state (on GitHub/HF hubs, this also updates `projects/INDEX.md`):
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync push-snapshot \
  --github-repo "<owner>/agy-handoff-hub" \
  --project "<Project Name>" \
  --tag "<TAG>" \
  --file "<SNAPSHOT_MD_PATH>" \
  --git-sha "$(git rev-parse --short HEAD)"
```
*(Swap `--github-repo` for `--hf-repo <owner>/agy-handoff-hub` or `--bucket "$HANDOFF_GCS_BUCKET"` according to the project's `handoff_mode` in `projects.json`.)*

---

## Log Colab Run Cards (`log-run`)
To mirror a local JSON metrics card to your active hub (`--github-repo`, `--hf-repo`, or `--bucket`):
```bash
uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync log-run \
  --github-repo "<owner>/agy-handoff-hub" \
  --file "<RUN_CARD_JSON_PATH>"
```

---

## Mid-Build Research Detour & Notebook Refresh (`gemini-notebook`)
1. **Mid-build detour (when stuck coding):**
   - Upload the active dilemma, error trace, and relevant design summary to the project's research notebook via `list_sources` (deduplicate by title) + `create_source` (`mimeType: "text/markdown"`).
   - Run `handoff-sync push-snapshot` against the project's configured hub so web chat has live context too.
   - Stop calling builder tools (`0` builder quota used while waiting). Tell the user to open `notebook.google.com` (or attach the notebook in the web chat) and either paste back a short takeaway or save a new `-YYYYMMDD-HHMM.md` plan to pull via `handoff-sync pull`.
2. **Post-build Notebook refresh:**
   - Call `list_sources` on the project's `notebook_id` and check `displayName` case-insensitively before calling `create_source` so repeated builds do not pile up duplicate source entries.

---

## Auto-Handoff (v1.2.1, $0 Zero-Token Polling, Strict Read-Only Mode 2 & Direct Hub Reads)
- **Read-only direct Hub inspection (no Obsidian required):**
  ```bash
  uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync list-inbox --github-repo "<owner>/agy-handoff-hub"
  uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync read-inbox --github-repo "<owner>/agy-handoff-hub" --project "<slug>" --latest
  ```
- **Mode 1 (`--wake none`, default quiet pull) vs. Mode 2 (`--wake review`, opt-in read-only review wake):**
  ```bash
  # Dry-run check (supports --wake review and optional --registry "<PATH>")
  uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync auto-pull --wake none --dry-run

  # Mode 1: quiet auto-pull Antigravity sidecar
  uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync render-schedule --target antigravity-sidecar --wake none --install

  # Mode 2: opt-in read-only review wake (also supports --target systemd|launchd|task-scheduler and --registry "<PATH>")
  uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync render-schedule --target antigravity-sidecar --wake review --install
  ```
  - **Dual-ETag `HTTP 304` idle ticks:** Both repo privacy checks (`repo:<owner/repo>`) and tree checks cache ETags in `~/.config/google-ecosystem/state/etags.json` (`0600`, atomic write), spending `0` AI tokens and `0` GitHub rate-limit points when idle while still failing closed if the Hub ever becomes public.
  - **Strict read-only Mode 2 permissions:** `render-schedule --target antigravity-sidecar --wake review` emits `agent_permissions.access_grants` containing `read_file(<abs_dir>)` ONLY (`0` `workspace_uris`, `0` write/shell grants), consolidates new approved plans into `1` review-first `agentapi new-conversation` per project, and passes the resolved `<repo>` + `<repo>/AGENTS.md` (if present) with explicit no-shell/no-edit instructions so the woken chat only summarizes the plan and waits for user approval.
  - **Manual enable & grant refresh:** After `--install`, enable **Ecosystem Hub Auto-Handoff** in Antigravity's Automations dashboard (`sidecar://dashboard`) — NEVER flip `"enabled": true` in `~/.gemini/config/config.json` programmatically. Re-run `render-schedule --target antigravity-sidecar --wake review --install` after registering a new repo so its read-only grant is added.
- **Read-only Hub CI linter:**
  ```bash
  uv --directory <PATH_TO_ECOSYSTEM_REPO>/ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync lint-hub --hub-root .
  ```
  *(In GitHub Actions [`docs/templates/hub-inbox-lint.yml`](../../docs/templates/hub-inbox-lint.yml), where the Hub repo is `.` and the linter is cloned into `_ge-linter`, run `uv run --project _ge-linter/ecosystem-hub-mcp --frozen --python 3.12 handoff-sync lint-hub --hub-root .` so cwd stays on the Hub root.)*
