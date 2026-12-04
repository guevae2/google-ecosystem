# `V1_2_1_LIVE_ACTIVATION_SPEC.md` — Mode 2 `hub-watcher` Hardening & Live Private Hub Push CI

**Target Baseline:** `google-ecosystem` `main` (`0c9a26c`, release `v1.2.0`, `161/161` `--frozen` pytest passing)  
**Scope:** Harden Mode 2 `hub-watcher` sidecar permissions + `gh` fallback (`google-ecosystem` `v1.2.1`), deploy read-only `.github/workflows/hub-inbox-lint.yml` onto `<owner>/agy-handoff-hub`, and execute end-to-end live verification on Fedora workstation  
**Zero-Touch Sibling Boundary:** `better-call-bot` (`BCB`) and `notebook-mcp-proxy/` MUST stay at `0` modified lines

---

### 1. Assumptions

- Local codebase runs `v1.2.0` (`0c9a26c`) with Python `3.12` via `uv` and `161/161` `--frozen` tests passing.
- Private Hub repository `<owner>/agy-handoff-hub` is `isPrivate: true`; live preflight confirmed all `6` existing `projects/*/snapshot.md` files pass `validate_snapshot_content()` and `project_slug` folder checks with `0` errors.
- Antigravity App runs on the workstation reading sidecars from `$HOME/.gemini/config/sidecars/` and storing logs/events under `$HOME/.gemini/antigravity/sidecar_data/<id>/{logs/, events/}`.
- Antigravity unattended security invariant (`automation/SKILL.md`): conversations spawned by scheduled sidecars **auto-deny** tools not explicitly listed in `agent_permissions`, and agents MUST NEVER flip `"enabled": true` in `$HOME/.gemini/config/config.json` — the operator enables `Ecosystem Hub Auto-Handoff` in `[Open Automations Dashboard](sidecar://dashboard)`.

---

### 2. Context & Scope

- **Problem:** `v1.2.0` shipped Mode 2 Auto-Handoff and `hub-inbox-lint.yml` as opt-in artifacts, leaving two verified integration gaps: (1) Mode 2 `sidecar.json` currently omits read-only `agent_permissions` (so an unattended review conversation could have `read_file` auto-denied on the newly synced plan and repo), and GUI-launched sidecar processes with a minimal `PATH` can fail to find `gh` during `_resolve_github_token()`; (2) neither the live private-Hub `on: push` CI workflow nor the live Mode 2 `hub-watcher` daemon has been activated and closed-loop verified end-to-end.
- **Outcome:** Mode 2 `hub-watcher` live-verified end-to-end (`0` AI tokens & `< 100 ms` `HTTP 304` when idle; `1` strictly read-only review conversation woken when an approved plan lands; `0` write/shell grants), plus `.github/workflows/hub-inbox-lint.yml` running green (`<= 60 s`, `permissions: contents: read`) on every push to `<owner>/agy-handoff-hub`.
- **In-scope:**
  - Read-only `agent_permissions.access_grants` (`read_file(<abs_dir>)` only) in `render_auto_handoff_schedule(..., target="antigravity-sidecar", wake="review")`, testable via `registry_path`.
  - `_resolve_github_token()` fallback lookup across `shutil.which("gh")` and standard absolute binary locations (`/usr/bin/gh`, `/usr/local/bin/gh`, `/opt/homebrew/bin/gh`).
  - Deploying `.github/workflows/hub-inbox-lint.yml` onto `<owner>/agy-handoff-hub` and running `workflow_dispatch` + live `on: push` verification.
  - Installing `$HOME/.gemini/config/sidecars/hub-watcher/sidecar.json` (`--wake review`), operator dashboard enablement, and `1` closed-loop synthetic approved-plan smoke test + clean archiving into `_Handoff/old/`.
- **Out-of-scope:**
  - Granting `write_file(...)` or `command(...)` permissions to the unattended Mode 2 review chat.
  - Directly editing `$HOME/.gemini/config/config.json` to auto-enable a sidecar without operator action.
  - Modifying `ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py` (`9` MCP tools locked), `notebook-mcp-proxy/`, or `better-call-bot`.

#### 3-Phase Delivery Tracker

| Phase | Scope | Target Files / Systems | Exit Gate | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Phase A** | Mode 2 read-only `agent_permissions`, `gh` absolute-path fallback, unit tests, patch bump (`0.2.1`) | `auto_handoff.py`, `git_backends.py`, `sync.py`, `test_auto_handoff_v1_2.py`, `pyproject.toml`, `__init__.py`, `uv.lock`, `AGENTS.md` | `>= 165` `--frozen` pytest pass; `0` write/command grants in Mode 2 `sidecar.json` | Done |
| **Phase B** | Deploy & live-test read-only `hub-inbox-lint.yml` on private Hub | `<owner>/agy-handoff-hub:.github/workflows/hub-inbox-lint.yml`, `docs/templates/hub-inbox-lint.yml` | `workflow_dispatch` & `on: push` exit `success`; `isPrivate: true`; `0` Hub writes | Done |
| **Phase C** | Install local `hub-watcher` sidecar, operator dashboard enablement, live Mode 2 closed-loop smoke test & `_Handoff/old/` cleanup | `$HOME/.gemini/config/sidecars/hub-watcher/sidecar.json`, `auto-handoff.jsonl`, `<VAULT>/_Handoff/` | Smoke plan lands -> Hub CI green -> `1` read-only wake (`woken: true`) -> idle `304` -> `ecosystem-check` `OK` | Pending |

---

### 3. Flows

1. **Plan Push on Private Hub:** Web planner (or smoke test) commits `projects/<slug>/inbox/<title>-YYYYMMDD-HHMM.md` (`status: approved`) to `<owner>/agy-handoff-hub`.
2. **Instant Cloud Lint Gate (`~10–30 s`):** `.github/workflows/hub-inbox-lint.yml` fires `on: push` (`permissions: contents: read`, `persist-credentials: false`), anonymously clones `guevae2/google-ecosystem` (`git -c credential.helper= clone --depth 1`), and executes `uv run --project _ge-linter/ecosystem-hub-mcp --frozen --python 3.12 handoff-sync lint-hub --hub-root .` with `concurrency` + `timeout-minutes: 5`.
   - **Branch 2a (Violation Detected):** Invalid suffix, mismatched `project_slug`, secret match, or banned prose model word fails workflow (`exit 1`) without modifying any file; local `handoff-sync` linter also refuses the file.
3. **5-Minute Workstation Tick (`hub-watcher`):** Antigravity `"builtin": "schedule"` triggers `uv --directory <repo>/ecosystem-hub-mcp run --python 3.12 handoff-sync auto-pull --wake review`.
   - **Branch 3a (GUI Trimmed `PATH`):** `GITHUB_TOKEN`/`GH_TOKEN` unset and `gh` missing from GUI `PATH` -> `_resolve_github_token()` resolves `/usr/bin/gh`, `/usr/local/bin/gh`, or `/opt/homebrew/bin/gh` and retrieves OAuth token cleanly.
   - **Branch 3b (Idle Tick `HTTP 304`):** Tree matches cached `ETag` -> returns in `< 100 ms` with `0` REST quota and `0` AI tokens.
   - **Branch 3c (`BCB` / Manual / Loop Guard):** `classify_inbox_consumer()` leaves `handler: bcb`, `target_bot:`, `handler: manual`, and `bot_execution_id` items untouched (`skipped_delegated`).
4. **Local Landing & Hygiene Check:** Valid approved plan lands in `<VAULT>/_Handoff/<TAG> plan - ...md` (or `<repo>/.handoff/`), remote archives to `inbox/old/`, and `ecosystem-check` runs.
   - **Branch 4a (`ecosystem-check` Fails):** Logs `doc_check_failed` to `auto-handoff.jsonl` and suppresses `agentapi` wake (`0` tokens).
5. **Consolidated Read-Only Review Wake:** `auto_handoff.py` spawns `1` single-line `agentapi new-conversation` per affected project (`shell=False`, `timeout=30 s`). The woken chat uses its read-only `read_file(...)` grants to read the landed plan + repo `AGENTS.md`, summarize steps and risks, and wait for human confirmation before any edit or command.
   - **Branch 5a (Unattended Edit Attempt):** Any `write_file` or shell command attempted before user interaction is auto-denied by Antigravity permissions (`0` `write_file` / `0` `command` grants in `sidecar.json`).
   - **Branch 5b (`projectId` Missing / `agentapi` Error):** Logs `wake_error` (`woken: false`) in `auto-handoff.jsonl`; landed local plan remains intact on disk.
6. **Repeat Tick Guard:** Subsequent 5-minute tick hits `HTTP 304` and `(project_slug, plan_sha256)` `woken: true` dedup -> `0` repeat wakes and `0` AI tokens.

---

### 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance criteria |
| :--- | :--- | :--- | :--- |
| `PA-01` | `P0` | `render_auto_handoff_schedule(..., target="antigravity-sidecar", wake="review")` MUST emit `agent_permissions.access_grants` containing ONLY deterministic `read_file(<abs_path>)` entries for canonical local handoff dirs (`<vault>/_Handoff` or `<handoff_dir>`) and `repo` paths from `projects.json` (plus `0` `write_file(...)`, `0` `command(...)`, and `0` wildcard grants), while `--wake none` MUST omit `agent_permissions`. | `--wake review` JSON contains `agent_permissions.access_grants` with only exact `read_file(...)` entries; `--wake none` JSON has no `agent_permissions` key. |
| `PA-02` | `P0` | `render_auto_handoff_schedule()` MUST accept an optional `registry_path` keyword parameter (defaulting to `_default_registry_path()`) and expose `--registry` on `handoff-sync render-schedule` for deterministic read-only grant generation and unit testing. | Calling `render_auto_handoff_schedule(..., registry_path=tmp_reg)` deduplicates canonical entries (ignoring `alias_of`) without reading `$HOME/.config/google-ecosystem/projects.json`. |
| `PA-03` | `P0` | `_resolve_github_token()` in `git_backends.py` MUST check `explicit`, `GITHUB_TOKEN`, `GH_TOKEN`, `shutil.which("gh")`, and fallback absolute binaries (`/usr/bin/gh`, `/usr/local/bin/gh`, `/opt/homebrew/bin/gh`) before failing closed with `LintError`. | Unit test with empty `PATH` and mocked executable path proves `_resolve_github_token()` executes the fallback absolute `gh` path cleanly. |
| `PA-04` | `P0` | Automated tests in `test_auto_handoff_v1_2.py` MUST add `>= 4` cases covering `PA-01`..`PA-03`, and all `3` `--frozen` test suites MUST pass (`0` failures, `0` `notebook-mcp-proxy/` diffs). | `uv --directory ... run --frozen --python 3.12 pytest -v` passes across all `3` packages (`>= 165` total passed). |
| `PB-01` | `P0` | Private Hub repo `<owner>/agy-handoff-hub` MUST contain `.github/workflows/hub-inbox-lint.yml` matching `docs/templates/hub-inbox-lint.yml` (`permissions: contents: read`, `--frozen`, `0` expression openers in `run:`). | `gh api` read of `.github/workflows/hub-inbox-lint.yml` in `<owner>/agy-handoff-hub` matches template cleanly. |
| `PB-02` | `P0` | Running `hub-inbox-lint.yml` via `workflow_dispatch` AND `on: push` on `<owner>/agy-handoff-hub` MUST complete with `conclusion: success` and `0` repository commits or mutations. | `gh run watch` exits `0` (`conclusion: success`) on both manual dispatch and push. |
| `PB-03` | `P0` | `<owner>/agy-handoff-hub` MUST remain `isPrivate: true` before, during, and after Phase B & C. | `gh repo view <owner>/agy-handoff-hub --json isPrivate` returns `{"isPrivate":true}`. |
| `PC-01` | `P0` | Installing `hub-watcher` via `handoff-sync render-schedule --target antigravity-sidecar --wake review --install` MUST write `$HOME/.gemini/config/sidecars/hub-watcher/sidecar.json` without modifying `$HOME/.gemini/config/config.json`. | `sidecar.json` exists with Mode 2 args and read-only grants; `config.json` remains untouched by CLI/agent. |
| `PC-02` | `P0` | Operator enables `Ecosystem Hub Auto-Handoff` in Antigravity Automations dashboard (`sidecar://dashboard`) with valid project binding. | Automations UI shows `Ecosystem Hub Auto-Handoff` active with bound `projectId`. |
| `PC-03` | `P0` | Pushing `projects/google-ecosystem/inbox/mode2-live-smoke-YYYYMMDD-HHMM.md` (`status: approved`) to `<owner>/agy-handoff-hub` MUST complete the live loop: (a) green `hub-inbox-lint.yml` push run, (b) local landing in `_Handoff/` + remote archive to `inbox/old/`, and (c) `1` consolidated review conversation logged with `woken: true` in `auto-handoff.jsonl`. | Smoke plan file exists in local `_Handoff/`, remote `inbox/old/` archive exists, `auto-handoff.jsonl` records `action: "woken_review", woken: true`, and `1` review chat opens cleanly. |
| `PC-04` | `P0` | Subsequent idle 5-minute tick after smoke test MUST log/execute `not_modified_304` (`0` repeat `agentapi` calls, `0` AI tokens). | No duplicate entry in `auto-handoff.jsonl` or `sidecar_data/hub-watcher/events/` on second tick; cached `ETag` present in `etags.json`. |
| `PC-05` | `P1` | Post-smoke cleanup MUST set `status: implemented` and archive the local smoke note to `_Handoff/old/` (zero deletes) with both Obsidian `ecosystem-check` calls returning `OK`. | `ecosystem-check` exits `0` (`OK`, `0` broken links, `0` secrets, `0` model names) on `Google Ecosystem/` and `_Handoff/`. |

---

### 5. Technical Contracts

#### A. Mode 2 `hub-watcher/sidecar.json` Contract (`https://antigravity.google/docs/sidecars.md`)

```json
{
  "display_name": "Ecosystem Hub Auto-Handoff",
  "description": "Zero-token Hub poller that pulls approved plans and opens one consolidated review conversation per project.",
  "builtin": "schedule",
  "restart_policy": "always",
  "args": [
    "CRON_TZ=Asia/Manila */5 * * * *",
    "/abs/path/to/uv",
    "--directory",
    "/abs/path/to/ecosystem-hub-mcp",
    "run",
    "--frozen",
    "--python",
    "3.12",
    "handoff-sync",
    "auto-pull",
    "--wake",
    "review"
  ],
  "agent_permissions": {
    "access_grants": [
      "read_file(/abs/path/to/Vault/_Handoff)",
      "read_file(/abs/path/to/repo)"
    ]
  }
}
```

- **Strictly forbidden in `agent_permissions`:** `write_file(...)`, `command(...)`, `read_file(*)`, `read_file(/)`, `mcp(*)`.
- **Mode 1 (`--wake none`):** omits `agent_permissions` completely.

#### B. `_resolve_github_token()` Fallback Resolution

1. `explicit` argument (non-empty stripped string)
2. Environment variables `GITHUB_TOKEN`, then `GH_TOKEN`
3. `shutil.which("gh")` -> run `[gh_bin, "auth", "token"]`
4. Fallback absolute candidates (`os.path.isfile(p) and os.access(p, os.X_OK)`): `("/usr/bin/gh", "/usr/local/bin/gh", "/opt/homebrew/bin/gh")`
5. Otherwise fail closed with `LintError`.

#### C. Smoke-Test Lifecycle Transitions

`smoke_pushed` -> `hub_ci_green` -> `sidecar_pulled_and_archived` -> `review_woken` -> `idle_304_verified` -> `archived_local_old`

---

### 6. Non-Functional Requirements

| Property | Quantified Target |
| :--- | :--- |
| Idle poll latency & cost | `< 100 ms` on `HTTP 304`; `0` GitHub rate-limit points; `0` AI model tokens |
| Hub push lint CI runtime | `<= 60 s` typical (`~20–40 s`); `permissions: contents: read`; `0` commits/writes |
| Unattended Mode 2 blast radius | `0` `write_file(...)` grants; `0` `command(...)` grants; `<= 1` `agentapi` wake per updated repo per tick |
| Subprocess safety | `shell=False` on all subprocess calls (`gh`, `ecosystem-check`, `agentapi`); `30 s` `timeout` on `agentapi` |
| Repository & Privacy invariants | `isPrivate: true` on `<owner>/agy-handoff-hub`; `9`-tool MCP lock untouched; `0` secret/PII/`oauth_creds` hits |

---

### 7. Failure Modes & Rollback

| Failure Scenario | Detection | Automated / Operator Handling | Recovery / Rollback |
| :--- | :--- | :--- | :--- |
| Woken chat auto-denies reading plan | Woken chat reports read denied or `sidecar_data/hub-watcher/logs/` shows denial | `PA-01` pre-grants `read_file(...)` for every canonical repo & handoff dir | Regenerate `sidecar.json` via `render-schedule --wake review --install` and reload sidecar |
| Sidecar GUI `PATH` lacks `gh` | `auto-handoff.jsonl` logs `GitHub authentication required` | `PA-03` resolves `/usr/bin/gh`, `/usr/local/bin/gh`, `/opt/homebrew/bin/gh` | Set `GH_TOKEN` or re-run `gh auth login`; verify `gh` executable path |
| Missing `projectId` in `config.json` | `auto-handoff.jsonl` logs `wake_error`; plan still lands in `_Handoff/` | Local Mode 1 sync succeeds intact (`0` data loss); `woken: false` preserved | Select project binding in `[Open Automations Dashboard](sidecar://dashboard)` |
| Multi-window IDE opens under bound `projectId` | Woken chat appears in bound window rather than sibling repo window | Single-line wake prompt names full `<repo>` + `<plan_path>` and `PA-01` grants `read_file(<repo>)` | Read review summary cleanly in chat, or switch to sibling repo window referencing landed file |
| `hub-inbox-lint.yml` flags bad Hub file | GitHub Actions red check on Hub commit | CI is read-only (`0` file moves, local `handoff-sync` unaffected) | Fix bad file in Hub or revert `.github/workflows/hub-inbox-lint.yml` |

- **1-Click Rollback & Abort Criteria:** Disable `Ecosystem Hub Auto-Handoff` in `[Open Automations Dashboard](sidecar://dashboard)` (and optionally delete `$HOME/.gemini/config/sidecars/hub-watcher/sidecar.json` — `0` repo or vault files affected). Abort immediately if any unattended write/shell command runs, any Hub CI run modifies repo contents, or Hub visibility flips to `public`.

---

### 8. Verification Plan

| Requirement ID | Test/proof method | Command or step | Expected result |
| :--- | :--- | :--- | :--- |
| `PA-01` | Unit test in `test_auto_handoff_v1_2.py` | `uv --directory ecosystem-hub-mcp run --frozen --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k agent_permissions -v` | Mode 2 emits exact `read_file(...)` grants (`0` write/command/wildcard); Mode 1 omits `agent_permissions` |
| `PA-02` | Unit test with temp `projects.json` | `uv --directory ecosystem-hub-mcp run --frozen --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k registry_path -v` | Deduplicates canonical entries from supplied `registry_path` cleanly |
| `PA-03` | Unit test with empty `PATH` | `uv --directory ecosystem-hub-mcp run --frozen --python 3.12 pytest tests/test_auto_handoff_v1_2.py -k resolve_github_token -v` | Resolves fallback absolute `gh` path when `PATH=""` and returns token |
| `PA-04` | All `3` `--frozen` suites + isolation scan | Run `--frozen` `pytest -v` in `ecosystem-hub-mcp`, `ecosystem-init`, `notebook-mcp-proxy` + `git diff notebook-mcp-proxy/` | `>= 165` tests passed (`0` failed), empty diff on `notebook-mcp-proxy/` |
| `PB-01` | API inspection on private Hub | `gh api repos/<owner>/agy-handoff-hub/contents/.github/workflows/hub-inbox-lint.yml --jq '.name'` | Returns `hub-inbox-lint.yml` matching read-only template |
| `PB-02` | Live GitHub Actions execution | `gh workflow run hub-inbox-lint.yml -R <owner>/agy-handoff-hub` + `gh run watch --exit-status` | Exits `0` (`conclusion: success`) with `0` commits created |
| `PB-03` | GitHub visibility check | `gh repo view <owner>/agy-handoff-hub --json isPrivate` | Returns `{"isPrivate":true}` |
| `PC-01` | Live CLI install + config diff check | `uv --directory ecosystem-hub-mcp run --frozen --python 3.12 handoff-sync render-schedule --target antigravity-sidecar --wake review --install` | Writes `$HOME/.gemini/config/sidecars/hub-watcher/sidecar.json` without editing `config.json` |
| `PC-02` | Operator UI action & verification | Operator enables `Ecosystem Hub Auto-Handoff` in `sidecar://dashboard` | Sidecar listed active in Automations dashboard with project binding |
| `PC-03` | Live closed-loop smoke plan test | Push approved smoke `.md` to `projects/google-ecosystem/inbox/`, wait up to `<= 5 min` tick, check Hub CI + `_Handoff/` + `auto-handoff.jsonl` + `sidecar_data/hub-watcher/events/` | Hub CI `success`, remote moved to `inbox/old/`, local file landed, `woken: true`, `1` review chat opened |
| `PC-04` | Observe next `5 min` idle tick | Inspect `etags.json`, `auto-handoff.jsonl`, and `sidecar_data/hub-watcher/logs/` after second tick | `HTTP 304` cached idle tick, `0` new rows with duplicate `woken: true`, `0` extra conversations |
| `PC-05` | Post-smoke local archive & vault check | Archive smoke note to `_Handoff/old/` + run `ecosystem-check` on `Google Ecosystem/` and `_Handoff/` | Both `ecosystem-check` calls exit `0` (`OK`) |

---

### 9. Bottlenecks & Trade-offs

1. **Strict Read-Only Mode 2 Permissions vs. Unattended Code Edits:** Limiting `sidecar.json` strictly to `read_file(...)` (`0` `write_file`, `0` `command`) removes unattended blast radius while still letting the woken agent read the plan + repo context and present an actionable summary ready for human go-ahead.
2. **One Global Sidecar `projectId` vs. Multiple Project Windows:** `agentapi new-conversation` binds conversations to the sidecar's single `projectId` rather than accepting `--workspace`. Granting `read_file(...)` across all canonical repos in `projects.json` + naming the target repo path in the prompt lets one lightweight `hub-watcher` review plans cleanly across every registered repo without running `$N$` background daemons.
3. **Antigravity App Dependency for Mode 2 Wakes:** Scheduled sidecars execute only while Antigravity App is open (acceptable for interactive review notifications; operators needing headless overnight sync can optionally pair Mode 1 OS timers).
