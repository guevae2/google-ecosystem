# Setup & Usage Walkthrough

How to set everything up on a fresh machine, activate it on a project, move plans from Gemini Web App into Obsidian, connect Gemini Notebook, log Colab runs, and keep `_Handoff/` clean.

## 1. One-time install

You need Python `3.12+` (or `uv`, which pulls Python 3.12 on its own), an [Obsidian](https://obsidian.md/) vault (or any plain Markdown folder — VS Code, Antigravity IDE, Logseq, or `docs/`), and Antigravity (plus its `gdrive`/`gdocs` plugins if you use the default Drive bridge). Install `gcloud` and `gh` if you plan to deploy to Cloud Run or push PRs.

Clone the repo anywhere (for example `~/tools/google-ecosystem`) and run the one-command installer to sync all three packages and symlink all four Antigravity skills (`ecosystem-loop`, `ecosystem-init`, `handoff-sync`, `handoff-hygiene`):

```bash
REPO_DIR="$HOME/tools/google-ecosystem"
python3 "$REPO_DIR/scripts/install.py"
```

Then upload [`web-skills/ecosystem-planner/`](../web-skills/ecosystem-planner/SKILL.md) once in Gemini Web App under **Customize → Skills** (use `--copy` instead of symlinks on restricted filesystems). Inside Antigravity, you can also use **Settings Search** (`MCP`, `Plugins`, or `Skills`) to jump straight to configuration screens without hunting through tabs.

## 2. Activate a project

For an **existing live repo + existing Obsidian folder** (touches zero files in either directory; writes only to `~/.config/google-ecosystem/projects.json`), run `--register-only`:

```bash
uv --directory "$REPO_DIR/ecosystem-init" run --python 3.12 ecosystem-init \
  --register-only \
  --repo ~/projects/live-project \
  --project "Live Project" \
  --tag LP \
  --vault "$HOME/Documents/Obsidian Vault" \
  --vault-folder "Existing Obsidian Folder"
```

For a **brand-new project**, pick a short uppercase tag (2 to 5 letters, like `EX`) that isn't already used anywhere else in your Obsidian vault:

```bash
uv --directory "$REPO_DIR/ecosystem-init" run --python 3.12 ecosystem-init \
  --repo ~/projects/example-app \
  --project "Example App" \
  --tag EX \
  --vault "$HOME/Documents/Obsidian Vault" \
  --handoff-mode 1B
```

This writes `~/projects/example-app/.ecosystem.json` and creates `~/Documents/Obsidian Vault/Example App/` (`EX Start here.md`, `Record - Example App.md`, `Work/`, `Diary/`, `Lessons/`, `Guides/`, `Decisions/`, `Templates/`, `EX Files map.md`, `EX Tools and access.md`, `old/`) along with `_Handoff/old/`. If any target filename already exists anywhere else in the vault, it aborts before writing anything.

Run the checker to verify everything links cleanly:

```bash
uv --directory "$REPO_DIR/ecosystem-init" run --python 3.12 ecosystem-check \
  --vault "$HOME/Documents/Obsidian Vault" \
  --folder "$HOME/Documents/Obsidian Vault/Example App" \
  --prefix EX \
  --master "Record - Example App.md"
```

Expect output starting with `doc check: OK - notes 11; broken links 0; missing files 0; lines past end 0; duplicate names 0; model names 0; key-like 0`.

## 3. Sync plans via GitHub, Hugging Face, or Google Drive (`$0`, Recommended)

Every zero-server bridge uses readable per-project folders (`projects/<project-slug>/{snapshot.md, inbox/, inbox/old/, runs/}`), an auto-maintained `projects/INDEX.md`, and `-YYYYMMDD-HHMM` datetime suffixes so latest plans stay unmistakable.

### Option A · Private GitHub Hub Repo (`1A-github`, Best Readability)
1. Create one private repo on GitHub (for example `<you>/agy-handoff-hub`) so your active code repos remain 100% untouched.
2. In Gemini Web App (`gemini.google.com/customize/connectors` → `+ Custom`), paste `https://api.githubcopilot.com/mcp/`, click **`Copy redirect URI`**, create a free GitHub OAuth App at `github.com/settings/applications/new` (keep wildcard unchecked; keep *Expire user access tokens* checked), and paste its Client ID + Client secret back into Gemini.
3. Pull approved plans from `projects/*/inbox/` into Obsidian `_Handoff/` (requires `gh auth login` or `GITHUB_TOKEN`):
   ```bash
   uv --directory "$REPO_DIR/ecosystem-hub-mcp" run --python 3.12 handoff-sync pull \
     --github-repo "<you>/agy-handoff-hub" \
     --dest "$HOME/Documents/Obsidian Vault/_Handoff" \
     --status approved \
     --doc-check
   ```

### Option B · Private Hugging Face Dataset Repo (`1A-hf`, 1-Click OAuth)
1. Create one private HF Dataset repo (`<you>/agy-handoff-hub`).
2. In Gemini Web App (`+ Custom`), paste `https://huggingface.co/mcp` and sign in with one click (`hf_fs`, `hf_fs_write`, `create_repo`).
3. Pull approved plans locally (requires `HF_TOKEN` or `hf auth login`):
   ```bash
   uv --directory "$REPO_DIR/ecosystem-hub-mcp" run --python 3.12 handoff-sync pull \
     --hf-repo "<you>/agy-handoff-hub" \
     --dest "$HOME/Documents/Obsidian Vault/_Handoff" \
     --status approved \
     --doc-check
   ```

### Option C · Google Drive bridge (`1B`, Worldwide Fallback)

If you don't want any custom connector (or Developer Mode isn't available in your region yet), use the Drive bridge:

1. Create a folder named `AGY-Handoff` in Google Drive (`My Drive`).
2. Save or export your plan from Gemini Web App as a Google Doc in `AGY-Handoff`, named something like `EX plan - initial-architecture-20261203-2045`.
3. Ask Antigravity to run `handoff-sync` on `AGY-Handoff`. It exports Markdown through the `gdrive`/`gdocs` plugin, strips stray secrets or AI model names, archives any older local file into `_Handoff/old/`, and writes `Obsidian Vault/_Handoff/EX plan - initial-architecture-20261203-2045.md`.

## 4. Optional: Cloud Run MCP server

If Developer Mode (`gemini.google.com/customize/connectors`) is enabled on your account and you want Gemini Web App to write plans straight into Cloud Storage even when your laptop is asleep, you can preview and run the one-command deployer [`scripts/deploy-hub.sh`](../scripts/deploy-hub.sh) (`./scripts/deploy-hub.sh --dry-run`), or follow the 5 manual steps below:

1. Enable the required Cloud APIs (`run`, `artifactregistry`, `cloudbuild`, `storage`, `secretmanager`, `iam`):
   ```bash
   PROJECT_ID="your-gcp-project-id"
   BUCKET="agy-handoff-${PROJECT_ID}"
   REGION="us-central1"
   ALLOWED_EMAIL="you@example.com"

   gcloud services enable run.googleapis.com artifactregistry.googleapis.com \
     cloudbuild.googleapis.com storage.googleapis.com secretmanager.googleapis.com \
     iam.googleapis.com \
     --project="$PROJECT_ID"
   ```
2. Create a private GCS bucket with uniform bucket-level access (UBLA) and public access prevention enabled:
   ```bash
   gcloud storage buckets create "gs://$BUCKET" \
     --project="$PROJECT_ID" \
     --location="$REGION" \
     --uniform-bucket-level-access \
     --public-access-prevention
   ```
3. In Google Cloud Console (`Google Auth Platform -> Clients`), create an OAuth 2.0 Web Client, add your email under `Audience -> Test users` while the app is in Testing mode, and set the redirect URI to `https://<YOUR_CLOUD_RUN_URL>/auth/callback` once Cloud Run prints the URL.
4. Create a dedicated Cloud Run runtime service account (`ecosystem-hub-mcp`), store the OAuth client secret and a random JWT signing key in Secret Manager, and grant least-privilege access (`roles/secretmanager.secretAccessor` on those two secrets and `roles/storage.objectUser` on the GCS bucket):
   ```bash
   RUNTIME_SA="ecosystem-hub-mcp@${PROJECT_ID}.iam.gserviceaccount.com"
   gcloud iam service-accounts create ecosystem-hub-mcp \
     --project="$PROJECT_ID" \
     --display-name="Ecosystem Hub MCP Runtime"

   openssl rand -hex 32 | gcloud secrets create jwt-signing-key --data-file=- --project="$PROJECT_ID"
   gcloud secrets create oauth-client-secret --data-file=/path/to/oauth-secret.txt --project="$PROJECT_ID"

   for secret_name in jwt-signing-key oauth-client-secret; do
     gcloud secrets add-iam-policy-binding "$secret_name" \
       --project="$PROJECT_ID" \
       --member="serviceAccount:${RUNTIME_SA}" \
       --role="roles/secretmanager.secretAccessor"
   done

   gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
     --member="serviceAccount:${RUNTIME_SA}" \
     --role="roles/storage.objectUser"
   ```
5. Deploy to Cloud Run with `--service-account="$RUNTIME_SA"` and `min-instances=0` so idle cost stays `$0`:
   ```bash
   gcloud run deploy ecosystem-hub-mcp \
     --source "$REPO_DIR/ecosystem-hub-mcp" \
     --project="$PROJECT_ID" \
     --region="$REGION" \
     --service-account="$RUNTIME_SA" \
     --allow-unauthenticated \
     --min-instances=0 \
     --max-instances=2 \
     --memory=512Mi \
     --cpu=1 \
     --set-env-vars="AUTH_MODE=google,HANDOFF_GCS_BUCKET=$BUCKET,HANDOFF_GCS_PREFIX=_Handoff,HANDOFF_OAUTH_PREFIX=_oauth,ALLOWED_EMAIL=$ALLOWED_EMAIL,OAUTH_CLIENT_ID=<WEB_CLIENT_ID>,BASE_URL=https://<YOUR_CLOUD_RUN_URL>" \
     --set-secrets="OAUTH_CLIENT_SECRET=oauth-client-secret:latest,JWT_SIGNING_KEY=jwt-signing-key:latest"
   ```
6. Open `gemini.google.com/customize/connectors`, click **Connect to an MCP server**, enter `https://<YOUR_CLOUD_RUN_URL>/mcp` (leave Client ID & Secret blank so Dynamic Client Registration handles it), and sign in.
7. Pull approved notes into local Obsidian:
   ```bash
   uv --directory "$REPO_DIR/ecosystem-hub-mcp" run --python 3.12 handoff-sync pull \
     --bucket "$BUCKET" \
     --dest "$HOME/Documents/Obsidian Vault/_Handoff" \
     --status approved \
     --include-inbox \
     --doc-check
   ```

## 5. Optional: Gemini Notebook proxy

To let Antigravity list, create, and add markdown or URL sources directly into `notebook.google.com` without hitting 60-minute token expiry failures:

1. Enable `notebook.googleapis.com` on your GCP project and visit `https://notebook.google.com` once in a browser.
2. Create your own Desktop OAuth client in Cloud Console (Google blocks the `auth/notebook` permission on the shared default `gcloud` CLI client) and save the JSON at `~/.config/gcloud/notebook-desktop-client.json` (`chmod 600`).
3. Log in your local Google Application Default Credentials (ADC):
   ```bash
   gcloud auth application-default login \
     --client-id-file="$HOME/.config/gcloud/notebook-desktop-client.json" \
     --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook"
   gcloud auth application-default set-quota-project "$PROJECT_ID"
   ```
4. Register `gemini-notebook` in `~/.gemini/config/mcp_config.json`:
   ```json
   {
     "mcpServers": {
       "gemini-notebook": {
         "command": "uv",
         "args": [
           "--directory", "/path/to/google-ecosystem/notebook-mcp-proxy",
           "run", "--python", "3.12", "notebook-mcp-proxy"
         ],
         "env": {
           "NOTEBOOK_GCP_PROJECT": "your-gcp-project-id"
         }
       }
     }
   }
   ```
5. Reload MCP servers in Antigravity and ask it to list notebooks or add a source. Grounded chat Q&A and Audio Overviews still happen in `notebook.google.com` or Gemini Web App.

## 6. Optional: Colab GPU runs — Hosted MCP, `agy` in Colab, & Drive `ML-Hub`

### A. Drive `ML-Hub` & `colab-helper/log_run.py`
1. Create `My Drive/ML-Hub/` with subfolders `datasets`, `checkpoints`, `colab-runs`, and `media`.
2. In Colab, store heavy weights/datasets in `ML-Hub/`, then call `log_run()` from [`colab-helper/log_run.py`](../colab-helper/log_run.py) (or run `agy` natively inside the Colab terminal) to write compact `<= 16 KiB` JSON Run Cards into `projects/<slug>/runs/` (GitHub/HF) or `My Drive/ML-Hub/colab-runs/<run_id>.json`.
3. Pull or inspect metrics cleanly in Antigravity and Gemini Web App.

### B. Optional: Colab Hosted MCP (`https://colaboratory.googleapis.com/mcp`)
Google's hosted Colab MCP exposes `10` runtime/session tools (`list_runtime_specs`, `list_runtimes`, `create_runtime`, `create_session`, `execute_code`, etc.). Because `notebook-mcp-proxy` already supports custom endpoints and OAuth scopes, you can reuse the exact same `stdio` proxy:

1. Enable `colaboratory.googleapis.com` on your GCP project (if `gcloud services enable` fails in your region/project, enable it in Cloud Console under `APIs & Services -> Library -> colaboratory.googleapis.com`):
   ```bash
   gcloud services enable colaboratory.googleapis.com --project="$PROJECT_ID"
   ```
2. Refresh local ADC with the `colaboratory` scope **alongside** your existing `notebook` scope (so `gemini-notebook` stays authorized; pass `--client-id-file` with your GCP Desktop OAuth JSON):
   ```bash
   gcloud auth application-default login \
     --client-id-file="$HOME/.config/gcloud/notebook-desktop-client.json" \
     --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook,https://www.googleapis.com/auth/colaboratory"
   ```
3. Add a `"google-colab"` entry to `~/.gemini/config/mcp_config.json` (use Antigravity **Settings Search** → `MCP` to reload):
   ```json
   "google-colab": {
     "command": "uv",
     "args": [
       "--directory", "/path/to/google-ecosystem/notebook-mcp-proxy",
       "run", "--python", "3.12", "notebook-mcp-proxy"
     ],
     "env": {
       "NOTEBOOK_MCP_ENDPOINT": "https://colaboratory.googleapis.com/mcp",
       "NOTEBOOK_ADC_SCOPES": "https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/colaboratory",
       "NOTEBOOK_GCP_PROJECT": "your-gcp-project-id"
     }
   }
   ```
   *(ToS note: use Colab runtimes for interactive notebooks and batch jobs only, never 24/7 persistent servers.)*

### C. Active Creative Perks (`flow.google` & Gemini API)
- Spend Google AI Ultra media credits directly at [`https://flow.google`](https://flow.google) (or interactively in Antigravity's browser) and export large clips/renders into `My Drive/ML-Hub/media/` — never write headless web scrapers for consumer UIs. For scripted media generation, use the official `gemini-api` CLI / Veo models with your API credits.
- Skip deprecated or sunset tools (`Jules`, `Whisk`, `Project Mariner`) — do not wire them into new workflows.

## 7. Weekly `_Handoff/` cleanup

Preview what would be archived (moves `status: implemented` notes older than 14 days to `_Handoff/old/`, flags stale drafts, checks vault links):

```bash
uv --directory "$REPO_DIR/ecosystem-init" run --python 3.12 ecosystem-hygiene \
  --handoff-dir "$HOME/Documents/Obsidian Vault/_Handoff" \
  --vault "$HOME/Documents/Obsidian Vault" \
  --project-folder "$HOME/Documents/Obsidian Vault/Example App" \
  --master "Record - Example App.md" \
  --dry-run --json
```

Drop `--dry-run` when you're ready to move files, and schedule it weekly with `/schedule` or a Linux `systemd --user` timer (see [`README.md`](../README.md#weekly-cleanup--optional-auto-handoff-v120)).

## 8. `v1.2.0` Auto-Handoff, `--no-obsidian` & Read-Only Hub CI (`$0`, Opt-In)

1. **Use without Obsidian (`--no-obsidian`):**
   ```bash
   uv --directory "$REPO_DIR/ecosystem-init" run --python 3.12 ecosystem-init \
     --repo /path/to/repo --project "Sample App" --no-obsidian \
     --handoff-mode 1A-github --hub-repo "<you>/agy-handoff-hub"
   ```
   Plans land in `<repo>/.handoff/` (`--tag` auto-derived if omitted). Validate via `ecosystem-check --plain-folder /path/to/repo/.handoff` or skip local storage altogether using `handoff-sync list-inbox` / `read-inbox`.
2. **Mode 1 (Quiet Auto-Pull, `0` AI tokens) vs. Mode 2 (Opt-In Review Wake):**
   - **Preview:** `uv --directory "$REPO_DIR/ecosystem-hub-mcp" run --python 3.12 handoff-sync auto-pull --wake none --dry-run`
   - **Render / install single global Antigravity sidecar (`hub-watcher`) or OS timer (`systemd`, `launchd`, `windows-task`):**
     ```bash
     python3 "$REPO_DIR/scripts/install.py" --auto-handoff mode1 --dry-run
     # Or Mode 2 (consolidates new approved plans into 1 review-first agentapi new-conversation per repo):
     uv --directory "$REPO_DIR/ecosystem-hub-mcp" run --python 3.12 handoff-sync render-schedule --target antigravity-sidecar --wake review --install
     ```
     Then enable `sidecars.hub-watcher.enabled: true` (plus `projectId` for Mode 2) in `~/.gemini/config/config.json`. `GE` skips any Hub item addressed to `handler: bcb`, `target_bot:`, or `handler: manual` cleanly.
3. **Read-Only Hub Push Linter CI:** Copy [`docs/templates/hub-inbox-lint.yml`](templates/hub-inbox-lint.yml) to `.github/workflows/hub-inbox-lint.yml` inside your **private** Hub repo for instant `on: push` validation (`permissions: contents: read`, zero races with local pull).

## Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `This app is blocked` during `gcloud auth application-default login` | Google blocks `auth/notebook` on the default `gcloud` CLI client | Pass `--client-id-file` with your own GCP Desktop OAuth JSON. |
| `403 Request had insufficient authentication scopes` on `google-colab` MCP | Current ADC token lacks `https://www.googleapis.com/auth/colaboratory` | Re-run `gcloud auth application-default login` including both `auth/notebook` and `auth/colaboratory` in `--scopes`, and set `NOTEBOOK_ADC_SCOPES` on the `google-colab` entry. |
| `Colab API has not been used in project ... or it is disabled` | `colaboratory.googleapis.com` is not enabled on `NOTEBOOK_GCP_PROJECT` | Run `gcloud services enable colaboratory.googleapis.com --project="$PROJECT_ID"` (or enable `colaboratory.googleapis.com` in Cloud Console APIs & Services) and retry after propagation. |
| Login fails with `(missing_code)` / *"This site can't be reached"* | A local health-check script curled `localhost:8085-8184` before browser consent finished | Skip `google-cloud-sdk` processes in your port sweeper, pause it briefly, or use `--no-browser`. |
| Cloud Run returns `404` HTML on `/healthz` | Cloud Run's Google Front End intercepts `/healthz` | Check `GET /health` instead. |
| OAuth login succeeds, `/mcp` returns `403` | Signed in with a different email than `ALLOWED_EMAIL` | Sign in with the exact `ALLOWED_EMAIL` account. |
| `CollisionError` on `ecosystem-init` | Another project in the vault already uses that note name | Pick a unique 2-5 uppercase letter `--tag`. |
