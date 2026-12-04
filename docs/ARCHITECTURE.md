# Architecture & Design Notes

Technical reference for how `google-ecosystem` is put together, where each boundary lives, and which edge cases we had to work around.

## Overview

Each tool owns one piece of the workflow so notes, code, and datasets stay separate:

- **Obsidian** stores plans, guides, records, and lessons (`_Handoff/` for incoming plans, `old/` instead of deleting files).
- **GitHub** stores code and pull requests (Obsidian only links to source files via `file://`).
- **Google Drive** holds large Colab datasets/metrics and acts as the fallback `AGY-Handoff` plan bridge.
- **Two bridges connect Antigravity:** `ecosystem-hub-mcp` (plus `handoff-sync`) pulls web plans into local Markdown / Obsidian, and `notebook-mcp-proxy` pushes specs and URLs into Gemini Notebook while refreshing tokens in the background.
- The codebase guards against eight real edge cases we hit while building it: Cloud Run reserving `/healthz`, cold starts wiping OAuth clients, timezone mismatches, local port sweepers colliding with `gcloud` login, and Obsidian note-name collisions across projects.

---

## 1. System Topology: 3 Canonical Hubs + Research Mirror

| Surface | Canonical Role | Mutability by Ecosystem | Notes |
| :--- | :--- | :--- | :--- |
| **Obsidian Vault** | Live memory: plans (`_Handoff/`), master `Record`, `Diary/`, `Lessons/`, `Guides/`, `Decisions/` | Read/Write via `ecosystem-init`, `handoff-sync`, `ecosystem-hygiene` | Source of truth for project state; links code with `file://`, never copies source files; never deletes notes (`old/`). |
| **GitHub / Local Git** | Source code, tests, Dockerfiles, skills, CI/PR branches | Standard Git / `gh` CLI | Excluded from `.gitignore`: `.venv/`, `.env*`, `.ecosystem.json`, and optional local personal build logs. |
| **Google Drive** | Heavy ML assets (`ML-Hub/{datasets,checkpoints,colab-runs}/`) & zero-server Doc bridge (`AGY-Handoff`) | Managed via Antigravity `gdrive`/`gdocs` plugins | Default `Path 1B` handoff bridge works globally with zero Cloud Run server. |
| **Gemini Notebook** | Grounded research & synthesis mirror (`notebook.google.com`) | Read & add notebooks/sources via `notebook-mcp-proxy` | `notebook.googleapis.com/mcp` exposes 7 CRUD tools (`list/get/create/update_notebook`, `list/get/create_source`); grounded chat & Audio Overviews run in the UI. |

---

## 2. Package & Module Map

### A. [`ecosystem-hub-mcp/`](../ecosystem-hub-mcp/)
Scoped FastMCP `StreamableHTTP` server (`fastmcp`, `google-cloud-storage`, `uvicorn`) + multi-hub sync CLI (`GitHub`, `Hugging Face`, `GCS`, local).

| Module | Responsibility | Key Symbols |
| :--- | :--- | :--- |
| [`server.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py) | FastMCP app factory, HTTP routes (`/health`, `/healthz`, `/mcp`), strict 9-tool registration (`4` v1 + `5` v2 Hub), ASGI middleware wiring | `create_server()`, `create_app()`, `build_backend()`, `main()` |
| [`linter.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/linter.py) | Write-time validation, `-YYYYMMDD-HHMM` suffix helper, & YAML frontmatter normalizers | `validate_filename()`, `append_datetime_suffix()`, `validate_content()`, `validate_snapshot_content()`, `validate_run_card()`, `ensure_inbox_frontmatter()`, `LintError` |
| [`storage.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/storage.py) | Scoped GCS & local `_Handoff/`, `_Inbox/`, `_Snapshots/` & `_Runs/` backends with collision-safe `old/` archiving | `LocalFilesystemBackend`, `GCSBackend`, `_archive_name()` |
| [`git_backends.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/git_backends.py) | Zero-server private GitHub (`1A-github`) & HF Dataset (`1A-hf`) `projects/<slug>/` hub backends + auto-maintained `projects/INDEX.md` | `GitHubRepoBackend`, `HFDatasetBackend`, `render_projects_index()` |
| [`auth.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/auth.py) | Fail-closed OAuth 2.1 `GoogleProvider`, persistent GCS `BaseStore` for DCR/tokens, and `ALLOWED_EMAIL` ASGI + tool guard | `GCSKeyValueStore`, `AllowedEmailMiddleware`, `check_allowed_email()`, `AuthConfig.from_env()`, `build_google_auth()` |
| [`sync.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/sync.py) | `handoff-sync` CLI (`--github-repo`, `--hf-repo`, `--bucket`, `--local-hub`) with multi-vault routing and post-sync doc check | `sync_gcs_to_local()`, `push_snapshot()`, `log_run_card()`, `run_vault_doc_check()`, `main()` |

**Key Environment Variables:**
- Storage: `HANDOFF_GCS_BUCKET` (unset → local filesystem via `HANDOFF_DIR`, defaulting to `~/Documents/Obsidian Vault/_Handoff`), `HANDOFF_GCS_PREFIX` (default `_Handoff`), `HANDOFF_GCS_INBOX_PREFIX` (`_Inbox`), `HANDOFF_GCS_SNAPSHOTS_PREFIX` (`_Snapshots`), `HANDOFF_GCS_RUNS_PREFIX` (`_Runs`), `HANDOFF_TZ` (optional `±HH:MM` or IANA zone).
- Auth (`AUTH_MODE=google` or `none`): `BASE_URL`, `OAUTH_CLIENT_ID`, `OAUTH_CLIENT_SECRET`, `JWT_SIGNING_KEY`, `ALLOWED_EMAIL`, `HANDOFF_OAUTH_PREFIX` (default `_oauth`).
- Post-sync check: `VAULT_DOC_CHECK_SCRIPT` (if set and exists, runs script; otherwise falls back to `ecosystem-check` on `PATH` or sibling `ecosystem-init/.venv`, and fails closed non-zero if neither is found).

### B. [`notebook-mcp-proxy/`](../notebook-mcp-proxy/)
Zero-token-leakage `stdio` → StreamableHTTP proxy bridging Antigravity to `https://notebook.googleapis.com/mcp` (and reusable for `https://colaboratory.googleapis.com/mcp` via `NOTEBOOK_MCP_ENDPOINT` + `NOTEBOOK_ADC_SCOPES`).

| Module | Responsibility | Key Symbols |
| :--- | :--- | :--- |
| [`token_manager.py`](../notebook-mcp-proxy/src/notebook_mcp_proxy/token_manager.py) | Thread-safe async ADC loader/refresher with naive-UTC expiry normalization and disk mtime reload | `ADCTokenManager`, `ADCAuthError`, `DEFAULT_SCOPES`, `_adc_file_mtime()` |
| [`proxy.py`](../notebook-mcp-proxy/src/notebook_mcp_proxy/proxy.py) | Line-delimited JSON-RPC `stdio` server, HTTP + SSE response handler, `Mcp-Session-Id` tracking, `x-goog-user-project` injection, `401` single-retry | `NotebookMCPProxy`, `main()` |

**Key Environment Variables:**
- `NOTEBOOK_MCP_ENDPOINT` (default `https://notebook.googleapis.com/mcp`; set `https://colaboratory.googleapis.com/mcp` for Colab Hosted MCP)
- `NOTEBOOK_ADC_SCOPES` (optional comma-separated OAuth scopes; defaults to `cloud-platform,notebook`; set `cloud-platform,colaboratory` for Colab Hosted MCP)
- `NOTEBOOK_GCP_PROJECT` (if set, sent as `x-goog-user-project` header on every upstream request)
- `NOTEBOOK_REFRESH_MARGIN_SECONDS` (default `300`)

### C. [`ecosystem-init/`](../ecosystem-init/)
Pure-stdlib runtime CLIs (`pytest` dev-only) turning a global install into clean per-project activation and maintenance.

| Module | CLI Entry Point | Responsibility |
| :--- | :--- | :--- |
| [`scaffolder.py`](../ecosystem-init/src/ecosystem_init/scaffolder.py) & [`cli.py`](../ecosystem-init/src/ecosystem_init/cli.py) | `ecosystem-init` | Validates `<TAG>` (`^[A-Z]{2,5}$`), scans whole vault for stem collisions *before* writing, creates `<repo>/.ecosystem.json`, scaffolds `<Vault>/<Project>/` + `_Handoff/old/`, and supports `--from-inbox`, `--scan-repos`, & `--register-only --alias`. |
| [`registry.py`](../ecosystem-init/src/ecosystem_init/registry.py) | `ecosystem-init` | Atomic `~/.config/google-ecosystem/projects.json` registry (`ECOSYSTEM_REGISTRY_PATH`) mapping project slugs & aliases to `<TAG>` and vault folders (zero-touch for existing repos via `--register-only`). |
| [`checker.py`](../ecosystem-init/src/ecosystem_init/checker.py) | `ecosystem-check` | Portable validator checking `[[wikilinks]]`, `file://` paths & line numbers, vault-wide duplicate basenames, banned AI model words in prose, key-like secrets, and `Status card` timestamp presence/freshness. |
| [`hygiene.py`](../ecosystem-init/src/ecosystem_init/hygiene.py) | `ecosystem-hygiene` | Scans `_Handoff/*.md` non-recursively, archives `status: implemented` notes older than `--max-age-days` (`14`) into `_Handoff/old/` (collision-safe, zero deletes), flags stale `draft` notes, and optionally invokes `check_vault_folder()`. |

### D. [`colab-helper/`](../colab-helper/), [`scripts/`](../scripts/), & [`web-skills/`](../web-skills/)
- [`colab-helper/log_run.py`](../colab-helper/log_run.py): Self-contained single-file Colab logger (`log_run()`) that validates `<= 16,384`-byte Run Cards and writes directly to GitHub/Hugging Face (`projects/<project-slug>/runs/<filename>`), GCS (`gs://<bucket>/_Runs/<project-slug>/`) via Colab ADC, and/or Drive (`<drive_dir>/<project-slug>/`).
- [`scripts/install.py`](../scripts/install.py): Cross-platform stdlib installer running `uv sync --python 3.12`, safely symlinking (or copying) `skills/` into `~/.gemini/config/skills/`, and printing the `mcp_config.json` snippet.
- [`scripts/deploy-hub.sh`](../scripts/deploy-hub.sh): Idempotent guided Cloud Run + GCS + Secret Manager deployment script (`--dry-run` supported, zero hardcoded project IDs or secrets).
- [`skills/ecosystem-loop/SKILL.md`](../skills/ecosystem-loop/SKILL.md) & [`web-skills/ecosystem-planner/SKILL.md`](../web-skills/ecosystem-planner/SKILL.md): Antigravity workspace coordinator skill and standalone Gemini Web App planner skill (isolated from Antigravity discovery).

---

## 3. Core Flows

### Flow 1 — `Path 1A` (Cloud Run Unified Hub) & `Path 1B` (Google Drive) Planning Handoff
```text
Web Planner ──► save_project_plan (OAuth 2.1 + ALLOWED_EMAIL + Lint) ──► gs://<bucket>/_Inbox/
                                                                                │
                                                           handoff-sync pull ◄──┘ (auto-tags via projects.json)
                                                                │
Web Planner ──► Google Doc in Drive AGY-Handoff ──► (Path 1B) ──┴──► Local _Handoff/ + old/
                                                                ▲
Colab / Local ──► log_run / push-snapshot ──► _Runs/ & _Snapshots/ ──► read_project_context()
```

### Flow 2 — Persistent `stdio` Proxy for Gemini Notebook
```text
Antigravity ──(stdin JSON-RPC)──► proxy.py
                                    ├─ ADCTokenManager.get_token()
                                    │    ├─ disk mtime changed or force_refresh -> reload google.auth.default
                                    │    └─ expiry <= 300s -> creds.refresh(Request()) in asyncio.to_thread
                                    └─ POST https://notebook.googleapis.com/mcp
                                         ├─ Headers: Bearer <token>, x-goog-user-project, Mcp-Session-Id
                                         └─ On HTTP 401 -> get_token(force_refresh=True) & retry once
```

---

## 4. Known Pitfalls & Fixes

| # | Trap / Failure Mode Encountered | Design Solution Implemented | Where |
| :-: | :--- | :--- | :--- |
| **1** | **Cloud Run GFE reserves `/healthz`:** Google Front End intercepted `GET /healthz` and returned `404` HTML before reaching FastMCP. | Expose `GET /health` alongside `/healthz`; monitor live readiness on `/health`. | [`server.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py#L80-L89) |
| **2** | **Cloud Run cold starts wipe DCR clients & sessions:** In-memory OAuth clients & stateful MCP sessions returned `404 Session not found` or forced re-registration after `min-instances=0` scale-to-zero. | Run with `stateless_http=True`, persist FastMCP `client_storage` in GCS `_oauth/` via `GCSKeyValueStore`, and load static `JWT_SIGNING_KEY` from Secret Manager. | [`auth.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/auth.py#L35-L112), [`server.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py#L251-L269) |
| **3** | **FastMCP `GoogleProvider` omits email claims by default:** Default `required_scopes=["openid"]` omits `email` and `email_verified`, breaking email allowlisting. | Explicitly pass `required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"]` and enforce `ALLOWED_EMAIL` in both ASGI middleware and tool handlers. | [`auth.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/auth.py#L127-L239) |
| **4** | **`google-auth` stores timezone-naive UTC `creds.expiry`:** Subtracting aware `datetime.now(timezone.utc)` raises `TypeError: can't subtract offset-naive and offset-aware datetimes`. | Normalize both timestamps via `_normalize_utc()` before checking the `300 s` refresh window. | [`token_manager.py`](../notebook-mcp-proxy/src/notebook_mcp_proxy/token_manager.py#L35-L91) |
| **5** | **`auth/notebook` scope blocked on default `gcloud` OAuth client + 7-day Testing token expiry:** Chrome showed *"This app is blocked"* with the default CLI client, and re-logging in on disk wouldn't update a long-lived `stdio` daemon. | Use a user-owned GCP Desktop OAuth client (`--client-id-file`) for `auth/notebook`, and reload `google.auth.default` automatically whenever the ADC file's mtime changes or `force_refresh=True`. | [`token_manager.py`](../notebook-mcp-proxy/src/notebook_mcp_proxy/token_manager.py#L41-L126) |
| **6** | **Local `/health` port sweepers race `gcloud`'s OAuth listener:** Any workstation daemon curling `8085–8184/health` steals `gcloud`'s single-shot callback request (`missing_code`). | Process-aware filtering (`ss -ltnp` + `/proc/<pid>/cmdline` skipping `google-cloud-sdk` / `gcloud.py`), or temporarily pause the sweeper during OAuth login. | Documented in [`WALKTHROUGH.md`](WALKTHROUGH.md) |
| **7** | **Obsidian cross-project `[[wikilink]]` hijacking:** Obsidian resolves wikilinks globally by filename stem; two notes named `Start here.md` silently collide. | Require unique `^[A-Z]{2,5}$` prefixes on all project notes and scan the whole vault case-insensitively *before* writing any file in `ecosystem-init`. | [`scaffolder.py`](../ecosystem-init/src/ecosystem_init/scaffolder.py#L65-L77) |
| **8** | **Vault hygiene scripts fail on prose AI model names, hardcoded `$HOME`, or hardcoded timezones:** Open-source portability breaks if `+08:00`, user home dirs, or hardcoded checker script paths appear in shared code. | Exempt markdown URL link targets in `MODEL_RE`, parameterize `HANDOFF_TZ` / local system TZ, `expanduser("~")`, and fall back from `VAULT_DOC_CHECK_SCRIPT` to sibling-venv / `PATH` `ecosystem-check`. | [`linter.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/linter.py#L26-L297), [`sync.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/sync.py#L330-L388) |
| **9** | **Automated Hub polling risks `inbox/` contention and wake storms:** Overlapping ticks, `BCB v1.1.0` worker tasks sharing `projects/<slug>/inbox/`, or broken plans can double-run or spam `agentapi`. | Partition consumers via `classify_inbox_consumer()`, gate polling behind `NonBlockingFileLock` + `If-None-Match` (`HTTP 304`) + `private: true` check, catch `404`/`409` races (`ConcurrentArchiveConflictError`), and consolidate Mode 2 review-first wakes per project hash in `auto-handoff.jsonl`. | [`auto_handoff.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/auto_handoff.py), [`git_backends.py`](../ecosystem-hub-mcp/src/ecosystem_hub_mcp/git_backends.py) |
