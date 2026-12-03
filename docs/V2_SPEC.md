# Unified Hub MCP & Closed-Loop Ecosystem — v2 Specification

- **Status:** Implemented & Verified (`106/106` tests passing across `ecosystem-hub-mcp` `69`, `notebook-mcp-proxy` `12`, `ecosystem-init` `25`)
- **Target Packages:** `ecosystem-hub-mcp`, `ecosystem-init`, `skills/`, plus `colab-helper/` and `scripts/`
- **Baseline:** v1 (`41/41` passing unit/integration tests across the 3 standalone Python `3.12` packages) → v2 Verified (`106/106`)

---

## 1. Assumptions

- Local workstation runs Python `>=3.12,<3.14` managed by `uv`, Git, and Antigravity with `ecosystem-init`, `handoff-sync`, and `handoff-hygiene` skills installed.
- v1 invariants remain intact until explicitly amended: `notebook-mcp-proxy` uses strict Google ADC (`google.auth.default()` only, zero Antigravity session reads), Obsidian folders enforce whole-vault case-insensitive basename uniqueness, and notes are archived to `old/` rather than deleted.
- Users choosing the **Unified Hub MCP** path have a Google Cloud project with billing linked, Cloud Run + Secret Manager + GCS enabled, a Web OAuth Client (with their email under Test Users if in Testing mode), and Gemini Web App Developer Mode connectors enabled.
- Users without Developer Mode connectors or a GCP project continue using the **`$0` Google Drive (`AGY-Handoff`) bridge** with zero cloud infrastructure.
- Google Colab runs authenticate interactively via `google.colab.auth.authenticate_user()` (zero static service-account keys) and store multi-megabyte datasets/weights in Google Drive `ML-Hub/`.
- Local Markdown files live under `<OBSIDIAN_VAULT>` (or any plain local Markdown directory) and repos carry a `.ecosystem.json` manifest created by `ecosystem-init`.

---

## 2. Context & Scope

### Problem
1. Starting a plan in Gemini Web App forces the user to remember a 2–5 letter project `<TAG>` and breaks when no local project folder exists yet.
2. Gemini Web App starts every session with zero visibility into local project status or recent Colab GPU scores, while finished post-build docs stay outside Gemini Notebook until manually pushed.

### Outcome
- Users save plans from Gemini Web App (or Google Drive `AGY-Handoff`) using **plain project names**, read **1-page Live Project Snapshots** (`<= 16,384` bytes) and up to `10` **Colab Run Cards** (`<= 16,384` bytes) inside web chat, auto-tag plans locally on landing, and push finished docs back to Gemini Notebook in one loop.
- Cloud infrastructure cost remains `$0` to `~$0.12/month` on Always-Free Cloud Run (`min-instances=0`) + GCS + 2 Secret Manager secrets.

### In-Scope
- Extending `ecosystem-hub-mcp` GCS/local storage into 4 isolated prefixes (`_Handoff/`, `_Inbox/`, `_Snapshots/`, `_Runs/`) within the existing bucket/directory.
- Adding 5 bounded v2 MCP tools (`list_projects`, `read_project_context`, `save_project_plan`, `read_project_plan`, `archive_project_plan`) alongside the 4 existing v1 tools (`9` tools total, zero delete/shell tools).
- Local user registry (`~/.config/google-ecosystem/projects.json`) updated by `ecosystem-init` and read by `handoff-sync pull` for deterministic auto-tagging and `--from-inbox` new-project bootstrap.
- `handoff-sync push-snapshot` and `handoff-sync log-run` CLIs.
- Antigravity skill updates (`handoff-sync`, `ecosystem-init`) for Drive plain-name auto-tagging and Notebook source refresh via `notebook-mcp-proxy` (`create_source` deduplicated by title).
- Copyable `colab-helper/log_run.py` module and guided `scripts/deploy-hub.sh` Cloud Run installer.

### Out-of-Scope
- Replacing local `.ecosystem.json` or writing directly to the user's Obsidian vault over HTTP (Cloud Run never touches local disk directly).
- Mutating `_Snapshots/` or `_Runs/` from web-chat MCP tools (snapshots and run cards are read-only from Gemini Web App).
- Storing datasets, weights, binaries, or files `> 204,800` bytes in GCS `_Handoff/`/`_Inbox/` or Obsidian.
- Writing directly to consumer NotebookLM web UI or scraping any browser interface.
- Cross-user / multi-tenant sharing (`ALLOWED_EMAIL` remains a strict single-owner allowlist).

---

## 3. Flows

### Default Closed-Loop Happy Path (Unified Hub MCP)
1. **Research → Plan:** User attaches an up-to-date Gemini Notebook inside Gemini Web App and calls `read_project_context(project="Recipe App", include_runs=3)` via the Cloud Run `/mcp` connector.
   - *Branch — No project yet:* `read_project_context` returns `snapshot: null`, `recent_runs: []`, `pending_inbox_plans: []`; user drafts a greenfield plan directly.
   - *Branch — Stale snapshot (`snapshot_age_hours > 168`):* Tool returns `is_stale: true` alongside `snapshot`; Gemini Web App warns the user before relying on older state.
   - *Branch — OAuth `403` or missing email claim:* `AllowedEmailMiddleware` rejects the call with HTTP `403` before reaching any tool handler.
2. **Save by Plain Name:** User approves the plan; Gemini Web App calls `save_project_plan(project="Recipe App", title="Grocery list", content=..., status="approved")`.
   - *Branch — Linter rejection (secret, banned AI model word in prose, `> 204,800` bytes, or invalid slug):* Server returns a structured `LintError` message (`status` remains unsaved) without writing any GCS object.
   - *Branch — `$0` Google Drive starter mode (Developer Mode unavailable or user prefers `$0`):* User clicks **Export to Docs** in Gemini Web App, moves the Doc into `AGY-Handoff` named `Recipe App - Grocery list`, and skips GCS completely.
3. **Sync & Auto-Tag on Workstation:** Antigravity (or user) runs `handoff-sync pull --bucket "$HANDOFF_GCS_BUCKET" --include-inbox` (or runs `handoff-sync` on `AGY-Handoff` in Drive mode).
   - *Match found in `projects.json`:* `handoff-sync` stamps `<TAG> plan - grocery-list.md`, normalizes frontmatter (`status`, `updated`, `source`), runs `linter.py`, archives any changed local note to `_Handoff/old/`, writes to `<Vault>/_Handoff/`, and archives `_Inbox/<project-slug>__<title-slug>.md` to `_Inbox/old/`.
   - *Branch — Unmatched project (new idea or renamed repo):* `handoff-sync pull` leaves `_Inbox/` untouched, emits `"unmatched_projects": [...]`, and exits cleanly (`0`) with the exact bootstrap command (`ecosystem-init --from-inbox <file>`). User confirms tag + folder once; `ecosystem-init` runs whole-vault duplicate basename checks before creating anything and archives the consumed `_Inbox/` item to `_Inbox/old/`.
   - *Branch — Corrupted remote note fails local re-lint:* `handoff-sync pull` adds the item to `rejected[]` and aborts writing it to disk.
4. **Build & Ship:** Antigravity implements the feature in the local repo and creates commits/PRs on GitHub (or configured Git remote).
   - *Branch — Mid-build research detour (separate quota):* Antigravity uploads the active dilemma/error/docs via `gemini-notebook` `create_source` (`text/markdown`) and runs `handoff-sync push-snapshot`, then pauses (`0` Antigravity quota consumed). User researches in `notebook.google.com` or attaches the notebook in Gemini Web App; because `notebook.googleapis.com/mcp` has no query/push-back tool, the user returns the decision either by pasting a short answer directly into the open Antigravity chat or by saving a full plan revision via `save_project_plan` (or `AGY-Handoff`) and running `handoff-sync pull --include-inbox`.
5. **Publish Snapshot & Refresh Notebook:** After verification passes, Antigravity runs `handoff-sync push-snapshot` (`<= 16,384` bytes → `_Snapshots/<project-slug>.md`, archiving prior snapshot to `_Snapshots/old/`) and pushes updated Markdown docs/summaries into Gemini Notebook via `notebook-mcp-proxy` (`list_sources` check by exact title, then `create_source` if absent or updated).
   - *Branch — Notebook proxy token expired (`401` / 7-day Testing refresh):* `ADCTokenManager` reloads ADC disk mtime / refreshes `< 300 s` window and retries once; if still unauthorized, reports actionable `gcloud auth application-default login` command without crashing `stdio` framing.
6. **Colab GPU Run:** User runs a notebook on Google Colab; datasets/checkpoints write to Google Drive `ML-Hub/`, and the 10-line `log_run()` call validates metrics and writes a `<= 16,384`-byte JSON Run Card to `gs://<bucket>/_Runs/<project-slug>/<ts>-<run-id>.json`.
   - *Branch — No GCS access in Colab (`$0` Drive-only mode):* `log_run(drive_dir=...)` writes the identical validated JSON Run Card to `MyDrive/ML-Hub/colab-runs/<project-slug>/` instead; `handoff-sync log-run` can ingest it locally into Obsidian or GCS later.
7. **Weekly Hygiene:** `ecosystem-hygiene` moves `status: implemented` notes older than `14` days from `_Handoff/` into `_Handoff/old/`, flags stale drafts, and runs `ecosystem-check`.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
| :--- | :---: | :--- | :--- |
| `FR-V2-01` | **P0** | The server MUST preserve all 4 v1 tools (`list_handoff_notes`, `read_handoff_note`, `save_handoff_note`, `archive_handoff_note`) and v1 `_Handoff/` storage semantics without breaking changes. | All 27 existing `ecosystem-hub-mcp` unit/integration tests pass unmodified after v2 additions. |
| `FR-V2-02` | **P0** | `create_server()` MUST expose strictly 9 tools (`4` v1 + `5` v2), expose zero delete or shell execution tools, and enforce `check_allowed_email()` plus `AllowedEmailMiddleware` on every request when `auth` is configured. | Tool registry assertion lists exactly 9 expected names; unauthenticated or wrong-email calls return HTTP `403` / `AuthError`. |
| `FR-V2-03` | **P0** | `save_project_plan` MUST accept `project`, `title`, `content`, `status`, and `source`, slugify `project` and `title` deterministically (`^[a-z0-9][a-z0-9-]{0,63}$`), enforce `validate_content()` (`<= 204,800` bytes, secret-free, zero banned AI model words in prose), inject `project` and `title` into YAML frontmatter, and write to `_Inbox/<project-slug>__<title-slug>.md`. | Valid call stores linted Markdown in `_Inbox/`; secrets, banned prose words, traversal strings (`..`, `/`), or empty slugs raise `LintError` with zero writes. |
| `FR-V2-03b` | **P0** | `read_project_plan` and `archive_project_plan` MUST allow reading back `_Inbox/<project-slug>__<title-slug>.md` across sessions and moving cancelled/outdated `_Inbox/` drafts into `_Inbox/old/` using collision-safe naming (zero deletes). | Roundtrip read returns saved Markdown; double archiving the same plan preserves both files in `_Inbox/old/`; missing plan raises `FileNotFoundError`. |
| `FR-V2-04` | **P0** | `list_projects` MUST aggregate unique `project-slug` values across `_Snapshots/`, `_Inbox/`, and `_Runs/` and return sorted metadata summaries (`project`, `has_snapshot`, `snapshot_updated`, `pending_plans`, `run_count`) without returning raw secrets or full note bodies. | Calling `list_projects()` across mixed populated prefixes returns deterministically sorted summaries with accurate counts and `snapshot_updated` timestamps. |
| `FR-V2-05` | **P0** | `read_project_context` MUST return the active snapshot from `_Snapshots/<project-slug>.md` (or `None`), compute `snapshot_age_hours` and `is_stale` (`snapshot_age_hours > 168.0`), return the `N` newest `_Runs/<project-slug>/*.json` Run Cards clamped to `0 <= N <= 10`, and list `pending_inbox_plans`. | Returns exact payload shape when snapshot exists, when snapshot is missing (`None`, `is_stale: null`), when `snapshot_age_hours > 168`, and clamps `include_runs > 10` to `10`. |
| `FR-V2-06` | **P0** | `ecosystem-init` MUST register each initialized project in `~/.config/google-ecosystem/projects.json` (overridable via `ECOSYSTEM_REGISTRY_PATH`), and `handoff-sync pull --include-inbox` MUST match `_Inbox/` plans against the registry, stamp `<TAG> plan - <title-slug>.md`, re-lint, write to local `_Handoff/` (archiving prior local file to `_Handoff/old/`), and archive the consumed `_Inbox/` object to `_Inbox/old/`. | Matched `_Inbox/` plan lands in `<Vault>/_Handoff/<TAG> plan - <title-slug>.md` with `source` preserved, prior local copy moved to `_Handoff/old/`, and `_Inbox/` source moved to `_Inbox/old/`. |
| `FR-V2-07` | **P0** | When an `_Inbox/` plan's project has no matching registry entry (or its registered `folder`/`vault` path no longer exists on disk), `handoff-sync pull --include-inbox` MUST NOT invent a `<TAG>` or write to `_Handoff/`; it MUST leave `_Inbox/` untouched and report the plan under `unmatched_projects`. | Unmatched or broken-path registry test produces zero files in `_Handoff/`, keeps `_Inbox/` object intact, and emits actionable `unmatched_projects` entry. |
| `FR-V2-08` | **P0** | `handoff-sync push-snapshot` MUST validate snapshot prose/size (`<= 16,384` bytes, secret-free, model-word-free), normalize frontmatter (`project`, `tag`, `updated`, `git_sha`, `source: "antigravity"`), archive any existing `_Snapshots/<project-slug>.md` to `_Snapshots/old/`, and upload the new snapshot. | Valid `<= 16,384`-byte snapshot lands in `_Snapshots/<project-slug>.md` with previous snapshot moved to `_Snapshots/old/`; oversized (`> 16,384` B) or secret-containing input exits non-zero with zero remote writes. |
| `FR-V2-09` | **P0** | `colab-helper/log_run.py` MUST validate Run Card fields (`project`, `run_id`, numeric `metrics`, optional `drive_url`, secret-free `notes`), enforce serialized JSON `<= 16,384` bytes, authenticate solely via ADC / `google.colab.auth` (zero hardcoded credentials), and write to `gs://<bucket>/_Runs/<project-slug>/<ts>-<run-id>.json` OR `<drive_dir>/<project-slug>/<ts>-<run-id>.json` (e.g., `drive_dir="/content/drive/MyDrive/ML-Hub/colab-runs"`). | Unit tests verify JSON schema validation, `> 16,384`-byte rejection, secret rejection in `notes`, non-numeric metric rejection, and both GCS-mocked and local Drive output files. |
| `FR-V2-10` | **P1** | `ecosystem-init` MUST support `--from-inbox <local_plan_file>` and `--scan-repos <root_dir>` so a user can scaffold a brand-new project directly from an unmatched `_Inbox/` plan (after running whole-vault basename collision checks and preflight content linting) or rebuild `projects.json` from existing `.ecosystem.json` repos. | `--from-inbox` creates `.ecosystem.json` + `<Vault>/<Project>/` only if collision-free and clean, promotes the plan into `_Handoff/<TAG> plan - <title>.md`, and refreshes `projects.json`. |
| `FR-V2-11` | **P1** | The `handoff-sync` Antigravity skill MUST support plain-project-name Google Docs in `AGY-Handoff` (resolving `<TAG>` via `projects.json`, stripping secrets and AI model names, writing `<TAG> plan - <slug>.md` to `_Handoff/`). | Skill doc defines exact plain-name Drive sync steps, passes `ecosystem-check` parity, and triggers zero PII/model-word violations. |
| `FR-V2-12` | **P1** | The `handoff-sync` workflow SHOULD refresh Gemini Notebook via `notebook-mcp-proxy` after snapshot publication by calling `list_sources` and skipping/updating duplicate source titles rather than creating duplicate copies on every build. | Documented procedure + test/check verifies title-based deduplication lookup before calling `create_source`. |
| `FR-V2-13` | **P1** | `scripts/deploy-hub.sh` MUST automate enabling required GCP APIs, creating/verifying the private GCS bucket (`UBLA + PAP`), provisioning Secret Manager secrets (`oauth-client-secret`, `jwt-signing-key`), and running `gcloud run deploy` (`--min-instances=0`) idempotently without storing personal defaults in the repo. | `bash -n scripts/deploy-hub.sh` exits `0`; dry-run / inspection confirms `CLOUDSDK_METRICS_REQUEST_ATTRIBUTION` discipline and zero hardcoded emails/project IDs. |
| `FR-V2-14` | **P2** | `handoff-sync` MAY optionally append verified Colab Run Cards into a configured Google Sheet via Antigravity's `gsheets` plugin for tabular comparison. | Optional flag/doc documented cleanly without making `gsheets` a hard dependency. |

---

## 5. Technical Contracts

### A. GCS Bucket & Storage Prefix Layout (Single Bucket `HANDOFF_GCS_BUCKET`)

| Prefix | Ownership | Mutability from Web MCP | Filename Format | Size Cap |
| :--- | :--- | :---: | :--- | :---: |
| `_Handoff/` & `_Handoff/old/` | v1 & auto-tagged plans | Read / Write / Archive | `<TAG> <name>.md` | `204,800` B |
| `_Inbox/` & `_Inbox/old/` | v2 plain-name web plans | Read / Write / Archive | `<project-slug>__<title-slug>.md` | `204,800` B |
| `_Snapshots/` & `_Snapshots/old/` | 1-page live state written by `handoff-sync push-snapshot` | **Read-Only** | `<project-slug>.md` | `16,384` B |
| `_Runs/<project-slug>/` | Immutable Colab Run Cards written by Colab/Drive CLI | **Read-Only** | `<YYYYMMDDTHHMMSSZ>-<run-id>.json` | `16,384` B |
| `_oauth/` | FastMCP OAuth 2.1 DCR clients & refresh tokens | Internal ASGI auth | FastMCP `GCSKeyValueStore` keys | `65,536` B |

### B. Data Schemas

#### 1. Local Project Registry (`~/.config/google-ecosystem/projects.json`, override `ECOSYSTEM_REGISTRY_PATH`)
```json
{
  "version": 1,
  "projects": {
    "recipe-app": {
      "project": "Recipe App",
      "tag": "RA",
      "repo": "/abs/path/to/recipe-app",
      "vault": "/abs/path/to/Obsidian Vault",
      "folder": "/abs/path/to/Obsidian Vault/Recipe App",
      "notebook_id": null,
      "updated_at": "2026-12-02T12:00:00Z"
    }
  }
}
```

#### 2. `_Inbox/` Markdown Frontmatter
```yaml
---
project: Recipe App
project_slug: recipe-app
title: Grocery list
status: approved
updated: 2026-12-02 20:40 +08:00
source: web-planner
---
```

#### 3. `_Snapshots/` Markdown Frontmatter
```yaml
---
project: Recipe App
project_slug: recipe-app
tag: RA
git_sha: 43f23ff
status: active
updated: 2026-12-02 20:45 +08:00
source: antigravity
---
```

#### 4. Colab Run Card JSON (`_Runs/<project-slug>/<YYYYMMDDTHHMMSSZ>-<run-id>.json`)
```json
{
  "version": 1,
  "project": "Recipe App",
  "project_slug": "recipe-app",
  "run_id": "baseline-lora-r16",
  "created_at": "2026-12-02T12:45:00Z",
  "metrics": {
    "eval_loss": 0.412,
    "accuracy": 0.918,
    "tokens_per_sec": 142.5
  },
  "drive_url": "https://drive.google.com/drive/folders/...",
  "notes": "2 epochs, batch size 16; weights stored in ML-Hub checkpoints."
}
```

### C. MCP & CLI Interfaces

#### 1. New MCP Tools (`ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py`)
```python
def save_project_plan(
    project: str,
    title: str,
    content: str,
    status: Literal["draft", "approved"] = "draft",
    source: str = "web-planner",
) -> dict[str, str]:
    # Returns: {"saved": "_Inbox/recipe-app__grocery-list.md", "project_slug": "recipe-app", "status": "approved", "backend": "gcs"}

def read_project_plan(
    project: str,
    title: str,
) -> str:
    # Returns: full Markdown content of _Inbox/<project-slug>__<title-slug>.md

def archive_project_plan(
    project: str,
    title: str,
) -> dict[str, str]:
    # Returns: {"archived_to": "old/recipe-app__grocery-list.md", "project_slug": "recipe-app", "backend": "gcs"}

def list_projects() -> list[dict[str, object]]:
    # Returns: [{"project": "recipe-app", "has_snapshot": True, "snapshot_updated": "2026-12-02 20:45 +08:00", "pending_plans": 1, "run_count": 3}]

def read_project_context(
    project: str,
    include_runs: int = 3,
) -> dict[str, object]:
    # Returns: {
    #   "project": "recipe-app",
    #   "snapshot": "...markdown..." | None,
    #   "snapshot_updated": "2026-12-02 20:45 +08:00" | None,
    #   "snapshot_age_hours": 4.2 | None,
    #   "is_stale": False | None,
    #   "recent_runs": [ ...up to 10 Run Card dicts, newest first... ],
    #   "pending_inbox_plans": ["recipe-app__grocery-list.md"]
    # }
```

#### 2. Extended CLI Commands
- `handoff-sync pull --bucket <B> [--dest <DIR>] [--include-inbox] [--registry <PATH>] [--tag <TAG>] [--status approved|draft|implemented|all] [--doc-check] [--dry-run]`
  - Prints JSON report including `synced`, `unchanged`, `skipped_status`, `rejected`, `archived_previous`, `inbox_auto_tagged`, `inbox_archived`, `unmatched_projects`. Exit code `0` unless doc check fails (`1`) or fatal CLI/auth error (`2`).
- `handoff-sync push-snapshot --project <NAME> --tag <TAG> --file <PATH> [--bucket <B>] [--git-sha <SHA>] [--dry-run]`
  - Prints JSON `{"pushed": "_Snapshots/<slug>.md", "archived_previous": ..., "bytes": ...}`. Non-zero exit on `LintError` (`> 16,384` B, secrets, banned model words).
- `ecosystem-init ... [--from-inbox <FILE>] [--scan-repos <ROOT>] [--registry <PATH>]`
  - Updates `projects.json` atomically (`tempfile` + `os.replace`) after whole-vault collision check succeeds.

### D. State Transitions
```text
_Inbox Plan:
  [draft] --(save_project_plan status="approved")--> [approved]
    --(handoff-sync pull --include-inbox + registry match)--> [synced_to_local:_Handoff/<TAG>...] + [archived:_Inbox/old/...]
    --(14d after implemented via ecosystem-hygiene)--> [archived:_Handoff/old/...]

Project Snapshot:
  [absent] --(handoff-sync push-snapshot)--> [active:_Snapshots/<slug>.md]
    --(next push-snapshot)--> prior copy moved to _Snapshots/old/<slug> (<ts>).md; new copy active

Colab Run Card:
  [validated JSON <= 16,384 B] --> [immutable:_Runs/<slug>/<ts>-<run_id>.json]  (never overwritten or deleted)
```

---

## 6. Non-Functional Requirements

| Category | Quantified Constraint |
| :--- | :--- |
| **MCP Warm Latency** | `list_projects` and `read_project_context` (`<= 10` runs) MUST complete in `<= 1,000 ms` p95 on GCS and `<= 50 ms` on local backend. |
| **Cloud Run Cold Start** | `--min-instances=0` cold start MUST stay `<= 5,000 ms`; `/health` MUST return HTTP `200` JSON. |
| **Payload Limits** | `_Handoff/` and `_Inbox/` notes MUST be `<= 204,800` bytes; `_Snapshots/` notes MUST be `<= 16,384` bytes; `_Runs/*.json` Run Cards MUST be `<= 16,384` bytes. |
| **Read Bounding** | `read_project_context(..., include_runs)` MUST clamp `include_runs` to `[0, 10]` to keep Gemini Web App context bounded. |
| **Auth & Access Control** | `100%` of MCP HTTP requests and all `9` tools MUST enforce Google OAuth 2.1 + `ALLOWED_EMAIL` check (`AUTH_MODE=google`). `0` unauthenticated writes. |
| **Data Safety & Hygiene** | `0` delete tools exposed on MCP; `100%` of replaced notes/snapshots archived via collision-safe `_archive_name()`; `0` secrets, `0` banned AI model words in Markdown prose, `0` hardcoded personal PII/paths in repo. |
| **Infrastructure Cost** | Cloud Run + GCS + 2 Secret Manager secrets MUST stay within `$0`–`~$0.12/mo` under single-user usage. |

---

## 7. Failure Modes & Rollback

| Failure Scenario | Detection | Handling | Recovery / Rollback |
| :--- | :--- | :--- | :--- |
| **Secret or banned model word in web plan or snapshot** | `linter.py` regex hit (`SECRET_PATTERNS` / `MODEL_RE`) | Reject call immediately with `LintError`, zero GCS write, return explicit reason to chat/CLI. | User strips secret/model name and retries; prior GCS files untouched. |
| **Unmatched or stale local project during inbox pull** | Missing slug in `projects.json` or `not os.path.exists(entry["folder"])` | Skip `_Handoff/` write, keep `_Inbox/` file intact, report under `unmatched_projects`. | User runs `ecosystem-init --scan-repos` or `ecosystem-init --from-inbox <file>`. |
| **Stale Project Snapshot (`> 7 days` / `168 h`)** | `snapshot_age_hours > 168.0` computed in `read_project_context()` | Return `"is_stale": True` flag alongside snapshot content so Gemini Web App alerts user. | Run `handoff-sync push-snapshot` from Antigravity to refresh `_Snapshots/`. |
| **GCS transient 5xx / timeout or Colab offline** | `google.cloud.exceptions` / network error | Return structured error without mutating local files; Colab `log_run()` supports `drive_dir` fallback. | Retry `handoff-sync pull` / `push-snapshot`; ingest Drive `ML-Hub/colab-runs/` JSON when online. |
| **Cloud Run cold start wipes in-memory OAuth state** | New container instance receives existing Bearer/DCR client | Existing `GCSKeyValueStore` under `_oauth/` + Secret Manager `JWT_SIGNING_KEY` restores OAuth seamlessly. | No manual re-login needed. |
| **Breaking regression on live Cloud Run after M1 deploy** | `/health` != `200`, `401`/`403` lockout, or v1 `save_handoff_note` failure | **Trigger Abort Criteria immediately.** | Route `100%` Cloud Run traffic back to prior healthy revision (`gcloud run services update-traffic --to-revisions=<previous-healthy-revision>=100`). |

### Abort Criteria (Stop & Roll Back)
Rollout MUST halt immediately and revert to the v1 Cloud Run revision + v1 branch if ANY of the following occur:
1. Any of the 41 existing v1 `pytest` tests fails after v2 edits and cannot be fixed without breaking v1 contracts.
2. Any secret, OAuth credential, or cross-email request bypasses `AllowedEmailMiddleware` or `linter.py`.
3. `vault_doc_check.py` / `ecosystem-check` reports broken links, duplicate note names, banned prose model words, or key-like strings on generated/synced notes.

---

## 8. Verification Plan

Every **P0** (`FR-V2-01`..`FR-V2-09`) and **P1** (`FR-V2-10`..`FR-V2-13`) requirement maps to a concrete proof below:

| Requirement ID | Proof Method | Command or Test Step | Expected Result |
| :--- | :--- | :--- | :--- |
| `FR-V2-01` | Regression suite | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest -v` | Existing 27 v1 tests pass `100%` unmodified. |
| `FR-V2-02` | Unit test (tool registry + ASGI auth) | `pytest tests/test_v2_hub.py -k "tool_surface or allowed_email"` | Exactly 9 tools exposed (`0` delete/shell); wrong email returns HTTP `403`. |
| `FR-V2-03` | Unit test (`save_project_plan`) | `pytest tests/test_v2_hub.py -k "save_project_plan"` | Valid plan writes `_Inbox/<proj>__<title>.md`; bad slug/secret/model word/`>204800` B raises `LintError`. |
| `FR-V2-03b` | Unit test (`read_project_plan` + `archive_project_plan`) | `pytest tests/test_v2_hub.py -k "read_and_archive_project_plan"` | Roundtrip read succeeds; repeated archives preserve both copies in `_Inbox/old/`. |
| `FR-V2-04` | Unit test (`list_projects`) | `pytest tests/test_v2_hub.py -k "list_projects"` | Aggregates `_Snapshots/`, `_Inbox/`, `_Runs/` sorted cleanly with accurate counts. |
| `FR-V2-05` | Unit test (`read_project_context`) | `pytest tests/test_v2_hub.py -k "read_project_context"` | Returns snapshot, computes `is_stale` (`True` at `>168h`), clamps runs to `10`. |
| `FR-V2-06` | Integration test (registry + `pull --include-inbox`) | `uv --directory ecosystem-init run --python 3.12 pytest -v` + `pytest tests/test_sync_v2.py -k "auto_tag"` | Registry records project; matched `_Inbox/` lands as `<TAG> plan - ...md` in `_Handoff/`, old file moves to `_Handoff/old/`, `_Inbox/` moves to `_Inbox/old/`. |
| `FR-V2-07` | Unit test (unmatched/missing path) | `pytest tests/test_sync_v2.py -k "unmatched"` | Zero writes to `_Handoff/`; `_Inbox/` untouched; `unmatched_projects` populated. |
| `FR-V2-08` | Unit test (`push-snapshot`) | `pytest tests/test_sync_v2.py -k "push_snapshot"` | Snapshot `<= 16,384` B saved to `_Snapshots/`; prior snapshot moved to `_Snapshots/old/`; `> 16,384` B rejected. |
| `FR-V2-09` | Unit test (`colab-helper/log_run.py`) | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_colab_helper.py -v` | Validates JSON schema, rejects secrets/`>16384` B/non-numeric metrics, writes valid GCS mock & Drive JSON. |
| `FR-V2-10` | Integration test (`--from-inbox` + `--scan-repos`) | `pytest tests/test_scaffolder_v2.py -v` | Collision check runs preflight; `--from-inbox` creates `.ecosystem.json` + Obsidian folder + tagged plan cleanly. |
| `FR-V2-11` | Skill parity & `ecosystem-check` lint | `diff -u` on `skills/handoff-sync/SKILL.md` + `ecosystem-check` on sample synced note | Skill matches installed copy; sample synced plain-name Drive note exits `0` (`0` issues). |
| `FR-V2-12` | Unit/workflow check + live proxy smoke | Mocked `list_sources` dedup test + `notebook-mcp-proxy` live `list_notebooks` check | Existing matching source title skipped/updated without duplicate creation; `7/7` proxy tests pass. |
| `FR-V2-13` | Syntax + static hygiene scan | `bash -n scripts/deploy-hub.sh` + repo-wide secret/PII `rg` scan | Exit `0` syntax check; `0` PII/email/GCP-ID/raw-secret hits. |

**Verification coverage:** `14 of 14` P0/P1 requirements (`100%`) have direct automated tests or command proofs (`FR-V2-14` is P2 stretch).

---

## 9. Bottlenecks & Trade-offs

1. **Expanding Cloud Run MCP from 4 tools to 9 tools:** Adds `_Inbox/` read/archive plus `_Snapshots/` and `_Runs/` read visibility on the same server.
   - *Mitigation:* Web chat can only read `_Snapshots/` and `_Runs/` (never write or overwrite live project memory directly), keeping destructive or stale-memory blast radius at zero; `AGENTS.md` is updated explicitly to lock `"Strict 9-tool surface"`.
2. **Local `projects.json` drift if the user moves or deletes a repo manually:** A stale entry could land synced plans in a moved directory or silently skip.
   - *Mitigation:* `FR-V2-07` verifies `os.path.isdir(folder)` before writing and fails closed into `unmatched_projects`; `--scan-repos` heals the registry in one command.
3. **Day-1 Google Cloud setup friction (Web + Desktop OAuth clients):** Creating Cloud Console OAuth clients remains manual due to Google API constraints.
   - *Mitigation:* Keep the `$0` Google Drive starter path working identically with plain-name auto-tagging (`FR-V2-11`) while `scripts/deploy-hub.sh` (`FR-V2-13`) automates all GCP CLI deployment steps after OAuth Client IDs exist.

---

## Open Questions (Resolved for Build)

1. **Tool surface invariant update:** **Resolved (Approved)** — Updated [`AGENTS.md`](../AGENTS.md) to `"Strict 9-tool surface"` (`4` v1 + `5` v2 Hub tools, preserving zero delete/shell tools).
2. **Colab Run Card primary target:** **Resolved (Option A — Direct GCS default with Drive fallback/dual-copy)** — `colab-helper/log_run.py` defaults to direct GCS upload when `bucket` is configured so Gemini Web App sees scores immediately, while falling back (or writing a duplicate copy) to Drive `ML-Hub/colab-runs/` when `drive_dir` is provided.
