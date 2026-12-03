# Unified Hub MCP — v2 Blueprint

A concise plan for evolving the v1 setup into a single closed-loop system where **Gemini Web App**, **Gemini Notebook**, **Google Colab**, **Google Drive**, **Obsidian** (or any Markdown folder), **GitHub**, and **Antigravity** share live context without forcing you to memorize tags or deal with amnesia between web and local sessions.

---

## Why v2

Version 1 moved plans cleanly into local Obsidian, connected Gemini Notebook via local proxy, and logged Colab metrics into Drive. Three everyday rough edges remained:

1. **Tag guessing in web chat:** Starting a plan from Gemini Web App required remembering a project's 2–5 letter tag (or handling brand-new projects that had no local folder yet).
2. **Web app amnesia:** When opening Gemini Web App on a phone or browser, it couldn't see what Antigravity shipped yesterday or how today's Colab run scored.
3. **Disconnected study loop:** Docs written after a build didn't automatically circle back into Gemini Notebook and onward into the next web planning session.

v2 fixes all three using the **same Cloud Run MCP server** (and keeping the **`$0` Google Drive starter path** intact).

---

## The Complete Closed Loop

```text
  ┌─────────────────── Push finished docs, specs & run summaries (for study) ───────────────────┐
  │                                                                                             │
  ▼                                                                                             │
┌─────────────────────┐                                         ┌───────────────────────────┐   │
│   Gemini Notebook   │                                         │       Google Colab        │   │
│  (Research & Study  │                                         │  (Cloud GPUs + Drive Hub) │   │
│   Q&A · Audio)      │                                         └──────┬─────────────▲──────┘   │
└──────────┬──────────┘                                                │             │          │
           │ Attach fresh                                   Posts tiny │             │ Updates  │
           │ notebook in chat                               score card │             │ training │
           ▼                                                           ▼             │ scripts  │
┌─────────────────────┐         Reads live snapshots        ┌──────────────────────┐ │          │
│   Gemini Web App    │◄───────────────────────────────────►│   Unified Hub MCP    │ │          │
│  (Plan & Decide)    │         & saves plans by name       │ • Plans (by project) │ │          │
└─────────────────────┘                                     │ • 1-page Snapshots   │ │          │
                                                            │ • Colab Run Cards    │ │          │
                                                            └──────────┬───────────┘ │          │
                                                                       │ Syncs       │          │
                                                                       │ both ways   │          │
                                                                       ▼             │          │
                                                            ┌────────────────────────┴──────┐   │
                                                            │          Antigravity          │───┘
                                                            │ • Obsidian / Markdown memory  │
                                                            │ • GitHub (Code & PRs)         │
                                                            │ • Sheets / Docs / Slides      │
                                                            └───────────────────────────────┘
```

---

## Mid-Build Research Detour (Separate Quota)

When you hit a hard design question mid-build in Antigravity, you can pause coding, research in **Gemini Notebook** or **Gemini Web App** (on their own separate quota pools), and return cleanly:

```text
1. Stuck mid-build in Antigravity
   YOU TYPE in Antigravity: "Send this problem to Gemini Notebook"
        │
        ▼ (Antigravity does this in ~5s, then waits at 0 quota)
2. Antigravity uploads your problem/error/docs to Gemini Notebook
   + updates your 1-page Snapshot in the Hub
        │
        ▼ (You switch to your browser — separate quota)
3. Research in notebook.google.com (click your Notebook → ask Q&A / play Audio)
   (or open gemini.google.com → attach that Notebook → draft a new plan)
        │
        ▼ (Now choose HOW you bring the answer back to Antigravity)
4. THREE LITERAL WAYS TO RETURN:

   [A] Short fix (2–5 lines)
       1. Highlight & Ctrl+C the answer in notebook.google.com
       2. Click back to your open Antigravity chat
       3. Ctrl+V + type "Use this fix and continue" → Enter

   [B] Big redesign (using Unified Hub MCP / Cloud Run)
       1. In gemini.google.com (with that Notebook attached), type:
          "Save this updated plan for <Project Name>"
       2. Click back to Antigravity and type:
          "Pull the latest plan and continue"  (runs handoff-sync pull)

   [C] Big redesign (using $0 Google Drive)
       1. In gemini.google.com, click "Export to Docs" → move Doc into AGY-Handoff
       2. Click back to Antigravity and type:
          "Sync AGY-Handoff and continue"
```

*(Note: Gemini Notebook cannot push answers back to Antigravity automatically, so you always trigger Step 4 by pasting a short answer or saving a plan via Gemini Web App.)*

---

## Three Core Upgrades

### 1. Plain Project Name In → Auto-Tag on Landing
- **In Gemini Web App:** Say *"Save a plan for Recipe App: Grocery list."* Pass `project` + `title` instead of memorizing short codes or maintaining a separate directory file.
- **On landing (`handoff-sync`):** Antigravity scans your real `.ecosystem.json` projects on disk:
  - **Existing project:** Automatically stamps the repo's real tag (`RA plan - Grocery list.md`) and lands it safely in `_Handoff/`.
  - **Brand-new idea:** Offers a 1-click setup for the new folder + unique tag, then files the plan cleanly.

### 2. Live 1-Page Project Snapshots
- At the end of a work session, Antigravity publishes a concise 1-page **Project Snapshot** (current status, key decisions, latest verified metrics — no raw code dumps) to the Hub.
- Next time you open Gemini Web App anywhere, it reads that live snapshot before drafting phase 2.

### 3. Colab Run Cards & Continuous Notebook Refresh
- **Colab Run Cards:** At the end of a GPU run, Colab keeps datasets and weights in Google Drive (`ML-Hub/`) and posts only a lightweight JSON scorecard (`eval_loss`, `accuracy`, throughput, Drive link) to the Hub. Both Gemini Web App and Antigravity can read it immediately.
- **Notebook Refresh:** Antigravity pushes finished guides, architecture notes, and run summaries back into Gemini Notebook so your browser research and Audio Overviews always reflect what is actually built.

---

## Where Google Drive Fits in v2

Google Drive stays essential in three distinct roles:

| Role | What lives there | When it runs |
| :--- | :--- | :--- |
| **1. Colab Heavy-Asset Warehouse** | Large datasets, model checkpoints, and run artifacts (`ML-Hub/`) | Always on when using Colab (so big binaries never bloat Git or Obsidian) |
| **2. `$0` Zero-Server Starter Bridge** | Exported Google Docs inside `AGY-Handoff` | Drop-in swap whenever you skip Cloud Run or don't have Developer Mode connectors yet |
| **3. Human-Sharing Shelf** | Exported Google Sheets (benchmark tables), Docs, and Slides | On demand when sharing results or decks with collaborators |

---

## Cost, Requirements & User Friendliness

| Dimension | `$0` Drive Starter | Full Unified Hub MCP | Notes |
| :--- | :--- | :--- | :--- |
| **Infrastructure cost** | **`$0/mo`** | **`$0` to `~$0.12/mo`** | Cloud Run (`min-instances=0`) and GCS sit in Always-Free tiers; 2 secrets in Secret Manager cost `~$0.12/mo` only if free secret versions are full. |
| **External subscriptions** | Google account + local IDE | Developer Mode connectors + optional Colab Pro (`~$10/mo`) | Custom remote MCP connectors in Gemini Web App are rolling out US-first. |
| **Requirements** | Python `3.12+` (`uv`), Git, Antigravity | + GCP project with billing, 1 Web OAuth Client, 1 Desktop OAuth Client (for Notebook), ~10-line Colab helper | Keeping the `$0` Drive path preserves a 2-minute zero-cloud entry point. |
| **Day-1 friendliness** | **8.5 / 10** (~2 min) | **5 / 10** (~15 min) | Creating two Cloud Console OAuth clients is the main friction point; Milestone 3 wraps deploy in one guided script. |
| **Daily friendliness** | **7.5 / 10** | **9.5 / 10** | Zero codes to remember, zero manual Doc dragging, live project snapshots, and fresh study/lab context everywhere. |

---

## Planned Build Milestones

1. **M1 — Hub MCP Upgrade (`ecosystem-hub-mcp`):**
   - Expose the strict 9-tool surface (`4` v1 tools: `list_handoff_notes`, `read_handoff_note`, `save_handoff_note`, `archive_handoff_note`; `5` v2 Hub tools: `list_projects`, `read_project_context`, `save_project_plan`, `read_project_plan`, `archive_project_plan`) within the same OAuth + `ALLOWED_EMAIL` + write-time linter boundaries (`_Snapshots/` and `_Runs/` stay read-only on MCP and are populated via `handoff-sync push-snapshot` and `colab-helper/log_run.py`).
2. **M2 — Auto-Tagger & Snapshot Publisher (`ecosystem-init` + skills):**
   - Upgrade `handoff-sync` to match local `.ecosystem.json` manifests by project name and scaffold brand-new projects in one step.
   - Publish 1-page snapshots from Antigravity back to the Hub after verified builds.
3. **M3 — Colab Run Card Helper & Guided Setup:**
   - Add a ~10-line Python snippet for Colab notebooks to post Run Cards cleanly.
   - Add a single guided Cloud Run deploy script to raise Day-1 setup friendliness, plus optional Sheets/Docs export helpers.
