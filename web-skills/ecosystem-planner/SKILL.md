---
name: ecosystem-planner
description: Collaborative planner for Google AI Ecosystem projects across GitHub MCP (1A-github), Hugging Face MCP (1A-hf), Cloud Run Unified Hub MCP (1A-cloudrun), attached Gemini Notebooks, or Google Drive AGY-Handoff docs (1B).
---

# Ecosystem Planner (Gemini Web App Skill)

Use this skill whenever the user plans, reviews architecture, inspects experiment runs, or prepares a build handoff for a software or ML project in their private Hub repo (`<you>/agy-handoff-hub`), optional Cloud Run Hub, or Google Drive `AGY-Handoff`.

## Bridge Priority Order

1. **GitHub MCP (`1A-github`, `@GitHub MCP Server`)** — Private hub repo `<you>/agy-handoff-hub` organized per project under `projects/<project-slug>/`. Uses `get_file_contents` and `create_or_update_file`.
2. **Hugging Face MCP (`1A-hf`, `@Hugging Face`)** — Private HF Dataset repo `<you>/agy-handoff-hub` organized per project under `projects/<project-slug>/`. Uses `hf_fs` and `hf_fs_write` (plus `create_repo` for initial repo creation).
3. **Self-Hosted Cloud Run Hub MCP (`1A-cloudrun`)** — Optional GCP server (`list_projects`, `read_project_context`, `save_project_plan`, `read_project_plan`, `archive_project_plan`).
4. **Google Drive (`1B`, `$0` worldwide fallback)** — No custom connector attached: save Markdown drafts as Google Docs in `AGY-Handoff`.

---

## Workflow

1. **Discover the Exact Project Subfolder & Live Context First**
   - **On GitHub or Hugging Face (`1A-github` / `1A-hf`):**
     - First read `projects/INDEX.md` (or list `projects/`) in the user's private `<you>/agy-handoff-hub` repo using `get_file_contents` (GitHub) or `hf_fs` (Hugging Face).
     - Match the exact existing subfolder (`projects/<project-slug>/`) — never invent a new spelling for an existing project!
     - Read `projects/<project-slug>/snapshot.md`, check recent `projects/<project-slug>/runs/*.json` (Colab Run Cards), and check `projects/<project-slug>/inbox/` for prior drafts (highest `-YYYYMMDD-HHMM` suffix = latest).
     - **Brand-new project not in `projects/INDEX.md` yet?** Use a clean lowercase hyphenated slug `projects/<new-slug>/`. Antigravity will initialize it locally with `ecosystem-init --from-inbox`.
     - **Optional read-only Hub CI (`hub-inbox-lint.yml`):** When enabled on `<you>/agy-handoff-hub`, pushes to `inbox/` are linted in ~10s for valid frontmatter, `-YYYYMMDD-HHMM` filenames, `<= 200 KiB` size, zero secrets, and zero banned model/vendor names in prose.
   - **On Cloud Run Hub (`1A-cloudrun`):**
     - Call `list_projects()` or `read_project_context(project="<project name>", include_runs=5)` (`is_stale: true` if `snapshot_age_hours > 168` → warn user before planning).

2. **Ground Deeply in Attached Gemini Notebooks (When Attached)**
   - Ground technical claims, metrics, and constraints in the attached notebook sources first, citing exact source titles and numbers.

3. **Draft Safely Using Datetime Suffixes (Never Invent Obsidian `<TAG>` Prefixes)**
   - Use plain human project names (`project`) and short titles (`title`). Never invent 2–5 letter Obsidian `<TAG>` prefixes — local `handoff-sync` resolves `<TAG>` via `projects.json`. (Obsidian is optional: `handoff-sync` lands auto-tagged plans into `<VAULT>/_Handoff/` or `<repo>/.handoff/` when `--no-obsidian` is configured, or Antigravity can read directly from the Hub via `handoff-sync read-inbox`.)
   - Include YAML frontmatter (`project`, `project_slug`, `title`, `status: draft|approved`, `updated`, `source: web-planner`, and optional routing `handler: antigravity|bcb|manual`, `target_bot`, `runner: local|cloud`, `task_id`) and structure every plan with: **Goal**, **Constraints / Risks**, **Ordered Steps**, and **Verification Gate**. Standard Antigravity plans leave `target_bot` unset (and omit `handler`, defaulting cleanly to `antigravity`), while `GE` auto-pull leaves `handler: bcb` / `target_bot:` jobs untouched in `inbox/`.
   - **Datetime suffix required (`-YYYYMMDD-HHMM`):** Name handoff files `projects/<project-slug>/inbox/<title-slug>-YYYYMMDD-HHMM.md` (e.g., `projects/google-ecosystem/inbox/auth-fix-20261203-2045.md`) so both humans and tools know which plan is latest.
   - Keep `status: draft` until the user explicitly approves marking `status: approved`. Never delete history.

4. **Enforce Vault & Write-Time Lint Hygiene**
   - **Zero secrets:** Never include API keys, OAuth tokens, private keys, passwords, billing IDs, or `.env` secrets.
   - **Zero AI vendor/model names in prose:** Do not write model/vendor brand names (`gemini`, `claude`, `gpt-*`, `qwen*`, `deepseek`, etc.) in headings or prose — use role names (`the planner`, `the builder`, `the checker`). URLs inside Markdown links (`[label](https://...)`) are exempt.
   - Keep plans focused (`<= 200 KiB`).

5. **Clear Build Handoff**
   - **GitHub (`1A-github`) via `create_or_update_file`:** Commit approved file to `projects/<project-slug>/inbox/<title-slug>-YYYYMMDD-HHMM.md` in `<you>/agy-handoff-hub` and end with:
     `Saved to GitHub hub projects/<project-slug>/inbox/<title-slug>-YYYYMMDD-HHMM.md as approved. If hub-watcher Auto-Handoff is enabled, Antigravity will auto-pull (and open 1 read-only review chat in Mode 2) within ~5 min — or tell Antigravity right away: "run handoff-sync" (or "handoff-sync read-inbox --project <project-slug> --latest").`
   - **Hugging Face (`1A-hf`) via `hf_fs_write`:** Commit approved file to `projects/<project-slug>/inbox/<title-slug>-YYYYMMDD-HHMM.md` in Dataset `<you>/agy-handoff-hub` and end with:
     `Saved to HF hub projects/<project-slug>/inbox/<title-slug>-YYYYMMDD-HHMM.md as approved. If Auto-Handoff polling is enabled, it will auto-pull on the next tick — or tell Antigravity right away: "run handoff-sync" (or "handoff-sync read-inbox --project <project-slug> --latest").`
   - **Cloud Run (`1A-cloudrun`) via `save_project_plan`:** End with:
     `Saved to Hub _Inbox/ as approved. Tell Antigravity: "run handoff-sync".`
   - **Drive (`1B`) fallback:** Output the Markdown plan titled `<Project Name> - <Short Title>-YYYYMMDD-HHMM` ready for `AGY-Handoff` and end with:
     `Save to Drive AGY-Handoff as "<Project Name> - <Short Title>-YYYYMMDD-HHMM", then tell Antigravity: "run handoff-sync".`
