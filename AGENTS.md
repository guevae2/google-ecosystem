# AGENTS.md — Contributor & LLM Onboarding Contract

Read this file first before modifying any code, skill, or template in this repository.

## 1. Repository Map & Read Order

```text
google-ecosystem/
├── README.md                  # Public overview, Host Picker Guide, ToS guardrails
├── AGENTS.md                  # THIS FILE: non-negotiable invariants & checks
├── docs/
│   ├── ARCHITECTURE.md        # Deep technical design, flows, and engineering traps
│   ├── WALKTHROUGH.md         # Step-by-step operator guide
│   ├── V2_BLUEPRINT.md        # Unified Hub closed-loop v2 architecture
│   ├── V2_SPEC.md             # Implementation-ready v2 specification
│   ├── V2_0_PLUGIN_SPEC.md    # Native Antigravity v2.0 plugin specification
│   └── guides/                # Human-facing visual HTML manuals (outside LLM read order)
├── ecosystem-hub-mcp/         # Cloud Run / local StreamableHTTP MCP + GCS sync CLI
├── ecosystem-plugin-mcp/      # Native Antigravity MCP App dashboard + poller + hook dispatcher
├── plugin/google-ecosystem/   # Native Antigravity 2.0 plugin bundle (plugin.json, mcp_config, hooks)
├── notebook-mcp-proxy/        # stdio -> StreamableHTTP ADC proxy for Gemini Notebook
├── ecosystem-init/            # Per-project .ecosystem.json init, registry, checker, hygiene
├── colab-helper/              # Single-file Colab Run Card logger (log_run.py)
├── scripts/                   # Cross-platform install.py + Cloud Run deploy-hub.sh
├── skills/                    # Antigravity skills (ecosystem-loop, ecosystem-init, handoff-sync, handoff-hygiene)
├── web-skills/                # Standalone Gemini Web App skill (isolated from Antigravity)
├── .ecosystem.example.json    # Public schema template for per-project manifests
├── .gitignore                 # Excludes .venv/, .env*, .ecosystem.json, local build logs
└── LICENSE                    # MIT
```

**Fast onboarding read order:** `AGENTS.md` → [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) → target package `src/` & `tests/`.

---

## 2. Non-Negotiable Invariants ("Do Not Break")

### Runtime & Tooling
- **Python `3.12` via `uv`:** All four `pyproject.toml` files declare `requires-python = ">=3.12,<3.14"` (matching `python:3.12-slim` in [`Dockerfile`](ecosystem-hub-mcp/Dockerfile)). Always run `uv --directory <pkg> run --python 3.12 ...`.
- **Standalone packages:** Each directory (`ecosystem-hub-mcp`, `notebook-mcp-proxy`, `ecosystem-init`, `ecosystem-plugin-mcp`) is its own `uv` workspace with its own `uv.lock` and tests.

### `ecosystem-hub-mcp` Security & Cloud Run Invariants
- **Strict 9-tool surface (4 v1 + 5 v2 Hub):** `create_server()` must expose ONLY `list_handoff_notes`, `read_handoff_note`, `save_handoff_note`, `archive_handoff_note`, `list_projects`, `read_project_context`, `save_project_plan`, `read_project_plan`, and `archive_project_plan` — zero delete tools, zero shell tools, read-only `_Snapshots/` and `_Runs/` on MCP, and strictly scoped to `_Handoff/`, `_Inbox/`, `_Snapshots/`, and `_Runs/`. All `v1.2.0` Auto-Handoff additions (`auto-pull`, `render-schedule`, `list-inbox`, `read-inbox`, `lint-hub`) stay strictly on the `handoff-sync` CLI.
- **`/health` + `/healthz`:** Always keep `GET /health`! Google Cloud Run's Front End (GFE) intercepts `/healthz` and returns a 404 before requests hit the container.
- **Stateless HTTP + GCS DCR persistence:** Cloud Run uses `stateless_http=True`, `proxy_headers=True`, `GCSKeyValueStore` under `_oauth/`, and `JWT_SIGNING_KEY` from Secret Manager so cold starts do not invalidate OAuth clients.
- **Fail-closed Google OAuth lock:** `AuthConfig.from_env()` fails closed if required OAuth vars are missing; `build_google_auth()` must include `"https://www.googleapis.com/auth/userinfo.email"` in `required_scopes` (FastMCP defaults to `["openid"]`, omitting email claims); both `AllowedEmailMiddleware` (`403`) and `check_allowed_email` enforce `ALLOWED_EMAIL`.
- **Write-time linter (`linter.py`):** Reject filenames failing `^[A-Z]{2,5} [A-Za-z0-9][A-Za-z0-9 _.-]*\.md$`, path traversal, payloads `> 204,800` bytes, secrets, or banned AI model words in prose (URLs inside `https://` and `file://` markdown links are exempt). Preserve `HANDOFF_TZ` / system local TZ handling.
- **Never delete notes:** `archive_note()` moves notes to `old/` with timestamped collision avoidance if a prior archive exists.

### `notebook-mcp-proxy` Invariants
- **Strict ADC isolation (ToS guardrail):** Use `google.auth.default()` ONLY. Never reference or read Antigravity session files (`antigravity`, `oauth_creds`).
- **Naive-UTC expiry + disk reload (`token_manager.py`):** `google-auth` sets `creds.expiry` as a **timezone-naive UTC** `datetime`; normalize before subtracting `now(timezone.utc)` (`<= 300 s` triggers proactive refresh under `asyncio.Lock`). On `force_refresh` or ADC file mtime change, clear cached credentials and reload `google.auth.default()`.
- **Clean `stdio` framing:** Never write logs or debug output to `stdout`; only JSON-RPC lines go to `stdout`. Read `NOTEBOOK_GCP_PROJECT` from env and send `x-goog-user-project`.

### `ecosystem-init` & Obsidian Invariants
- **Preflight collision check before writes:** `scaffolder.py` must walk the entire vault (case-insensitive stems) and raise `CollisionError` *before* creating any file or `.ecosystem.json`.
- **Zero banned AI model words in Obsidian notes:** Notes generated by `scaffolder.py` must NEVER contain banned model/vendor names (`gemini`, `claude`, `gpt-*`, `qwen*`, `deepseek`, `llama*`, etc.) in prose, headings, or tables outside markdown link URLs.
- **Zero deletes in `hygiene.py`:** `ecosystem-hygiene` only moves `status: implemented` notes older than `--max-age-days` into `_Handoff/old/` using collision-safe names.

### Open-Source & Public Repo Hygiene
- **Zero PII / personal paths / secrets:** Never hardcode emails, user home paths (`/home/<user>/...`), GCP project IDs, billing account IDs, or OAuth client IDs in code, tests, skills, or docs. Use `os.path.expanduser("~")`, env vars, or placeholders.
- **Concatenate synthetic secret fixtures:** In unit tests (such as `test_handoff.py`), construct fake `sk-` / `hf_` / `ghp_` / `AKIA` / `AIza` test tokens via string concatenation (`"sk-" + "proj..."`) so GitHub Secret Scanning does not flag fixtures.

---

## 3. Exact Verification Commands

Run all checks cleanly before committing any change:

```bash
# 1. All 4 unit & integration test suites
uv --directory ecosystem-hub-mcp run --frozen --python 3.12 pytest -v
uv --directory notebook-mcp-proxy run --frozen --python 3.12 pytest -v
uv --directory ecosystem-init run --frozen --python 3.12 pytest -v
uv --directory ecosystem-plugin-mcp run --frozen --python 3.12 pytest -v

# 2. UI typecheck & reproducible bundle verification (<= 409,600 B, 0 unsafe sinks)
npm --prefix ecosystem-plugin-mcp/ui run typecheck
node ecosystem-plugin-mcp/ui/build.mjs --check

# 3. Credential isolation check (expect 0 matches)
rg -n "antigravity|oauth_creds" notebook-mcp-proxy/src/
rg -n "oauth_creds" ecosystem-hub-mcp/src/ ecosystem-init/src/ ecosystem-plugin-mcp/src/

# 4. Portability / PII / raw secret scan (verify 0 personal or credential hits)
rg -n --glob '!.venv/**' --glob '!**/__pycache__/**' --glob '!**/.pytest_cache/**' --glob '!**/node_modules/**' \
  "(sk-[A-Za-z0-9_-]{12,}|hf_[A-Za-z0-9]{12,}|ghp_[A-Za-z0-9]{12,}|gho_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}|AIza[0-9A-Za-z_-]{20,}|GOCSPX-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{12,}|billingAccounts)" \
  ecosystem-hub-mcp notebook-mcp-proxy ecosystem-init ecosystem-plugin-mcp plugin colab-helper scripts docs skills web-skills README.md .ecosystem.example.json

# 4. Skills parity check against installed copies (when installed locally)
diff -u skills/ecosystem-loop/SKILL.md ~/.gemini/config/skills/ecosystem-loop/SKILL.md
diff -u skills/ecosystem-init/SKILL.md ~/.gemini/config/skills/ecosystem-init/SKILL.md
diff -u skills/handoff-sync/SKILL.md ~/.gemini/config/skills/handoff-sync/SKILL.md
diff -u skills/handoff-hygiene/SKILL.md ~/.gemini/config/skills/handoff-hygiene/SKILL.md
```
