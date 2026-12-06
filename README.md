# Google AI Ecosystem Stack for Antigravity

[![CI](https://github.com/guevae2/google-ecosystem/actions/workflows/ci.yml/badge.svg)](https://github.com/guevae2/google-ecosystem/actions/workflows/ci.yml)

> **Interactive Visual Guide:** Open the **[1-Paste Operator Manual](https://guevae2.github.io/google-ecosystem/)** (live GitHub Pages) or view [`docs/guides/operator-manual.html`](docs/guides/operator-manual.html) locally.

A small set of CLI tools, MCP servers, and Antigravity skills that tie **Obsidian** (or any plain Markdown folder — VS Code, Antigravity IDE, Logseq, or `docs/`), **GitHub**, **Google Drive**, **Cloud Run**, and **Gemini Notebook** into one workflow. Install it once on your workstation, then turn it on per repo with one command.

> **Obsidian is optional:** Under the hood, everything reads and writes standard `.md` files in ordinary folders—no Obsidian plugins or proprietary APIs required.

I built this because bouncing between web planning chats, notebooks, local code, and GPU runs kept causing the same headaches: plans stuck in chat scrollback, 60-minute Google tokens expiring silently mid-session, and remote writes tripping Obsidian's filename or secret checks.

## What's in this repo

- [`ecosystem-plugin-mcp/`](ecosystem-plugin-mcp/) + [`plugin/google-ecosystem/`](plugin/google-ecosystem/) — Native Antigravity `v2.0.0` MCP App plugin with interactive side-pane dashboard (`open_ecosystem_dashboard` + 7 `APP_ONLY` tools), configurable `1m/5m/15m/manual` dual-ETag polling, Track A async Deep Research + Track B prompt generator, Mode 3 isolated `git worktree` → 4-check pre-push gate → Draft PR runner (`MERGED`-only snapshot refresh), opt-in pluggable small helper (`off` by default; OpenRouter/Ollama/`llama.cpp`/fast cloud tier), and `O(1)` `PreToolUse`/`Stop` worktree safety hooks.
- [`ecosystem-init/`](ecosystem-init/) — Three CLIs (`ecosystem-init`, `ecosystem-check`, `ecosystem-hygiene`) supporting both full Obsidian vaults and `--no-obsidian` plain `.handoff/` folders (with auto-derived tags), unique-tag checks, lint checks (`--plain-folder`), and 14-day archiving into `old/`.
- [`ecosystem-hub-mcp/`](ecosystem-hub-mcp/) — `handoff-sync` CLI supporting zero-server **GitHub (`1A-github`)** and **Hugging Face (`1A-hf`)** private hub repos (`projects/<slug>/` + `projects/INDEX.md` + `-YYYYMMDD-HHMM` filenames), zero-token `auto-pull` (Mode 1 quiet pull / opt-in Mode 2 consolidated review wake) + `render-schedule` (`antigravity-sidecar`, `systemd`, `launchd`, `windows-task`), read-only `list-inbox`/`read-inbox`/`lint-hub`, plus the optional Cloud Run FastMCP server (`9` scoped tools).
- [`notebook-mcp-proxy/`](notebook-mcp-proxy/) — Local `stdio` proxy for `notebook.googleapis.com/mcp` (and optionally `colaboratory.googleapis.com/mcp` via `NOTEBOOK_MCP_ENDPOINT` + `NOTEBOOK_ADC_SCOPES`) using standard Google user ADC credentials, proactive token refresh before expiry, and automatic disk reload after re-login.
- [`colab-helper/`](colab-helper/) — Self-contained `log_run.py` Colab Run Card logger writing `<= 16 KiB` JSON scorecards directly to GitHub, Hugging Face Datasets, GCS `_Runs/`, or Drive `ML-Hub`.
- [`scripts/`](scripts/) — Cross-platform installer ([`install.py`](scripts/install.py)) to sync environments and link Antigravity skills, plus [`deploy-hub.sh`](scripts/deploy-hub.sh) for Cloud Run + GCS + Secret Manager deployment (`--dry-run` supported).
- [`docs/`](docs/) — Architecture notes ([`ARCHITECTURE.md`](docs/ARCHITECTURE.md)), step-by-step operator walkthrough ([`WALKTHROUGH.md`](docs/WALKTHROUGH.md)), and v2 design docs ([`V2_BLUEPRINT.md`](docs/V2_BLUEPRINT.md), [`V2_SPEC.md`](docs/V2_SPEC.md)).
- [`skills/`](skills/) — Antigravity skills (`ecosystem-loop`, `ecosystem-init`, `handoff-sync`, `handoff-hygiene`).
- [`web-skills/`](web-skills/) — Standalone Gemini Web App skill ([`ecosystem-planner/`](web-skills/ecosystem-planner/SKILL.md)) for upload in `Customize → Skills` (isolated from Antigravity).

## How it fits together

```text
Gemini Web App (Planning)
   ├── 1A-github (Recommended): Private Hub Repo projects/<slug>/ ─┐
   ├── 1A-hf (1-Click OAuth):   Private HF Dataset projects/<slug>/┼─► Obsidian _Handoff/ ──► Antigravity Builds
   ├── 1A-cloudrun (Optional):  Cloud Run MCP                      │                               │
   └── 1B (Worldwide $0):       Google Drive AGY-Handoff ──────────┘                               │
                                                                 ┌─────────────────────────────────┴──────────────────┐
                                                                 ▼                                                    ▼
                                                         GitHub (Code & PRs)                         Gemini Notebook (Research Library)
```

Each surface has one job: Obsidian (or any plain Markdown folder) owns local plans and records (`_Handoff/` for incoming plans, `old/` instead of deletes); your **code repos** stay Zero-Touch while an optional private hub repo (`<you>/agy-handoff-hub`) keeps each project isolated under `projects/<slug>/{snapshot.md, inbox/, runs/}` with `projects/INDEX.md` and `-YYYYMMDD-HHMM` filenames; Gemini Notebook acts as your read-heavy research library fed by Antigravity.

## Quick Start (~2 min)

Choose **GitHub Hub (`1A-github`)**, **Hugging Face Hub (`1A-hf`)**, **Cloud Run (`1A-cloudrun`)**, or the **Google Drive bridge (`1B`, works everywhere outside US Developer Mode)**:

1. Clone and run the one-command local installer (syncs all 3 `uv` environments, symlinks all 4 Antigravity skills into `~/.gemini/config/skills/`, and prints the optional `gemini-notebook` JSON snippet):
   ```bash
   git clone https://github.com/guevae2/google-ecosystem.git ~/tools/google-ecosystem
   python3 ~/tools/google-ecosystem/scripts/install.py
   ```
   *(Pass `--copy` instead of symlinks on restricted filesystems, or `--dry-run` to preview.)*
2. Upload [`web-skills/ecosystem-planner/`](web-skills/ecosystem-planner/SKILL.md) once in Gemini Web App under **Customize → Skills**.
3. Pick your handoff bridge in `gemini.google.com/customize/connectors` *(or create Drive folder `AGY-Handoff` for worldwide `1B`)*:
   - **GitHub (`1A-github`, recommended):** Create one private repo (e.g. `<you>/agy-handoff-hub`). In `+ Custom`, enter `https://api.githubcopilot.com/mcp/`, click **`Copy redirect URI`**, create a free GitHub OAuth App at [`github.com/settings/applications/new`](https://github.com/settings/applications/new) (leave wildcard unchecked; keep *Expire user access tokens* checked), and paste Client ID + Secret into Gemini.
   - **Hugging Face (`1A-hf`, 1-click OAuth):** Create one private Dataset repo (`<you>/agy-handoff-hub`). In `+ Custom`, enter `https://huggingface.co/mcp` and connect in one click (`hf_fs`, `hf_fs_write`, `create_repo`).
4. Activate a repository in one command:
   - **New project (create `.ecosystem.json` + Obsidian scaffold):**
     ```bash
     uv --directory ~/tools/google-ecosystem/ecosystem-init run --python 3.12 ecosystem-init \
       --repo /path/to/your-project \
       --project "Your Project Name" \
       --tag YP \
       --vault /path/to/Obsidian\ Vault \
       --handoff-mode 1A-github \
       --hub-repo <you>/agy-handoff-hub
     ```
   - **Existing live repo + existing Obsidian folder (zero files modified in repo or vault):**
     ```bash
     uv --directory ~/tools/google-ecosystem/ecosystem-init run --python 3.12 ecosystem-init \
       --register-only \
       --repo /path/to/existing-project \
       --project "Your Project Name" \
       --tag YP \
       --vault /path/to/Obsidian\ Vault \
       --vault-folder "Existing Obsidian Folder" \
       --handoff-mode 1A-github \
       --hub-repo <you>/agy-handoff-hub
     ```
5. Save an approved `-YYYYMMDD-HHMM.md` plan via Gemini Web App (`ecosystem-planner`), then tell Antigravity **`run handoff-sync`** to lint, auto-tag `<TAG>`, archive consumed files to `inbox/old/`, and land it in `_Handoff/`.

## Regional Note (Gemini Web App Developer Mode)

> [!NOTE]
> Custom remote MCP connectors (`gemini.google.com/customize/connectors`, **Developer Mode**) are rolling out **US-first**. If that setting isn't available on your account or region yet, use the **Google Drive bridge** (`--handoff-mode 1B`), which works anywhere today at `$0`.

## Choosing a Handoff Bridge (Recommended Order)

| Option | Cost | Cloud Setup? | Per-Project Folders + Git Diffs? | Notes |
| :--- | :---: | :--- | :---: | :--- |
| **1. GitHub Hub *(mode `1A-github`)* ★** | `$0` | No (~2 min OAuth App) | **Yes** (`projects/<slug>/`) | Dedicated private repo keeps code repos Zero-Touch; best Markdown readability & diffs (`projects/INDEX.md` auto-updated on snapshot); syncs via `gh` / `GITHUB_TOKEN`. |
| **2. Hugging Face Hub *(mode `1A-hf`)* ★** | `$0` | No (1-click OAuth) | **Yes** (`projects/<slug>/`) | Fastest custom MCP setup (`https://huggingface.co/mcp`); great for ML workflows, datasets, and Colab run cards (`HF_TOKEN`). |
| **3. GCP Cloud Run Hub *(mode `1A-cloudrun`)* ** | `$0` Always-Free (`~$0.12/mo` secrets) | Yes (GCS + Secret Manager) | Flat prefixes (`_Inbox/`, `_Snapshots/`) | Strict **write-time** server linter before bytes land, OAuth DCR persisted in GCS `_oauth/`. |
| **4. Google Drive bridge *(mode `1B`, worldwide fallback)* ** | `$0` | No | Docs folder (`AGY-Handoff`) | Works in every region outside US Developer Mode via Antigravity `gdrive`/`gdocs` plugins. |

## Weekly Cleanup, Optional Auto-Handoff & Native Plugin (`v2.0.0`)

- **Native Antigravity Plugin (`v2.0.0`):** Run `python3 scripts/install.py --plugin` to link `plugin/google-ecosystem/` into `~/.gemini/config/plugins/google-ecosystem` (interactive side-pane dashboard, Track A/B research, Mode 3 worktree Draft-PR runner, opt-in small helper, and `O(1)` worktree safety hooks; see [`docs/V2_0_PLUGIN_SPEC.md`](docs/V2_0_PLUGIN_SPEC.md)).
- **Auto-Handoff (`$0`, opt-in):** Run `scripts/install.py --auto-handoff mode1` (quiet `ETag 304` pull via `antigravity-sidecar` or OS schedulers, `0` AI tokens when idle) or `--auto-handoff mode2` (same `0`-token pre-check, opening `1` consolidated review-first `agentapi new-conversation` per updated project). Copy [`docs/templates/hub-inbox-lint.yml`](docs/templates/hub-inbox-lint.yml) into your private Hub repo for instant read-only `on: push` lint validation.
- **No Obsidian? Use `--no-obsidian`:** Pass `--no-obsidian` (tag auto-derived if omitted) to store plans cleanly in `<repo>/.handoff/` or inspect Hub plans directly via `handoff-sync list-inbox` / `read-inbox`.
- **Weekly Hygiene:** Run `handoff-hygiene` weekly through Antigravity `/schedule` or a Linux `systemd --user` timer against `_Handoff/` (or `.handoff/` with `--plain-check`). See [`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md) and [`skills/handoff-hygiene/SKILL.md`](skills/handoff-hygiene/SKILL.md).

## Terms of Service Guardrails

- Never extract, copy, or proxy Antigravity's internal consumer OAuth tokens; every bridge here uses documented OAuth 2.1 or standard Google ADC credentials.
- Don't script or scrape consumer web UIs; interact with browser apps directly or through official MCP and API endpoints.
- Keep secrets out of Obsidian notes and Git; `linter.py` and `ecosystem-check` block keys at write time, while runtime secrets live in Secret Manager or local environment variables.
- Follow dataset and telemetry terms when sending data to Colab, Drive, or Google Cloud APIs.

## Documentation

- **For Humans (Live Visual Guide):** **[Operator Manual (GitHub Pages)](https://guevae2.github.io/google-ecosystem/)** — 1-paste guided setup (new or existing repos), closed-loop animated walkthrough, Drive vs. Cloud Run guide, and searchable FAQ ([local offline copy](docs/guides/operator-manual.html))
- **Walkthrough:** [`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md) — step-by-step setup and daily usage
- **Architecture:** [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — system map, module layout, and design notes
- **Contributor & Agent Guide:** [`AGENTS.md`](AGENTS.md) — invariants and verification checks
- **Example Config:** [`.ecosystem.example.json`](.ecosystem.example.json) — sample per-project manifest
- **License:** MIT — [`LICENSE`](LICENSE)
