# Specification: Interactive Operator Manual & Use-Case FAQ (`docs/guides/operator-manual.html`)

**Status:** Implemented & Verified  
**Target Artifact:** `docs/guides/operator-manual.html` (plus conversation artifact preview copy)  
**Design Baseline:** Soft Warm Paper (`#FAF9F6`) default Light Mode + Tokyo Obsidian (`#0D0D0F` black + Tokyo Blue `#7AA2F7` & Teal `#2AC3DE`/`#73DACA`) Dark Mode  

---

## 1. Assumptions

- The v2 ecosystem codebase is installed from `main` (commit `eceb117` or later), exposing:
  - Cross-platform installer [`scripts/install.py`](../scripts/install.py)
  - Core CLIs (`ecosystem-init` with `--register-only --alias`, `--from-inbox`, `--scan-repos`; `ecosystem-check`; `ecosystem-hygiene`; `handoff-sync` with `pull --include-inbox`, `push-snapshot`, `log-run`)
  - Cloud Run Unified Hub (`ecosystem-hub-mcp`) exposing 9 scoped tools plus `HUB_INSTRUCTIONS` in MCP `initialize`
  - Antigravity coordinator skill [`skills/ecosystem-loop/SKILL.md`](../skills/ecosystem-loop/SKILL.md) and standalone web skill [`web-skills/ecosystem-planner/SKILL.md`](../web-skills/ecosystem-planner/SKILL.md)
  - Self-contained Colab Run Card logger [`colab-helper/log_run.py`](../colab-helper/log_run.py)
- Target readers open `docs/guides/operator-manual.html` locally via `file://` or on desktop/mobile Chromium, Firefox, or Safari (`viewport >= 360px`).
- **Human vs. LLM Documentation Boundary:** LLMs read concise Markdown specs (`AGENTS.md`, `docs/ARCHITECTURE.md`, `skills/`); human operators open HTML visual guides under `docs/guides/`.
- Open-source hygiene: Zero real user emails, home paths (`/home/<user>/...`), GCP project IDs, billing IDs, or credentials appear anywhere in the HTML or spec.

---

## 2. Context & Scope

- **Problem:** Operators adopting `google-ecosystem` hit two distinct entry paths—starting a **brand-new project** vs. integrating an **existing live, mid-build, or post-build project** without disturbing active code or Obsidian notes—and raw CLI-first guides force users to manually stitch together setup commands, flags (`--register-only --alias`), and live traps (`@Connector` turn binding, revoked v1 OAuth reconnect, Drive fallback).
- **Outcome:** One self-contained `<= 153,600`-byte interactive HTML manual leading with a **1-Paste Antigravity-Guided Setup + Trust Summary UI** (with optional collapsed manual CLI `<details>`), **2** setup tracks, **5** lifecycle use-case playbooks, **1 Enter-Anywhere Progressive Closed-Loop Motion Player** (`4` entry modes modeled on the v2 closed loop with the live walkthrough story & typing card placed above the SVG animation), accessible copy-to-clipboard buttons, and **`>= 10`** searchable FAQs built across **4** verifiable phases (`OM-1` through `OM-4`).

### In-Scope vs. Out-of-Scope

| In-Scope | Out-of-Scope |
| :--- | :--- |
| Interactive 2-track **1-Paste Antigravity-Guided Setup + Trust Summary UI** (Brand-New vs. Existing/Mid-Build/Post-Build), `#bridge-compare` (Google Drive `$0` vs. Self-Hosted Cloud Run Hub comparison + Obsidian-optional note), + collapsed manual CLI `<details>` | Modifying Python runtime packages (`ecosystem-hub-mcp`, `ecosystem-init`, `notebook-mcp-proxy`) |
| 5 lifecycle use-case playbooks leading with copyable prompts + Trust Summaries (with optional CLI tucked in `<details>`) | Binary `.png` / `.mp4` assets or external video hosting dependencies |
| 1 Enter-Anywhere Progressive Closed-Loop Motion Player (`4` entry points: Web App, Antigravity, Colab, Notebook) with walkthrough card above SVG animation | Replacing `AGENTS.md`, `ARCHITECTURE.md`, or `V2_SPEC.md` LLM references |
| Searchable + category-filterable Troubleshooting FAQ accordion (`>= 10` real-world issues) | Live browser OAuth calls or telemetry collection inside the static HTML |

---

## 3. Flows

1. **First Visit & Theme / Track Selection:**
   - Operator opens `docs/guides/operator-manual.html`. Page renders in Soft Warm Paper Light Mode (`data-theme="warm-paper"`) within `< 200 ms`, showing the Setup Track Selector (**Track A: Brand-New Project** vs. **Track B: Integrating Existing / Mid-Build / Post-Build Project**).
   - *Branch — Theme Toggle:* Clicking the Sun/Moon toggle switches `body[data-theme]` between `warm-paper` and `tokyo-obsidian` (`#0D0D0F`) immediately (`< 50 ms`).
   - *Branch — Deep Link / Reduced Motion:* If URL hash targets `#track-existing`, `#uc-detour`, or `#faq-...`, JS activates that tab/FAQ on load; if `prefers-reduced-motion: reduce` is active, motion players start paused on Step 1 instead of auto-advancing.
2. **1-Paste Antigravity-Guided Setup & Trust Summary:**
   - Operator picks Track A or Track B, reads the plain-English **3-part Trust Summary** (*What Antigravity will do*, *What it will ask you first*, *What it will NEVER touch*), optionally expands the full-prompt `<details>` inspector to audit every line, clicks **Copy Setup Prompt for Antigravity**, pastes into Antigravity IDE, and completes the 2 quick browser clicks in Chrome (with manual CLI commands tucked inside a collapsed `<details>` for advanced users).
   - *Branch — Restricted Clipboard (`file://` or headless browser / collapsed `<details>`):* If `navigator.clipboard.writeText` fails (or when the source `<pre>` lives inside a closed `<details>`), JS copies via a temporary off-screen `<textarea>` (`document.execCommand("copy")`) and notifies the operator cleanly without throwing an uncaught error.
3. **Use-Case Playbooks & Enter-Anywhere Closed-Loop Motion Player:**
   - Operator selects one of 5 lifecycle tabs (`UC-1` Feature Planning, `UC-2` Mid-Build Research Detour, `UC-3` Post-Build Snapshot & Hygiene, `UC-4` Colab GPU Run Cards, `UC-5` `$0` Global Drive Bridge), then picks any starting tool tab (`Start in Web App`, `Start in Antigravity`, `Start in Colab`, `Start in Notebook`) in the progressive Closed-Loop walkthrough player (`Play`, `Pause`, `Prev`, `Next`, `Replay`).
   - Above the diagram, a live **Walkthrough Story & Typing Card** narrates what the operator types/clicks next (e.g., *"Step 1 — User types in Gemini Web App"* → *"Step 2 — Message sent to Unified Hub MCP"*); directly beneath it, the Closed-Loop SVG reveals only Step 1 at first and progressively draws each connecting flow, traveling packet, return loop, and **Built-In Safety Checks** strip.
   - *Branch — Fully Offline (`file://`):* Inline base CSS, JS, and SVG run 100% locally with zero external runtime dependencies or network fetches.
4. **Searchable Troubleshooting (FAQ):**
   - Operator types a keyword (e.g., `reconnect`, `@`, `linter`, `port`, `cost`) or selects a category filter pill; matching FAQ cards filter in `< 50 ms` and expand on click.
   - *Branch — Zero Matches:* Renders a clear empty-state message plus a 1-click **Clear Filter** button.

---

## 4. Functional Requirements

| ID | Priority | Requirement (RFC 2119) | Acceptance Criteria |
| :--- | :---: | :--- | :--- |
| `FR-OM-01` | **P0** | The HTML manual MUST reside in `docs/guides/operator-manual.html`, be linked under a Human Guides section in `README.md`, and MUST NOT be added to the LLM onboarding read order in `AGENTS.md`. | File exists at `docs/guides/operator-manual.html`, `README.md` links cleanly, and `AGENTS.md` fast read order stays Markdown-only. |
| `FR-OM-02` | **P0** | The page MUST implement Soft Warm Paper Light Mode (`#FAF9F6` / `#FFFFFF`, Blue `#2563EB`, Teal `#0F766E`) as default and Tokyo Obsidian Dark Mode (`#0D0D0F` black, Tokyo Blue `#7AA2F7`, Teal `#2AC3DE` / `#73DACA`) via `body[data-theme="warm-paper"\|"tokyo-obsidian"]` tokens with Sun/Moon toggle, zero `:root` overrides, and zero hardcoded Tailwind color classes. | Theme toggle switches both palettes; regex scan finds `0` `:root` color overrides and `0` `text-white` / `bg-slate-*` / `bg-zinc-*` utility classes. |
| `FR-OM-03` | **P0** | The Setup section MUST provide a 2-category switcher separating **Track A: Brand-New Project** from **Track B: Existing / Mid-Build / Post-Build Project (Zero-Touch)**, each featuring a concise **Trust Summary** card, a primary **Copy Setup Prompt for Antigravity** CTA backed by an inspectable full-prompt `<details>`, a **"Your 2 quick clicks in Chrome"** box, a collapsed `<details>` containing manual CLI equivalents (`install.py`, `ecosystem-init`, `--register-only --alias`, `push-snapshot`, `handoff-sync pull --include-inbox --doc-check`), and a `#bridge-compare` card comparing **Google Drive (`$0`) vs. Self-Hosted Cloud Run Hub** (differences, benefits, estimated monthly cost, 3-step walkthroughs, plus Obsidian-optional note). | Clicking either track updates active panel state (`aria-selected`) and shows distinct Trust Summaries, inspectable 1-paste prompts, Chrome steps, collapsed manual CLI commands, and `#bridge-compare` walkthrough cards. |
| `FR-OM-04` | **P0** | Every primary `data-copy-target` button and every `.copy-btn` MUST copy exact prompt/command text with accessible `aria-label`, `Copied` visual state (`1500 ms`), and safe off-screen `<textarea>` fallback that works even when the source `<pre>` sits inside a closed `<details>`. | Automated DOM/JS inspection verifies every `data-copy-target` resolves to an existing `<pre>`, every copy button binds cleanly, and off-screen `<textarea>` fallback handles restricted or collapsed elements. |
| `FR-OM-05` | **P0** | The Playbooks section MUST render 5 distinct interactive use-case tabs (`Feature Plan via @Hub`, `Mid-Build Research Detour`, `Post-Build Snapshot & Weekly Hygiene`, `Colab GPU Run Cards`, and `$0 Global Drive Bridge`) following the same human-first pattern (copyable Antigravity/Gemini prompt + concise Trust Summary first, optional CLI tucked in `<details>`). | All 5 tabs switch cleanly (`aria-selected="true"`), cover both `1A` Cloud Run and `1B` Drive modes, lead with copyable prompts + Trust Summaries, and never invent `<TAG>` prefixes remotely. |
| `FR-OM-06` | **P0** | Section 2B MUST render `#player-closed-loop` with **4** enter-anywhere starting tabs (`web`, `antigravity`, `colab`, `notebook`; `>= 5` steps each), the live **Walkthrough Story & Typing Card** positioned **above** the progressive Closed-Loop SVG canvas (`>= 5` nodes, `>= 6` edges), `Play`, `Pause`, `Prev`, `Next`, `Replay` controls, chained reverse-packet return animations, and an active **Built-In Safety Checks** guardrail strip. | Switching any entry tab resets to Step 1 (showing only the starting node); walkthrough card sits above `<svg` in DOM order; typing, wire packets, return flows, and safety checks step deterministically without timer leaks. |
| `FR-OM-07` | **P0** | The FAQ section MUST include `>= 10` searchable, category-filterable Q&A items covering `@Connector` turn binding, deleting/re-adding revoked v1 connectors, non-US `$0` Drive fallback, `--register-only` zero-touch behavior, AI model-word linter rules, `8085-8184` port sweeper fix, GCS Always-Free cost limits, `old/` zero-delete archiving, multi-vault routing, and rollback. | DOM contains `>= 10` FAQ items; typing query strings filters accurately; clicking expands/collapses items cleanly. |
| `FR-OM-08` | **P0** | The manual and spec MUST contain zero PII, zero real user emails, zero `/home/<user>` paths, zero GCP project/account IDs, and zero secret-shaped tokens. | Repo-wide `rg` PII/secret scan returns `0` matches inside `docs/guides/operator-manual.html` and `docs/OPERATOR_MANUAL_SPEC.md`. |
| `FR-OM-09` | **P1** | All SVG/canvas labels MUST use `>= 12px` font size, interactive controls MUST support keyboard activation (`Enter` / `Space` / native `<button>`), and `prefers-reduced-motion: reduce` MUST disable autoplay loops. | Regex check finds `0` `<text>` elements with `font-size < 12`; CSS `@media (prefers-reduced-motion: reduce)` rule exists and JS checks `matchMedia`. |
| `FR-OM-10` | **P1** | Delivery MUST follow 4 incremental phases (`OM-1` Shell + Tracks → `OM-2` Playbooks + Motion Players → `OM-3` Searchable FAQ → `OM-4` Repo Integration & Verification) where each phase passes local checks before advancing. | Phase gates `OM-1..OM-4` defined in Technical Contracts and executed sequentially. |
| `FR-OM-11` | **P1** | All referenced CLI flags (`--register-only`, `--alias`, `--include-inbox`, `--from-inbox`, `--doc-check`, `--dry-run`), 9 MCP tool names, and env vars (`BASE_URL`, `OAUTH_CLIENT_ID`, `NOTEBOOK_MCP_ENDPOINT`) MUST match repository code 1:1. | Cross-check against `cli.py`, `server.py`, `sync.py`, and `proxy.py` shows `0` drifted names. |
| `FR-OM-12` | **P2** | The page MAY support URL fragment deep links (`#track-new`, `#track-existing`, `#uc-*`, `#faq-*`) and `@media print` styling for PDF export. | Navigating with a matching hash activates/scrolls to the target section. |

---

## 5. Technical Contracts

### A. Phased Implementation Plan (`OM-1` → `OM-4`)

| Phase | Scope | Deliverables | Exit Gate |
| :-: | :--- | :--- | :--- |
| **Phase 1 (`OM-1`)** | Document shell, Soft Warm Paper + Tokyo Obsidian CSS variables, de-crowded spacing & inline offline fallback CSS, Header, Persona/Track Switcher (**Track A New** vs. **Track B Existing/Mid/Post-Build**) with **1-Paste Antigravity-Guided Setup Prompts**, **3-part Trust Summaries**, **2 Quick Clicks in Chrome**, collapsed manual CLI `<details>`, and off-screen `<textarea>` Copy engine | [`docs/guides/operator-manual.html`](guides/operator-manual.html) (core skeleton + Section 1) | `node --check` passes (`0` JS errors); theme toggle, both tracks, Trust Summaries, and `data-copy-target` verified; size `< 50 KB` (`< 51,200` B) |
| **Phase 2 (`OM-2`)** | 5 Interactive Use-Case Playbook tabs (`UC-1`..`UC-5`, each leading with copyable Antigravity/Gemini prompt + Trust Summary and optional CLI in `<details>`) + `#player-closed-loop` **Enter-Anywhere Progressive Closed-Loop Player** (`4` entry modes, live walkthrough & typing card above SVG canvas, return flows, Built-In Safety Checks strip) | Updated `docs/guides/operator-manual.html` + synced artifact preview copy | All 5 UC tabs + all 4 Closed-Loop entry modes step cleanly under `node --check`, `.action-strip` renders above `<svg`, `< 125 KB` |
| **Phase 3 (`OM-3`)** | Searchable & category-filterable Troubleshooting FAQ Accordion (`>= 10` real-world issues), deep-link hash router (`P2`), and `prefers-reduced-motion` guard | Feature-complete `docs/guides/operator-manual.html` (`<= 153,600` B) | Search/category filtering, `0` `<text>` `< 12px`, `0` hardcoded Tailwind color classes, `0` `:root` overrides |
| **Phase 4 (`OM-4`)** | Link `docs/guides/operator-manual.html` under Human Guides in `README.md`, update `AGENTS.md` repo map (without adding HTML to LLM read order), update artifact preview copy, run full repo hygiene + pytest suite | Updated `README.md`, `AGENTS.md`, `docs/guides/operator-manual.html`, artifact copy | `106/106` tests unaffected & passing, `0` broken Markdown links, `0` PII/secret hits |

### B. Theme Tokens & JS State Schema

```css
/* Token contract (Soft Warm Paper + Tokyo Obsidian Dark Mode) */
body[data-theme="warm-paper"] {
  --background: #FAF9F6; --card: #FFFFFF; --content: #F3F1EC;
  --border: #E2DED5; --card-border: #EAE6DE; --foreground: #18181B;
  --muted-foreground: #52525B; --code-foreground: #27272A;
  --primary: #2563EB; --primary-foreground: #FFFFFF;
  --success: #0F766E; --warning: #B45309; --chart-2: #0F766E;
}
body[data-theme="tokyo-obsidian"] {
  --background: #0D0D0F; --card: #13151C; --content: #191C26;
  --border: #252A38; --card-border: #1F2430; --foreground: #E6EDF7;
  --muted-foreground: #96A1B8; --code-foreground: #C8D7F5;
  --primary: #7AA2F7; --primary-foreground: #091124;
  --success: #73DACA; --warning: #E0AF68; --chart-2: #2AC3DE;
}
```

```javascript
// Client state contract inside docs/guides/operator-manual.html
const state = {
  theme: "warm-paper",              // "warm-paper" | "tokyo-obsidian"
  activeTrack: "track-new",         // "track-new" | "track-existing"
  activeUseCase: "uc-feature",      // "uc-feature" | "uc-detour" | "uc-post" | "uc-colab" | "uc-drive"
  activeLoopMode: "web",            // "web" | "antigravity" | "colab" | "notebook"
  faqCategory: "all",               // "all" | "web" | "sync" | "security" | "ops"
  faqQuery: "",
  loopPlayer: { step: 0, playing: false, timerId: null },
};
```

---

## 6. Non-Functional Requirements

| Metric | Quantified Target |
| :--- | :--- |
| Total single-file size (`docs/guides/operator-manual.html`) | `<= 153,600` bytes (`150 KiB`) |
| Theme, track, use-case, and FAQ filter response time | `< 200 ms` per interaction (pure client-side DOM state) |
| Minimum legible font size (prose & inline SVG `<text>`) | `>= 12px` (`0` sub-12px text nodes) |
| External runtime dependencies | `0` external JS/CSS/image/video/font fetches (100% self-contained inline CSS, JS, and SVG) |
| JavaScript parse & runtime safety | `0` syntax errors (`node --check`), `0` uncaught errors when clipboard APIs are restricted |
| Repository hygiene & test impact | `0` PII/secret matches; `106/106` unit tests continue passing cleanly |

---

## 7. Failure Modes & Rollback

| Scenario | Handling |
| :--- | :--- |
| **Opened offline via `file://` or air-gapped environment** | Inline base CSS, JS, and SVG render 100% of grid, spacing, card borders, buttons, animations, and theme tokens locally with zero external network requests. |
| **`navigator.clipboard` rejected or `<pre>` inside closed `<details>`** | Temporary off-screen `<textarea>` selection + `document.execCommand('copy')` removes itself in `finally` so collapsed prompts copy cleanly; if still blocked, highlights text / prompts `Ctrl/Cmd+C` without throwing. |
| **`prefers-reduced-motion: reduce` enabled** | Motion players disable timed transitions and automatic stepping; operator steps manually via `Prev` / `Next` buttons. |
| **CLI flag or tool name drift across versions** | Phase `OM-4` checks every documented command and 9 MCP tool names directly against `cli.py`, `sync.py`, and `server.py`. |

- **Abort Criteria:** Stop build immediately if file size exceeds `204,800` bytes, PII/secret scan reports any match, or `node --check` fails twice after targeted fixes.
- **Rollback Plan:** Delete `docs/guides/operator-manual.html` (and artifact copy) and revert the single Human Guides section in `README.md` via `git checkout -- README.md`.

---

## 8. Verification Plan

| Requirement ID | Proof Method | Command / Check Step | Expected Result |
| :--- | :--- | :--- | :--- |
| `FR-OM-01` | Path & doc boundary check | `test -f docs/guides/operator-manual.html` + `rg -n "operator-manual" README.md AGENTS.md` | File exists in `docs/guides/`; linked in `README.md`; not in `AGENTS.md` fast read order |
| `FR-OM-02` | Theme token & color hygiene scan | `rg -n ":root\|text-white\|bg-slate-\|bg-zinc-\|stone-sandstone\|stone-dark" docs/guides/operator-manual.html` | Exit `1` (`0` matches); both `warm-paper` and `tokyo-obsidian` present |
| `FR-OM-03` | Guided setup switcher & Trust Summary check | DOM / JS inspection verifying Track A & Track B tabs, 3-part Trust Summary blocks, inspectable full prompt `<details>`, Chrome 2-click box, and collapsed manual CLI `<details>` (`ecosystem-init` vs `--register-only`) | Active panel toggles cleanly; all required sections present in both tracks with `0` console errors |
| `FR-OM-04` | Copy handler & JS syntax check | Extract `<script>` and run `node --check`; verify every `data-copy-target` matches a real `<pre>` ID and off-screen `<textarea>` fallback copies even inside closed `<details>` | `node --check` exits `0`; every copy button works with fallback |
| `FR-OM-05` | Use-case tab & mode coverage check | Verify `5` playbook IDs + `Path 1A` / `Path 1B` content in `docs/guides/operator-manual.html` | `5` tabs present and switchable without error |
| `FR-OM-06` | Enter-Anywhere Closed-Loop player check | Verify `#player-closed-loop` has all 4 entry modes (`web`, `antigravity`, `colab`, `notebook`; `>= 5` steps), `.action-strip` placed before `<svg` in DOM order, `Play/Pause/Prev/Next/Replay` buttons, reverse return flows, Built-In Safety Checks (`data-brake=`), and `node --check` | All 4 entry modes present, story card sits above animation SVG, zero timer leaks |
| `FR-OM-07` | FAQ count & search/filter check | Count `.faq-item` entries in `docs/guides/operator-manual.html` + test search filter logic in DOM/JS | `>= 10` verified FAQs covering all listed traps; search/category filter works |
| `FR-OM-08` | Full-repo PII & secret scan | Run `AGENTS.md` Section 3 `rg` scan across `docs/guides/` and `docs/OPERATOR_MANUAL_SPEC.md` | `0` PII, email, home-path, GCP ID, or secret hits |
| `FR-OM-09` | SVG typography & reduced-motion check | Python regex check for `<text[^>]*font-size="[0-9]"` `< 12` + `rg -n "prefers-reduced-motion" docs/guides/operator-manual.html` | `0` sub-12px `<text>` nodes; `prefers-reduced-motion` guard present |
| `FR-OM-10` | Phased delivery gate check | Verify `OM-1`..`OM-4` exit gates sequentially before commit | All `4` phase gates recorded passing |
| `FR-OM-11` | Code-to-manual contract check | Verify exact strings `--register-only`, `--alias`, `--include-inbox`, `list_projects`, `read_project_context`, `save_project_plan`, `BASE_URL`, `NOTEBOOK_MCP_ENDPOINT` match live source | `100%` exact spelling parity + `106/106` pytest tests passing |

---

## 9. Bottlenecks & Trade-Offs

1. **Animated UI Mockups vs. Real Redacted PNG Screenshots:** Pure HTML/CSS/JS animated UI mockups eliminate binary Git bloat, never leak personal tabs/emails/project IDs, and adapt seamlessly between Soft Warm Paper Light Mode and Tokyo Obsidian Dark Mode. *Trade-off:* Minor visual styling differences if Google changes minor chrome icons in `gemini.google.com`, easily fixed with a 1-line HTML edit.
2. **Single-File HTML vs. Multi-Page Static Site:** Keeping `docs/guides/operator-manual.html` as one `<= 150 KiB` self-contained file guarantees instant `file://` opening in any browser with zero build tools (`npm`/`node` never required by users). *Trade-off:* Content stays disciplined around concise playbooks and compact motion mockups so file size remains under `150 KiB`.
3. **Inline Command Parity Across Future Releases:** Any future CLI flag rename requires updating both `README.md` / `WALKTHROUGH.md` and `docs/guides/operator-manual.html`. *Mitigation:* Verify against `cli.py` and `AGENTS.md` checks in `OM-4` before every release commit.
4. **Antigravity-Guided 1-Paste Prompts vs. Raw CLI First:** Putting raw bash commands upfront intimidates non-CLI users and causes placeholder typos, while letting an agent orchestrate setup reduces human friction and enforces vault checks automatically. *Trade-off:* Users want visibility and control over what an agent will do. *Mitigation:* Every prompt card pairs with a plain-English 3-part **Trust Summary** (*Will Do / Will Ask / Never Touches*), an expandable full-prompt `<details>` inspector, and a collapsed manual CLI `<details>` for direct terminal operators.
