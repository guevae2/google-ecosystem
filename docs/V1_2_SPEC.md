# `V1_2_SPEC.md` — `google-ecosystem` `v1.2.0` Implementation Specification

**Target Baseline:** `google-ecosystem` `main` (`0b47586`, release `v1.1.0`, `121/121` `pytest` passing across `ecosystem-hub-mcp`, `notebook-mcp-proxy`, and `ecosystem-init`)  
**Target Release:** `v1.2.0` (package versions `0.2.0` on `ecosystem-hub-mcp` and `ecosystem-init`; `notebook-mcp-proxy` unchanged)  
**Source Plan:** `GE plan - auto-handoff-sidecars-v1-2-20261204-1836.md` (`approved`)

---

### 1. Assumptions

- Python `>=3.12,<3.14` and `uv` are installed on the operator workstation; every verification and runtime check runs via `uv --directory <pkg> run --python 3.12 ...`.
- Private Hub repos (`1A-github` / `1A-hf`) use the per-project tree `projects/<project-slug>/{snapshot.md, inbox/, inbox/old/, runs/}` plus `projects/INDEX.md`; GitHub API authentication is supplied via `GITHUB_TOKEN`, `GH_TOKEN`, or `gh auth token`.
- Antigravity App implements the documented sidecar specification (`https://antigravity.google/docs/sidecars.md`): global discovery under `$HOME/.gemini/config/sidecars/<id>/sidecar.json`, `"builtin": "schedule"` with `args[0] = "CRON_TZ=<IANA> <5-field cron>"`, `agentapi` on `PATH` inside sidecar processes, and sidecar activation in `$HOME/.gemini/config/config.json` (`enabled: true`, `projectId` required for `agentapi new-conversation`).
- `Better Call Bot` (`BCB`) remains a completely independent repository; `google-ecosystem` (`GE`) `v1.2.0` implements only the `GE` Hub/CLI/`ecosystem-init`/docs side of the shared `projects/<slug>/inbox/` contract with zero code coupling to `BCB`.
- **Unverified runtime assumption (gated in Phase 3, `P3-07`):** Live behavior of Antigravity `"builtin": "schedule"` running `uv ... handoff-sync auto-pull` and conditionally calling `agentapi new-conversation` (plus workspace focus across multiple open Antigravity windows under one global `projectId`) has not yet been executed end-to-end on the workstation and MUST be live-probed in Phase 3 before declaring Mode 2 production-ready.

---

### 2. Context & Scope

- **Problem:** Approved plans committed to private Hub `inbox/` require manual `handoff-sync pull` invocations before reaching the workstation; repositories without an Obsidian vault cannot onboard cleanly without full Obsidian note scaffolding; and polling a shared `projects/<slug>/inbox/` lacks deterministic consumer routing to avoid colliding with `BCB v1.1.0` bot jobs.
- **Outcome:** A `$0/mo`, cross-platform (`Linux`, `macOS`, `Windows`) Auto-Handoff system delivering `0` AI model tokens and `< 100 ms` exit on idle `ETag 304` ticks (Mode 1), opt-in review-first `agentapi new-conversation` wake consolidated to `1` call per updated project (Mode 2), full `--no-obsidian` local `.handoff/` and direct Hub CLI workflows, a read-only Hub `on: push` CI linter template, and `0` collisions with `BCB` inbox tasks.
- **In-scope:**
  - `ecosystem-hub-mcp`: shared inbox routing classifier, Hub tree linter (`lint-hub`), conditional `ETag` `304` polling + `private: true` hub enforcement + typed `404`/`409` concurrency error, direct read-only inbox commands (`list-inbox`, `read-inbox`), and cross-platform `auto_handoff` engine (`auto-pull`, `render-schedule`).
  - `ecosystem-init`: `--no-obsidian` / `--handoff-dir` support with deterministic tag auto-derivation, `--plain-folder` checking (`check_plain_handoff_dir`), code-span/fenced-block exemption for `[[wikilink]]` scanning in `check_vault_folder()`, and `.handoff/` hygiene support.
  - `docs/`, `skills/`, `web-skills/`, `scripts/install.py`, `.ecosystem.example.json`, `.github/workflows/ci.yml`, and unit/integration tests across both modified packages.
- **Out-of-scope:**
  - Modifying `notebook-mcp-proxy/` (`14/14` tests remain untouched).
  - Adding, renaming, or removing MCP tools in `ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py` (strictly locked at `9` tools).
  - Editing any files inside `better-call-bot` or any sibling project repository.
  - Auto-executing code edits, git commits, or PR merges without human review (Mode 2 wakes review-first only).
  - Reading undocumented Antigravity credential or internal project files (`oauth_creds`, undocumented internal state stores).

#### Phase-by-Phase Delivery Tracker

| Phase | Scope | Target Files | Primary Exit Gate | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 1** | Shared `inbox/` contract, `lint-hub` tree validator, `ETag` `304` caching, `require_private`, `404`/`409` conflict typing | `ecosystem-hub-mcp/src/ecosystem_hub_mcp/{linter.py, git_backends.py}` | Unit checks for `classify_inbox_consumer`, `validate_hub_tree`, `304` cache, `private: false` reject, `ConcurrentArchiveConflictError` | Done |
| **Phase 2** | `--no-obsidian` init/registry/hygiene, deterministic tag derivation, `--plain-folder` check, code-span `[[wikilink]]` fix | `ecosystem-init/src/ecosystem_init/{registry.py, scaffolder.py, checker.py, hygiene.py, cli.py}` | `ecosystem-init` `pytest` green (`>= 38` passed); code-span wikilinks pass `ecosystem-check` | Done |
| **Phase 3** | Mode 1 / Mode 2 `auto_handoff.py`, `sync.py` integration, `list-inbox`/`read-inbox`/`lint-hub`/`auto-pull`/`render-schedule`, live workstation probe | `ecosystem-hub-mcp/src/ecosystem_hub_mcp/{sync.py, auto_handoff.py}` | `dry-run` checks pass on Mode 1/2 + renderers + live workstation probe (`0` idle tokens) | Done |
| **Phase 4** | Read-only Hub CI template, opt-in `install.py`, `0.2.0` version bumps, skills sync, docs & `operator-manual.html` (`<= 153,600 B`) | `docs/templates/hub-inbox-lint.yml`, `scripts/install.py`, `skills/`, `web-skills/`, `docs/`, `README.md`, `AGENTS.md`, `.github/workflows/ci.yml` | `install.py --dry-run`, `node --check` on manual HTML, `0` skills diff, `0` secret/PII hits | Done |
| **Phase 5** | Full test suites (`>= 149` total), full Verification Gate execution, standalone `BCB` contract idea brief | `ecosystem-hub-mcp/tests/test_auto_handoff_v1_2.py`, `ecosystem-init/tests/test_optional_obsidian_v1_2.py` | All Verification Plan checks exit `0`; `notebook-mcp-proxy/` `0` diff | Done |

---

### 3. Flows

1. **Schedule Tick & Lock Acquisition:** `hub-watcher` sidecar (or native OS Mode 1 scheduler) fires every `5` minutes and runs `uv --directory <pkg> run --python 3.12 handoff-sync auto-pull`. `auto_handoff` attempts to acquire a non-blocking cross-platform file lock (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows) on `<state_dir>/auto-handoff.lock`.
   - **Branch 1a (Lock Held):** Another `auto-pull` or manual `handoff-sync pull` already holds the lock -> log `"action": "locked_skipped"`, exit `0` within `50 ms`.
2. **Registry Grouping & Conditional Remote Poll:** Load canonical entries (where `"alias_of"` is absent) from `projects.json` and group by `(handoff_mode, hub_repo_or_bucket)` so `N` projects on one GitHub Hub execute `1` poll.
   - **Branch 2a (Public Hub Violation):** On `1A-github` when `require_private=True` and `/repos/<owner>/<repo>` reports `"private": false` (unless `--allow-public-hub` is set) -> record `public_hub_rejected` and abort polling that hub with exit code `1`.
   - **Branch 2b (Unchanged Tree `HTTP 304`):** GitHub tree `GET` sends `If-None-Match: <cached_etag>` and receives `HTTP 304 Not Modified` -> exit `0` in `< 100 ms` (`0` REST quota consumed, `0` blob fetches, `0` AI model tokens).
3. **Consumer Classification & Lint Gate:** For each candidate under `projects/<slug>/inbox/*.md`, fetch content and evaluate YAML frontmatter with `classify_inbox_consumer(fields)`.
   - **Branch 3a (Delegated / Bot / Manual / Loop Item):** Classification returns `"bcb"`, `"manual"`, or `"skip_loop"` -> leave remote file untouched in `inbox/` (no download, no archive) and record under `skipped_delegated`.
   - **Branch 3b (Non-Approved Status):** Frontmatter `status != "approved"` (or present in `NON_EXECUTABLE_INBOX_STATUSES`) -> leave untouched and record under `skipped_status`.
   - **Branch 3c (Lint Failure):** Payload `> 204,800 B`, invalid filename, secret match, or banned prose model word -> reject without local write (`rejected`).
   - **Branch 3d (Unmatched Project):** `project_slug` does not resolve to any valid Obsidian or `--no-obsidian` destination in `projects.json` -> fail closed for that item without guessing a `<TAG>` (`unmatched_projects`).
4. **Atomic Local Landing & Copy-Before-Delete Remote Archive:** Write validated `<TAG> plan - <title-slug>-YYYYMMDD-HHMM.md` to `<vault>/_Handoff/` (Obsidian) or `<handoff_dir>` / `<repo>/.handoff/` (`--no-obsidian`), moving any changed prior local copy to `old/` first, then copy-before-delete archive remote file to `inbox/old/`.
   - **Branch 4a (Concurrent Remote Archive Race):** Remote archive returns `HTTP 404` or `409` because another runner/CLI already archived it -> catch `ConcurrentArchiveConflictError`, record `skipped_concurrent`, keep sibling project pulls running, exit `0`.
5. **Post-Sync Validation & Audit Log:** Run `ecosystem-check` (`--vault ... --folder ...` for Obsidian or `--plain-folder <handoff_dir>` for `--no-obsidian`) on each touched directory and append a structured entry to `<state_dir>/auto-handoff.jsonl`.
   - **Branch 5a (Mode 1 `--wake none` or Zero New Landings or Check Failure):** Stop cleanly with `0` `agentapi` calls.
6. **Mode 2 Consolidated Review-First Wake (`--wake review` only):** Filter newly landed plans where post-sync check passed and `(project_slug, plan_sha256)` has no prior `woken: true` row in `auto-handoff.jsonl`. Group by `project_slug`, sanitize project title characters against `SLUG_RE`, and invoke `1` subprocess per affected project: `[agentapi_bin, "new-conversation", "--title", safe_ascii_title, "--", single_line_review_prompt]` with `cwd=repo_path`, `shell=False`, `timeout=30`. Mark `woken: true` in `auto-handoff.jsonl` on exit `0`.
   - **Branch 6a (`agentapi` Missing / Timeout / Non-Zero Exit):** Record `wake_error` with `woken: false` in `auto-handoff.jsonl`, preserve all landed local files (Mode 1 delivery succeeds intact), and return exit `0` unless explicit `--strict-wake` is set.

---

### 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :--- | :--- | :--- |
| `P1-01` | `P0` | `classify_inbox_consumer(fields)` MUST return `"bcb"` when `handler == "bcb"` or (`target_bot` is non-empty and `handler != "antigravity"`), `"manual"` when `handler == "manual"`, `"skip_loop"` when `bot_execution_id`, `claim_execution_id`, or `x_bot_execution_id` is non-empty, and `"antigravity"` otherwise. | All 5 decision paths return the exact expected string on case-insensitive YAML frontmatter inputs in unit tests. |
| `P1-02` | `P0` | `validate_hub_tree(hub_root)` MUST fail closed on non-`-YYYYMMDD-HHMM.md` inbox filenames, `project_slug` differing from parent `projects/<slug>/`, plans `> 204,800 B`, snapshots `> 16,384 B`, invalid run cards, Unicode line breaks (`LINE_SEP_RE`) in routing fields, secrets, or banned prose words. | Valid mock hub returns `ok: true`; each of the 7 violation classes sets `ok: false` with an exact file-scoped error entry and `0` file writes. |
| `P1-03` | `P0` | `GitHubRepoBackend` MUST support optional `etag_cache_path` (sending `If-None-Match` and returning a cached empty/unchanged result on `HTTP 304`) and `require_private=True` (rejecting `"private": false` repos unless overridden). | Mock transport verifies `If-None-Match` header sent, `HTTP 304` triggers `0` follow-up GETs, and `private: false` raises `LintError`. |
| `P1-04` | `P0` | `GitHubRepoBackend.archive_inbox_plan()` MUST raise `ConcurrentArchiveConflictError(LintError)` when a concurrent `404` or `409` occurs during remote delete/move. | Simulated `404`/`409` on archive step raises `ConcurrentArchiveConflictError` without modifying or deleting local files. |
| `P2-01` | `P0` | `ecosystem-init` MUST accept `--no-obsidian` and optional `--handoff-dir <path>` (mutually exclusive with `--vault`/`--vault-folder`), defaulting to `<repo>/.handoff/` with `old/` subfolder and persisting `obsidian_enabled: false`, `vault: null`, `folder: null`, and `handoff_dir` in `.ecosystem.json` and `projects.json`. | Passing `--no-obsidian` with `--vault` errors exit `2`; valid `--no-obsidian` creates `.handoff/old/`, `0` Obsidian wikilink notes, and valid JSON metadata. |
| `P2-02` | `P0` | Under `--no-obsidian`, `--tag` MUST be optional; when omitted, `ecosystem-init` MUST deterministically derive a `2–4` uppercase ASCII letter tag matching `^[A-Z]{2,5}$` from project initials. | Initializing `"My Sample App"` without `--tag` produces `"MSA"`, `"X"` pads/expands deterministically into `[A-Z]{2,5}`, matching `TAG_PREFIX_RE`. |
| `P2-03` | `P1` | `ecosystem-init --register-only --no-obsidian` and `--from-inbox --no-obsidian` and `--scan-repos --no-obsidian` MUST operate cleanly without requiring a vault path and write `0` files into the target repo in `--register-only` mode. | Target repo `git status` shows `0` untracked/modified files after `--register-only --no-obsidian`, while `projects.json` contains the valid entry. |
| `P2-04` | `P0` | `ecosystem-check` MUST provide `--plain-folder <path>` (`check_plain_handoff_dir`) enforcing `<= 204,800 B`, `<TAG> ` prefix, `file://` target existence + line bounds, secrets, and banned prose words without requiring wikilinks or `Record - *.md`; AND `check_vault_folder()` MUST strip fenced code blocks and inline code spans before scanning `[[wikilinks]]`. | Both plain `.handoff/` notes and Obsidian `_Handoff` notes containing `` `[[wikilink]]` `` inside inline code pass `ecosystem-check` with exit `0`; missing `file://` targets or secrets still fail exit `1`. |
| `P2-05` | `P1` | `ecosystem-hygiene --handoff-dir <path>` MUST archive `status: implemented` notes older than `--max-age-days` into `<handoff_dir>/old/` with collision-safe suffixes and `0` file deletions. | Old `implemented` `.handoff/*.md` file moves to `.handoff/old/` with exact file preservation; `draft`/`approved` notes remain untouched. |
| `P3-01` | `P0` | `_resolve_registry_entry()` in `sync.py` MUST resolve Obsidian entries (`<vault>/_Handoff`) and `--no-obsidian` entries (`entry["handoff_dir"]` or `<repo>/.handoff`). | `handoff-sync pull` lands tagged files into both Obsidian `_Handoff/` and plain `<repo>/.handoff/` according to `projects.json`. |
| `P3-02` | `P0` | `sync_gcs_to_local()` MUST classify every inbox candidate with `classify_inbox_consumer()`, skip non-`"antigravity"` items untouched into `skipped_delegated`, and record `ConcurrentArchiveConflictError` into `skipped_concurrent` without aborting sibling items. | Mixed inbox with 1 `GE` plan, 1 `target_bot: bug-hunter` plan, and 1 `409` race plan lands the `GE` plan locally, leaves the `BCB` plan unarchived on Hub, and exits `0`. |
| `P3-03` | `P1` | `handoff-sync` MUST expose read-only CLI subcommands `list-inbox`, `read-inbox`, and `lint-hub` without modifying any MCP tool exposed by `server.py`. | `server.py` keeps exact `9` MCP tools; CLI subcommands print valid JSON / lint exit codes on `--local-hub` and mocked GitHub repos. |
| `P3-04` | `P0` | `handoff-sync auto-pull` MUST acquire `NonBlockingFileLock`, deduplicate canonical `projects.json` entries by hub, poll each unique hub once (`require_private=True` unless `--allow-public-hub`), run post-sync check, and append JSONL receipts to `<state_dir>/auto-handoff.jsonl`. | Contended lock exits `0` (`locked_skipped`); 3 projects on 1 GitHub hub trigger only `1` tree GET; JSONL receipt file written cleanly. |
| `P3-05` | `P0` | `handoff-sync auto-pull --wake review` MUST spawn `agentapi new-conversation` ONLY when `>= 1` newly landed plan passed check and `(project_slug, plan_sha256)` has no `woken: true` receipt, grouping newly landed plans into `1` single-line ASCII review-first call per project (`shell=False`, sanitized title, `cwd=repo_path`, `timeout=30 s`), reading `0` undocumented auth files. | Empty inbox = `0` `agentapi` calls; `2` approved plans for same repo = `1` `agentapi` call; second tick with same files = `0` calls; Mode 1 (`--wake none`) = `0` calls. |
| `P3-06` | `P0` | `handoff-sync render-schedule` MUST render `antigravity-sidecar` (single global `hub-watcher` with `CRON_TZ=<IANA> */N * * * *`, resolved `uv` binary, no `agent_permissions` in Mode 1, `"display_name": "Ecosystem Hub Auto-Handoff"` in Mode 2), `systemd`, `launchd`, and `windows-task` templates with `0` hardcoded user paths. | `--dry-run` on all 4 targets prints valid JSON/unit/plist/XML strings; `--install` writes Mode 1/2 `sidecar.json` deterministically to temp config dir without auto-enabling `config.json`. |
| `P3-07` | `P1` | Live workstation verification MUST execute `auto-pull --wake none --dry-run` and `render-schedule --target antigravity-sidecar --dry-run` cleanly against the local config (`0` tokens burned idle). | Commands exit `0` on the workstation and emit valid JSON/sidecar definitions; any live `agentapi` sidecar wake check is recorded factually. |
| `P4-01` | `P0` | `docs/templates/hub-inbox-lint.yml` MUST trigger on `push` (`projects/*/inbox/*.md`, `projects/*/snapshot.md`, `projects/*/runs/*.json`), `pull_request`, and `workflow_dispatch` with `permissions: contents: read` and `0` `${{ ... }}` direct shell interpolation. | YAML parses cleanly; workflow has top-level `permissions: contents: read` and passes Hub lint self-check via `handoff-sync lint-hub --hub-root .`. |
| `P4-02` | `P0` | `scripts/install.py` MUST default to `--auto-handoff none` (`0` timers installed) and only install schedule files when explicitly passed `--auto-handoff mode1|mode2`. | Running `python3 scripts/install.py --dry-run` makes `0` timer writes; `--auto-handoff mode1 --dry-run` plans only Mode 1 files. |
| `P4-03` | `P1` | `ecosystem-hub-mcp/pyproject.toml`, `ecosystem-hub-mcp/src/ecosystem_hub_mcp/__init__.py`, and `ecosystem-init/pyproject.toml` MUST bump version to `0.2.0`; `notebook-mcp-proxy/` MUST retain `0` modified lines. | `git diff notebook-mcp-proxy/` is empty; updated `pyproject.toml` + `uv sync` checks succeed cleanly. |
| `P4-04` | `P1` | `skills/{handoff-sync,ecosystem-init,ecosystem-loop}/SKILL.md` and `web-skills/ecosystem-planner/SKILL.md` MUST document Mode 1/2, `--no-obsidian`, and shared `inbox/` `handler`/`target_bot` coexistence rules, matching installed skills byte-for-byte. | `diff -u` between `skills/*/SKILL.md` and `$HOME/.gemini/config/skills/*/SKILL.md` produces empty output. |
| `P4-05` | `P1` | `README.md`, `AGENTS.md` (including updated pytest count), `docs/ARCHITECTURE.md`, `docs/WALKTHROUGH.md`, `.ecosystem.example.json`, `.github/workflows/ci.yml`, and `docs/guides/operator-manual.html` (`<= 153,600 B`, `node --check` passing) MUST reflect `v1.2.0`. | `docs/guides/operator-manual.html` byte count `<= 153,600`, embedded JS passes `node --check`, `.github/workflows/ci.yml` covers Hub template check + all tests. |
| `P5-01` | `P0` | `ecosystem-hub-mcp/tests/test_auto_handoff_v1_2.py` MUST include `>= 18` tests verifying `classify_inbox_consumer`, `ETag 304`, private-hub rejection, `404`/`409` concurrency, Mode 1 vs Mode 2 wake dedup/consolidation/sanitization, lock contention, schedule renderers, `list-inbox`/`read-inbox`, and `lint-hub`. | `pytest` executes `>= 18` new test functions in `test_auto_handoff_v1_2.py` with `0` failures or skips. |
| `P5-02` | `P0` | `ecosystem-init/tests/test_optional_obsidian_v1_2.py` MUST include `>= 10` tests verifying `--no-obsidian`, tag derivation, `--register-only`, `--from-inbox`, `--scan-repos`, `--plain-folder`, code-span `[[wikilink]]` fix, and `.handoff/` hygiene. | `pytest` executes `>= 10` new test functions in `test_optional_obsidian_v1_2.py` with `0` failures or skips. |
| `P5-03` | `P0` | Complete Verification Gate MUST pass (`>= 149` pytest total, `0` failed; `test_v2_hub.py -k tool_surface` pass; `0` `oauth_creds`/`antigravity` hits; `0` secret/PII hits; `0` skills diff; `0` uncommitted clutter). | Every command in Section 8 exits `0`. |

---

### 5. Technical Contracts

#### A. Shared `projects/<slug>/inbox/*.md` Routing Frontmatter (`GE v1.2.0` + `BCB v1.1.0`)

```yaml
---
project: Google Ecosystem
project_slug: google-ecosystem
title: Short Kebab Or Human Title
status: approved                # draft | approved | implemented (non-exec: claimed|processing|completed|failed|quarantined|stuck)
updated: 2026-12-04 18:46 +08:00
source: web-planner
handler: antigravity            # optional: antigravity (default when absent) | bcb | manual
target_bot: ""                  # optional: ^[a-z0-9][a-z0-9-]{0,63}$ -> owned by BCB unless handler=="antigravity"
runner: local                   # optional: local | cloud
executor_preference: ""         # optional: local | cloud
task_id: ""                     # optional: external/BCB tracking ID
---
```

- **Consumer Ownership Rules (`classify_inbox_consumer`):**
  - `"skip_loop"` if any of `bot_execution_id`, `claim_execution_id`, `x_bot_execution_id` is non-empty.
  - `"bcb"` if `handler == "bcb"` OR (`target_bot` non-empty AND `handler != "antigravity"`).
  - `"manual"` if `handler == "manual"`.
  - `"antigravity"` otherwise (default for all standard `GE` plans).

#### B. Optional-Obsidian `projects.json` & `.ecosystem.json` Schema (`schema_version: 1`)

```json
{
  "schema_version": 1,
  "project": "Sample Tool",
  "project_slug": "sample-tool",
  "tag": "ST",
  "repo": "/abs/path/to/repo",
  "obsidian_enabled": false,
  "vault": null,
  "folder": null,
  "handoff_dir": "/abs/path/to/repo/.handoff",
  "handoff_mode": "1A-github",
  "hub_repo": "<owner>/agy-handoff-hub",
  "notebook_id": null
}
```

#### C. `auto-handoff.jsonl` Audit & Dedup Receipt Record

```json
{
  "ts": "2026-12-04T19:05:00+08:00",
  "project_slug": "google-ecosystem",
  "hub": "github:<owner>/agy-handoff-hub",
  "plan_file": "GE plan - example-20261204-1846.md",
  "plan_sha256": "<64-hex-sha256>",
  "action": "synced_local",
  "wake_mode": "review",
  "woken": true,
  "error": null
}
```

#### D. `hub-watcher` Antigravity Sidecar Schema (`https://antigravity.google/docs/sidecars.md`)

- **Mode 1 (`--wake none`, omits `agent_permissions`):**
```json
{
  "display_name": "Ecosystem Hub Auto-Sync",
  "description": "Zero-token background poll syncing approved Hub plans every 5 minutes.",
  "builtin": "schedule",
  "restart_policy": "always",
  "args": [
    "CRON_TZ=UTC */5 * * * *",
    "/abs/path/to/uv",
    "--directory",
    "/abs/path/to/ecosystem-hub-mcp",
    "run",
    "--python",
    "3.12",
    "handoff-sync",
    "auto-pull",
    "--wake",
    "none"
  ]
}
```
- **Mode 2 (`--wake review`, same `"builtin": "schedule"` entrypoint invoking `--wake review`):** Sets `"display_name": "Ecosystem Hub Auto-Handoff"`, swaps `"--wake", "review"`, and requires user enablement (`sidecars.hub-watcher.enabled: true` + `projectId`) in `$HOME/.gemini/config/config.json`.

#### E. Key Function & CLI Signatures

- `linter.py`: `classify_inbox_consumer(fields: dict[str, str]) -> str`, `validate_hub_tree(hub_root: Path) -> dict[str, Any]`
- `git_backends.py`: `ConcurrentArchiveConflictError(LintError)`, `GitHubRepoBackend(..., etag_cache_path: Path | None = None, require_private: bool = False)`
- `checker.py`: `check_plain_handoff_dir(folder: Path, *, prefix: str | None = None) -> CheckResult`
- `auto_handoff.py`: `NonBlockingFileLock(lock_path: Path)`, `run_auto_pull(...) -> dict[str, Any]`, `render_auto_handoff_schedule(...) -> dict[str, Any]`
- CLI additions under `handoff-sync`: `auto-pull`, `render-schedule`, `list-inbox`, `read-inbox`, `lint-hub` (MCP `server.py` stays at exact `9` tools).

#### F. Plan Lifecycle States

`draft` -> `approved` -> (`synced_local` + `inbox/old/` remote archive) -> (`woken: true` review conversation in Mode 2) -> `implemented` -> (`old/` local archive via `ecosystem-hygiene`). Terminal skip/reject states without local overwrite: `delegated_bcb`, `skipped_status`, `skipped_concurrent`, `unmatched_projects`, `rejected`.

---

### 6. Non-Functional Requirements

| Metric / Rule | Quantified Target |
| :--- | :--- |
| Idle poll execution latency (`HTTP 304`) | `< 100 ms` per cached hub check; `0` GitHub REST rate-limit points billed; `0` AI model tokens |
| Default polling cadence | `5` minutes (`*/5 * * * *`); configurable minimum `1` minute (`>= 1`) |
| Consolidated wake fan-out (Mode 2) | `<= 1` `agentapi new-conversation` subprocess call per updated `project_slug` per tick |
| Subprocess timeout (`agentapi`) | `30` seconds max; `shell=False` strictly enforced on every subprocess |
| Max payload caps | `<= 204,800 B` (`200 KiB`) per plan; `<= 16,384 B` (`16 KiB`) per snapshot/run card; `<= 153,600 B` for `operator-manual.html` |
| Concurrency safety | Non-blocking OS lock (`fcntl.flock` / `msvcrt.locking`); `<= 1` global `hub-watcher` sidecar |
| Security & Isolation invariants | `9` MCP tools max in `server.py`; `private: true` Hub verification default; `permissions: contents: read` on Hub CI; `0` secret/PII hits; `0` reads of `oauth_creds` |

---

### 7. Failure Modes & Rollback

| Failure Scenario | Detection | Automated Handling | Recovery |
| :--- | :--- | :--- | :--- |
| Overlapping timer tick + manual pull | Non-blocking lock fails to acquire | Exit `0` immediately (`locked_skipped`), `0` remote/local writes | Wait for active run or remove stale zero-risk empty lock if needed |
| GitHub API 5xx / network timeout | HTTP `>= 500` or `URLError` | Log error in `auto-handoff.jsonl`, leave prior ETag untouched (`HTTP 304` cache not poisoned), isolate error per hub | Automatic retry on next 5-min tick or manual `handoff-sync pull` |
| Hub flipped to `public` | `/repos/<owner>/<repo>` returns `private: false` | Abort sync for that hub immediately with exit `1` (`public_hub_rejected`) unless `--allow-public-hub` | Revert Hub repository visibility to `Private` in GitHub Settings |
| Concurrent archive race (`BCB` / manual) | Remote `404` / `409` inside `archive_inbox_plan` | Raise `ConcurrentArchiveConflictError`, record `skipped_concurrent`, proceed with remaining items, exit `0` | None required; already archived by sibling consumer |
| Prompt-injection or malformed inbox plan | Secret/model/size/slug/Unicode line-break checks | Reject item before local write; sanitize any allowed `--title` with `SLUG_RE` + `shell=False` | Fix or delete malformed file in Hub `inbox/` (never reaches disk locally) |
| `agentapi` missing, fails, or times out | `which("agentapi")` is `None` or returncode `!= 0` / timeout | Record `wake_error` + `woken: false` in `auto-handoff.jsonl`; preserve landed local `.md` plan cleanly | Start Antigravity App / check PATH & `projectId`; inspect `.md` manually or wait next wake retry |
| Post-sync `ecosystem-check` failure | `returncode != 0` after landing | Log failure in `auto-handoff.jsonl`; suppress Mode 2 `agentapi` wake (`0` builder tokens spent on broken note) | Fix flagged link/word locally; run `ecosystem-check` to clear |

- **Abort Criteria:** Stop `v1.2.0` release immediately and revert working tree back to clean `v1.1.0` (`0b47586`) if **any** of these occur:
  1. `ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py` exposes anything other than the exact `9` approved MCP tools.
  2. Any test in `notebook-mcp-proxy/` fails or `rg -n "antigravity|oauth_creds"` returns `>= 1` match in any package source directory.
  3. Any code path deletes user Markdown notes instead of copy-before-delete / moving to `old/`.
  4. Any secret, personal path, email, or billing ID match appears in the repo scan.

---

### 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `P1-01` | Unit tests in `test_auto_handoff_v1_2.py` | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k classify_inbox_consumer -v` | Returns `"bcb"`, `"manual"`, `"skip_loop"`, `"antigravity"` as specified; `0` failures |
| `P1-02` | Unit tests + CLI smoke | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k lint_hub -v` | All 7 Hub lint failure cases caught with `ok: false`; valid tree returns `ok: true` |
| `P1-03` | Mocked HTTP transport tests | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k "etag or private" -v` | `If-None-Match` -> `304` skips blob calls; `private: false` raises `LintError` |
| `P1-04` | Mocked HTTP 404/409 race test | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k concurrent_archive -v` | Raises `ConcurrentArchiveConflictError`; `0` local note corruption |
| `P2-01` | Integration tests `--no-obsidian` | `uv --directory ecosystem-init run --python 3.12 pytest tests/test_optional_obsidian_v1_2.py -k no_obsidian_init -v` | Creates `<repo>/.handoff/old/`, `obsidian_enabled: false`, `0` Obsidian vault writes |
| `P2-02` | Unit test tag auto-derivation | `uv --directory ecosystem-init run --python 3.12 pytest tests/test_optional_obsidian_v1_2.py -k derive_tag -v` | Derived tags deterministically match `^[A-Z]{2,5}$` without `--tag` |
| `P2-03` | Zero-touch register & scan tests | `uv --directory ecosystem-init run --python 3.12 pytest tests/test_optional_obsidian_v1_2.py -k "register_only or scan_repos or from_inbox" -v` | `0` files created inside repo for `--register-only`; mixed scan registers both modes |
| `P2-04` | Plain-folder & code-span tests | `uv --directory ecosystem-init run --python 3.12 pytest tests/test_optional_obsidian_v1_2.py -k "plain_folder or code_span_wikilink" -v` | Plain folder validated cleanly; backticked `` `[[wikilink]]` `` does not raise broken-link error |
| `P2-05` | Hygiene test on `.handoff/` | `uv --directory ecosystem-init run --python 3.12 pytest tests/test_optional_obsidian_v1_2.py -k plain_hygiene -v` | Old `implemented` note moved to `.handoff/old/`, `0` deletions |
| `P3-01` | Registry resolution test | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k resolve_no_obsidian -v` | Pull resolves both `<vault>/_Handoff` and `<handoff_dir>` cleanly |
| `P3-02` | Coexistence sync integration test | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k coexistence_pull -v` | `BCB` / `manual` items remain untouched in remote inbox (`skipped_delegated`); `GE` plan lands |
| `P3-03` | CLI + MCP surface lock check | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_v2_hub.py tests/test_auto_handoff_v1_2.py -k "tool_surface or list_inbox or read_inbox" -v` | `server.py` retains exact `9` MCP tools; `list-inbox`/`read-inbox` return expected JSON |
| `P3-04` | Auto-pull dedup + lock test | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k "auto_pull or lock_contention" -v` | Held lock exits `0`; `N` projects on `1` hub do `1` tree call; JSONL written |
| `P3-05` | Mode 2 wake dedup & safety tests | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k "wake_review or wake_error" -v` | Empty=`0` calls; 2 plans same repo=`1` `shell=False` call; repeat tick=`0` calls; error keeps local file |
| `P3-06` | All 4 schedule renderers test | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k render_schedule -v` | Valid configs emitted for sidecar/systemd/launchd/windows-task; `0` hardcoded user paths |
| `P3-07` | Live workstation CLI & sidecar dry-run | `uv --directory ecosystem-hub-mcp run --python 3.12 handoff-sync auto-pull --wake none --dry-run` & `render-schedule --target antigravity-sidecar --wake review --dry-run` | Exit `0` with `0` model tokens spent and valid sidecar output |
| `P4-01` | YAML & lint-hub CI template check | Parse `docs/templates/hub-inbox-lint.yml` + run `handoff-sync lint-hub --hub-root <fixture>` | Valid YAML, `permissions: contents: read`, `0` `${{ ... }}` in `run:` blocks |
| `P4-02` | Opt-in installer dry-run check | `python3 scripts/install.py --dry-run` | Exit `0`; `0` background timers created by default (`--auto-handoff none`) |
| `P4-03` | Version bump & proxy isolation diff | `git diff notebook-mcp-proxy/` + check `pyproject.toml` version strings | Empty diff on `notebook-mcp-proxy/`; version `0.2.0` on Hub + Init packages |
| `P4-04` | Repo vs. local skills parity diff | `diff -u skills/<name>/SKILL.md "$HOME"/.gemini/config/skills/<name>/SKILL.md` for all 4 skills | Exit `0` (`0` diff lines across all 4 managed skills) |
| `P4-05` | Manual size, JS check, CI check | `wc -c docs/guides/operator-manual.html` + `node --check` on extracted `<script>` | Size `<= 153,600` bytes; `node --check` exit `0`; updated CI workflow passes |
| `P5-01` | Hub auto-handoff test suite count | `uv --directory ecosystem-hub-mcp run --python 3.12 pytest -v` | `>= 97` tests passed (`79` existing + `>= 18` new), `0` failed |
| `P5-02` | Optional-Obsidian suite count | `uv --directory ecosystem-init run --python 3.12 pytest -v` | `>= 38` tests passed (`28` existing + `>= 10` new), `0` failed |
| `P5-03` | Full release security & suite gate | Run all 3 `pytest` suites + `rg` secret/PII & `oauth_creds` scans + skills diff | `>= 149` pytest passed, `0` failed, `0` secret/PII/isolation hits |

---

### 9. Bottlenecks & Trade-offs

1. **Single Global `hub-watcher` Sidecar vs. Multi-Window IDE `projectId` Routing (Open Question #1):**
   - `agentapi new-conversation` exposes no `--workspace` CLI flag, and official Antigravity sidecar docs state sidecars starting conversations require `projectId` in `config.json`. Passing `cwd=repo_path` plus explicit repo/plan paths inside the single-line ASCII prompt is completely cross-platform and works with `1` global sidecar, avoiding `$N$`-sidecar resource overhead.
   - **Open Question #1 (resolve during Phase 3 live workstation probe):** Confirm whether launching `agentapi new-conversation` from `cwd=repo_path` under one `projectId` routes context cleanly when multiple Antigravity windows are open, or whether multi-repo Mode 2 wakes need optional per-project `projectId` overrides in `projects.json`.
2. **Closed-IDE Gap on Antigravity Sidecars:**
   - Antigravity sidecars only execute while the Antigravity App is open. Keeping Mode 1 OS scheduler renderers (`systemd`, `launchd`, Windows Task Scheduler) guarantees plans still pull cleanly into `_Handoff/` or `.handoff/` overnight while the IDE is closed; Mode 2 IDE wakes naturally wait until the IDE is running.
3. **5-Minute `ETag` Polling vs. Instant Cloud Self-Hosted Runner:**
   - Conditional `ETag` `304` polling adds up to `5` minutes of latency before an approved plan lands locally, in exchange for `0` extra runner daemons, `0` inbound remote-execution attack surface, `0` GitHub quota burned on empty ticks, and instant catch-up whenever a laptop wakes from sleep.
