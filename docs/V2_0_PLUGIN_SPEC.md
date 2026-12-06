# Implementation Specification: Google Ecosystem `v2.0` Native Antigravity Plugin

**Baseline:** `<owner>/google-ecosystem` (`v1.2.1` + post-release audit, `170/170` `--frozen` `pytest` passing across `113` `ecosystem-hub-mcp`, `43` `ecosystem-init`, and `14` `notebook-mcp-proxy`; `$0.00/mo` cloud steady state; live `hub-inbox-lint.yml` active on private `agy-handoff-hub`).

> **Note:** This canonical spec incorporates six host-runtime refinements verified against the live Antigravity plugin/hook/CLI contract (relative `./bin/ge-hook` in `hooks.json`, explicit non-interactive `agy -p` flags, shared `~/.config/google-ecosystem/state/` root preventing sidecar/UI split-brain, zero standalone-vs-plugin skill duplication, capability-gated Global vs. Aux Pane UI actions, and clean SDK/MCP client boundaries in Phase M2).

---

## Locked Product Decisions (`v2.0`)

1. **Single-Unit Native Antigravity Plugin (`plugin/google-ecosystem/`):** Package `plugin.json`, `mcp_config.json`, `hooks.json`, `rules/AGENTS.md`, `skills/ecosystem-dashboard/`, and an interactive SEP-1865 MCP App side-pane dashboard (`ui://google-ecosystem/dashboard.html`) inside this monorepo alongside a 4th standalone Python 3.12 `uv` workspace (`ecosystem-plugin-mcp/`). Preserve all existing CLIs, the `9`-tool `ecosystem-hub-mcp` server lock, strict ADC isolation in `notebook-mcp-proxy`, and `handler: bcb` / `target_bot:` inbox coexistence.
2. **Antigravity as Home Base (Dual Intake):** Every workflow can start inside Antigravity via (A) a 100% hands-free loop (async Deep Research API + research notebook MCP staging → private Hub `inbox/` → local build → Draft PR) or (B) a 1-click interactive web-planner detour prompt generator.
3. **Configurable Zero-Token Polling + Instant Sync:** Extend `v1.2.1` dual-ETag `HTTP 304` polling to a `1 min` default (`1m / 5m / 15m / manual` selector) paired with a 1-click **Sync Now** button in the side pane (`0` AI tokens and `0` GitHub REST rate-limit points on idle `304` ticks).
4. **Zero Wasted Frontier Quota:** Structured research plans pass deterministic schema validation and route straight to Antigravity without model-driven rewriting.
5. **Per-Project Execution Switch (`Review first` vs. `Auto-build on a branch`):**
   - **`Review first` (Default, Mode 2):** Strict `read_file`-only summary; waits for explicit 1-click **Approve & Build** in the side pane or chat confirmation.
   - **`Auto-build on a branch` (Opt-In, Mode 3):** Isolated `git worktree` on branch `eco/<slug>/<plan-slug>` → pluggable headless coding CLI runner (default unmodified `agy -p`, configurable per project for third-party headless coding CLIs) → hard process-group timeout + `max 1` active build per project + deterministic repo test & secret gate → pushes topic branch and opens a **Draft PR only** (`0` commits/pushes to `main`, `0` auto-merge; `snapshot.md` refreshes only after PR merge).
6. **Optional Pluggable Small Helper (`Off` by Default = `0` Tokens):** Disabled out of the box; when enabled, restricted strictly to rough/unstructured note triage, 3-bullet side-pane previews, and post-merge `snapshot.md` drafting across OpenRouter / OpenAI-compatible endpoints (including local Ollama, `llama.cpp`, and LAN inference servers) or a fast cloud API tier referenced solely via environment variable names (`0` stored secrets).

---

## 1. Goal & End-to-End Workflows

Eliminate manual terminal context-switching while keeping deterministic local control, predictable `$0`-idle token economics, and strict trunk safety:

```text
+--------------------------------------------------------------------------------+
|                     Antigravity IDE (Home Base + Side Pane)                    |
|  [Track A: Hands-Free Deep Research]    [Track B: 1-Click Web-Planner Prompt]  |
+------------------+------------------------------------------+------------------+
                   | (Async API + adaptive poll)              | (User brainstorm)
                   v                                          v
     +---------------------------+              +---------------------------+
     | Research Notebook MCP     |              | Web Planner Connector     |
     | (Dedup source archive)    |              | (Saves approved .md plan) |
     +-------------+-------------+              +-------------+-------------+
                   | (Zero-rewrite plan commit)               |
                   +--------------------+---------------------+
                                        v
                     +-------------------------------------+
                     | Private Hub: projects/<slug>/inbox/ |
                     | (Read-only hub-inbox-lint.yml gate) |
                     +------------------+------------------+
                                        |
              1m Dual-ETag HTTP 304 Poll OR 1-Click "Sync Now"
              (Skips handler:bcb / target_bot: -> 0 collisions)
                                        |
                     +------------------+------------------+
                     | Per-Project Mode Switch (Side Pane) |
                     +--------+-------------------+--------+
                              |                   |
          [Review first (Default, Mode 2)]   [Auto-build on branch (Opt-in, Mode 3)]
                              |                   |
                              v                   v
               Read-only summary in chat;    flock + worktrees/<slug>/<id> (branch eco/*)
               waits for 1-click Approve     -> Pluggable CLI (agy -p | custom_cli)
                       & Build               -> Timeout + Secret/Diff + Repo Test Gate
                                             -> git push branch + gh pr create --draft
                                             -> Post-merge detector updates snapshot.md
```

---

## 2. Constraints, Preserved Invariants & Deep Research Hardening

### 2.1 Non-Negotiable Baseline Invariants (`Do Not Break`)

1. **`ecosystem-hub-mcp` 9-Tool Lock:** `create_server()` in `ecosystem-hub-mcp/src/ecosystem_hub_mcp/server.py` remains frozen at its exact `9` tools; all side-pane UI and orchestration tools live inside `ecosystem-plugin-mcp/`.
2. **Strict ADC Isolation:** `notebook-mcp-proxy/` (`14/14` tests) remains untouched (`google.auth.default()` only; `0` reads of `<CONFIG_DIR>` `oauth_creds` or internal IDE auth tokens).
3. **Zero Deletes & Shared `inbox/` Coexistence:** Superseded notes/plans always archive collision-safely into `old/`; `classify_inbox_consumer()` leaves `handler: bcb`, `target_bot:`, `handler: manual`, and `bot_execution_id` items untouched (`skipped_delegated`).
4. **Upgrade-Safe Official Surfaces & Canonical Shared State Root:** Zero binary patching, zero host CDP injection, zero programmatic edits to `<CONFIG_DIR>/config/config.json` (`sidecar://dashboard` remains operator-controlled). All shared daemon/plugin state (`plugin-config.json`, `dispatch-ledger.json`, `etags.json`, `audit.jsonl`, `locks/`, `worktrees/`, `logs/`) lives in one canonical root `~/.config/google-ecosystem/state/` (`ECOSYSTEM_STATE_DIR`) so the sidecar and MCP plugin never split-brain; `${PLUGIN_DATA}` stores only plugin-private UI preferences (`ui-state.json`).
5. **Zero Skill Shadowing:** `plugin/google-ecosystem/skills/` ships ONLY `ecosystem-dashboard/SKILL.md` so the 4 top-level skills (`ecosystem-loop`, `ecosystem-init`, `handoff-sync`, `handoff-hygiene`) stay cleanly linked in `<CONFIG_DIR>/config/skills/` without duplicate discovery.

### 2.2 Concrete Failure Modes & Hardening Controls

| # | Failure Mode | Root Cause | Mandatory `v2.0` Engineering Control |
| :-: | :--- | :--- | :--- |
| **F1** | **MCP App UI vs. Disk State Drift, Webview Resets & Surface Skew** | Host drops webview state (`localStorage` discarded, no `ui/resource-teardown`), narrow side panes clip popovers, Global sidebar lacks `message`/`toggle-aux-pane`, and UI updates race CLI edits to `projects.json`. | Persist UI view prefs eagerly via `APP_ONLY` `app_save_ui_prefs` to `${PLUGIN_DATA}/ui-state.json` (`0600`); enforce monotonic `state_revision` + `projects_json_sha256` CAS checks in `app_preview_mutation` / `app_confirm_mutation`; use inline accordions/drawers (zero `innerHTML`, zero floating popovers); gate `Open Plan File` (`toggle-aux-pane`) and `Open in New Chat` (`sendMessage`) strictly on `app.getHostCapabilities()`. |
| **F2** | **1-Minute Polling Rate Limits & Retry / Re-Trigger Storms** | `1 min` polling (`1,440` ticks/day) wastes GitHub quota if token changes invalidate ETags, or re-runs failing wakes/builds `60x/hr`. | Scope `etags.json` keys by `(hub_repo, branch, token_sha256[:12])` with serialized conditional `If-None-Match` (`HTTP 304`); guard ticks with `NonBlockingFileLock`; record `(project_slug, plan_sha256)` in `dispatch-ledger.json` (`0600`) with a **3-strike exponential backoff** (`1m -> 5m -> 15m -> quarantined` requiring 1-click **Reset & Retry** in UI). |
| **F3** | **Git Worktree `.git/index.lock` Contention, Pipe Deadlocks & Orphan Cleanup** | Concurrent `git` metadata ops across worktrees collide on `.git/index.lock`; `subprocess.PIPE` deadlocks on verbose test/CLI logs; crashed builds leave dirty worktrees. | Wrap every mutating `git` metadata command (`fetch`, `worktree add/remove/prune`, `push`) in a per-repo POSIX/Windows file lock (`locks/git-<slug>.lock`); redirect runner & test stdout/stderr directly to bounded rotating files (`<= 10 MiB`, `0` OS pipe buffering); check `extensions.worktreeConfig`; verify `ProcessLease` `(pid, start_time)` on startup to prune dead leases safely. |
| **F4** | **Secret Leaks, Hook Failures & `main`-Branch Contamination** | Untrusted inbox text nudges a headless CLI to commit `.env` credentials or push to `main`; `${PLUGIN_ROOT}` is not expanded in `hooks.json` `command` strings. | Use relative `"./bin/ge-hook"` in `hooks.json` (scoped `PreToolUse` on `run_command|write_file|edit_file`); invoke `agy` with explicit non-interactive `--mode auto --sandbox --print-timeout <N>s --output-format json --log-file <path> --disable-slash-commands` and `shell=False`; pre-push gate hard-aborts unless `git symbolic-ref HEAD` matches `^refs/heads/eco/` and `git diff` touches `0` protected paths or `SECRET_PATTERNS`; `gh pr create --draft` only. |
| **F5** | **Deep Research API Async Hangs, HTTP 400 Chaining & Cost Spikes** | Synchronous calls hang (`3-15 min`), dispatching to an active interaction returns `HTTP 400`, or runaway loops burn API quota. | Dispatch strictly async (`background=True`), verify exact Interactions API wire fields against installed `google-genai` SDK before M2, persist `interaction_id` + stream cursor in `research-jobs.json` (`0600`), poll with adaptive backoff (`5s -> 15s -> 30s`), enforce `max_concurrent_jobs = 1`, `daily_job_cap` (default `5`), and hard timeout (`<= 900 s`) with remote cancellation; use official MCP client / direct ADC for Notebook staging (never hand-roll nested stdio over `notebook-mcp-proxy`). |
| **F6** | **Small Helper Quota Creep, Key Leaks & Frontier Plan Rewrites** | Always-on helper burns tokens on clean plans, or UI settings leak raw API keys into disk configs/transcripts. | Default `small_helper.mode = "off"` (`0` calls); deterministic parser short-circuits helper whenever a note already contains valid frontmatter + required headings; store only `credential_env` variable names (`^[A-Z][A-Z0-9_]{2,63}$`, checked silently via `os.environ` presence) with `<untrusted_note>` XML framing and `validate_content()` output filtering. |

---

## 3. Architecture, Schemas & Technical Contracts

### 3.1 Repository & Plugin Bundle Layout

```text
google-ecosystem/
├── plugin/
│   └── google-ecosystem/             # Single-unit Antigravity 2.0 plugin bundle
│       ├── plugin.json               # Official plugin manifest (name, displayName, version, logo, ...)
│       ├── mcp_config.json           # Stdio launcher -> ${PLUGIN_ROOT}/bin/ge-plugin-mcp --data-dir ${PLUGIN_DATA}
│       ├── hooks.json                # Relative ./bin/ge-hook launcher (PreToolUse + Stop, < 15 ms fast path)
│       ├── rules/
│       │   └── AGENTS.md             # Always-on plugin guardrails (trunk safety, zero secrets, hub hygiene)
│       ├── skills/
│       │   └── ecosystem-dashboard/  # Plugin-specific dashboard skill (0 overlap with top-level skills/)
│       │       └── SKILL.md
│       ├── bin/
│       │   ├── ge-plugin-mcp         # Symlink-resolving uv --frozen Python 3.12 launcher
│       │   └── ge-hook               # Pure stdlib O(1) hook dispatcher (< 15 ms fast path)
│       └── assets/
│           └── logo.svg              # Vector plugin icon
├── ecosystem-plugin-mcp/             # 4th standalone Python 3.12 uv workspace (MCP App + Mode 3 + Research)
│   ├── pyproject.toml                # fastmcp>=2.12.0, httpx>=0.27.0; local editable deps on hub-mcp & init
│   ├── uv.lock
│   ├── ui/                           # TypeScript + @modelcontextprotocol/ext-apps + esbuild single-file build
│   │   ├── package.json
│   │   ├── tsconfig.json
│   │   ├── build.mjs                 # Deterministic bundler enforcing <= 409,600 B (<= 400 KiB) & 0 unsafe DOM sinks
│   │   └── src/{app.ts,dom.ts,rpc.ts,types.ts,styles.css}
│   ├── src/ecosystem_plugin_mcp/
│   │   ├── __init__.py
│   │   ├── mcp_server.py             # 1 model-visible UI tool + 7 APP_ONLY action tools
│   │   ├── state.py                  # Revision-CAS JSON store, ProcessLease, 3-strike dispatch-ledger.json
│   │   ├── poller.py                 # 1m/5m/15m/manual dual-ETag Sync Now, Track B detour prompt, schedule helper
│   │   ├── hook_dispatcher.py        # Pure stdlib PreToolUse / Stop safety checks for Mode 3 worktrees
│   │   ├── research_bridge.py        # Phase M2: Track A async Deep Research API + ADC notebook stager
│   │   ├── worktree_runner.py        # Phase M3: flock git worktree manager, CLI runner, test/secret/Draft PR gate
│   │   ├── helper_bridge.py          # Phase M4: opt-in small helper (OpenRouter/Ollama/llama.cpp/LAN & fast cloud tier)
│   │   └── static/dashboard.html     # Pre-built zero-Node single-file MCP App UI bundle
│   └── tests/                        # Dedicated pytest suite
├── ecosystem-hub-mcp/                # Existing package (9-tool server lock preserved; CLI parity maintained)
├── ecosystem-init/                   # Existing package (v2 additive project settings in registry.py)
└── notebook-mcp-proxy/               # Existing package (0 modifications; strict ADC isolation intact)
```

### 3.2 MCP App Server & Side-Pane UI Contract (`mcp_server.py` & `dashboard.html`)

- **Resource:** `ui://google-ecosystem/dashboard.html` (`mimeType: "text/html;profile=mcp-app"`, strict default CSP, `<= 400 KiB` self-contained single-file HTML committed to git so Python/`uv` users need zero Node toolchain at runtime).
- **Tool Surface (`8` tools total: `1` model-visible + `7` `APP_ONLY`):**
  1. `open_ecosystem_dashboard(project_slug: str = "", tab: str = "projects")` *(Model + UI Entrypoint)*: Declares `_meta.ui.resourceUri` and `com.google.antigravity/ui.entrypoints` for both `aux_pane` (*"Google Ecosystem"*) and `global` (*"Ecosystem Command Center"*). Returns `< 512 B` text in `content` plus compact bootstrap metadata in `structuredContent`.
  2. `app_get_state(project_slug: str = "", include_logs: bool = False)` *(`APP_ONLY`, `visibility: ["app"]`)*: Returns `state_revision`, `projects_json_sha256`, registered projects (merged with cached `INDEX.md`, pending local `_Handoff` / `.handoff` plans, quarantined items, Mode 2/Mode 3 state, poller status, capability/milestone flags, and `small_helper` config without secrets).
  3. `app_sync_now(project_slug: str = "")` *(`APP_ONLY`)*: Runs `NonBlockingFileLock`-protected dual-ETag poll via `run_auto_pull(wake="none")` across registered hubs, updating `dispatch-ledger.json` strikes on errors and returning landed/delegated/idle/error counts.
  4. `app_preview_mutation(action: str, payload: dict | None = None)` *(`APP_ONLY`)*: Validates and previews consequential mutations (`set_project_mode`, `set_poll_interval`, `approve_and_build`, `start_deep_research`, `configure_helper`, `reset_quarantine`, `refresh_merged_snapshot`), binding `state_revision` + `projects_json_sha256` and minting a single-use `300 s` `approval_id`.
  5. `app_confirm_mutation(approval_id: str, expected_revision: int | None = None, expected_projects_sha256: str | None = None)` *(`APP_ONLY`)*: Enforces non-expired `approval_id` and strict CAS match before executing the mutation and appending an `0600` `audit.jsonl` record.
  6. `app_generate_detour_prompt(project_slug: str, goal: str)` *(`APP_ONLY`)*: Deterministically renders the **Track B** web-planner prompt (`0` tokens) for 1-click clipboard copy.
  7. `app_save_ui_prefs(active_tab: str, selected_project: str = "")` *(`APP_ONLY`)*: Eagerly writes view selection to `${PLUGIN_DATA}/ui-state.json` (`0600`).
  8. `app_tail_job_log(job_id: str, byte_offset: int = 0)` *(`APP_ONLY`)*: Reads bounded `<= 32 KiB` chunks from `${ECOSYSTEM_STATE_DIR}/logs/<job_id>.log` (strict `^[A-Za-z0-9._-]{1,64}$` validation).

### 3.3 Runner & Config Schemas

- **`runner_profile` Contract (Mode 3):**
  - `"agy"` (default): `[resolved_agy_bin, "-p", single_line_build_prompt, "--mode", "auto", "--sandbox", "--print-timeout", f"{build_timeout_seconds}s", "--output-format", "json", "--log-file", str(log_path), "--disable-slash-commands"]` (`shell=False`).
  - `"custom_cli"`: Validated `custom_runner_argv` (`list[str]`, executable resolved via `shutil.which`, `shell=False`, `{plan_path}` and `{worktree_path}` substitution only; raw shell binaries `sh`, `bash`, `zsh`, `cmd`, `powershell` rejected).

---

## 4. Phased Milestones & Verification Gate (`v2.0.0` Complete)

- **Phase M1 (Done):** Native plugin shell (`plugin/google-ecosystem/`), `ecosystem-plugin-mcp` core (`state.py`, `poller.py`, `hook_dispatcher.py`, 8-tool `mcp_server.py`), single-file TypeScript MCP App dashboard (`<= 400 KiB`), `scripts/install.py --plugin`, CI updates.
- **Phase M2 (Done):** Track A async Deep Research (`research_bridge.py`: `background=True`, `max_concurrent_jobs = 1`, `daily_job_cap`, adaptive `5s -> 15s -> 30s` polling, `<= 900 s` timeout with remote cancel, direct ADC Notebook dedup staging, and lint-clean Hub inbox commit).
- **Phase M3 (Done):** Additive `registry.py` Mode 3 fields + `worktree_runner.py` (`RepoGitLock`, `ProcessLeaseManager`, pluggable `agy -p` / `custom_cli` `shell=False` execution streamed to rotating `<= 10 MiB` logs, deterministic 4-check pre-push gate, `gh pr create --draft`, quarantine patches, and `MERGED`-only `snapshot.md` refresh).
- **Phase M4 (Done):** Opt-in pluggable small helper (`helper_bridge.py`, `mode = "off"` by default; OpenRouter / Ollama / `llama.cpp` / LAN & fast cloud tier; `<untrusted_note>` framing; structured-plan bypass), live `sidecar.json` poll-interval sync, full dashboard wiring, and `v2.0.0` docs.
