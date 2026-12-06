import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import type { McpUiHostContext } from "@modelcontextprotocol/ext-apps";
import { badge, clearEl, el, emptyState, segmentedControl, svgIcon } from "./dom";
import { PluginRpc } from "./rpc";
import type {
  BadgeTone,
  DashboardState,
  DetourPromptResult,
  EmbeddingProvider,
  ExecutionMode,
  HelperDraftState,
  IconName,
  InboxNote,
  MemoryRouterDraftState,
  MemoryRouterMode,
  MutationPreview,
  PollInterval,
  ProjectInfo,
  TabId,
  ToastItem,
  ToastTone,
} from "./types";

const rootEl = document.getElementById("app-root")!;
const app = new App({ name: "Google Ecosystem", version: "2.1.0" });
const rpc = new PluginRpc(app);

// Three isolated mount layers keep toasts & modals from wiping form inputs or scroll position.
const mainMount = el("div", { className: "shell" });
const modalMount = el("div");
const toastMount = el("div", { className: "toast-stack" });
rootEl.appendChild(mainMount);
rootEl.appendChild(modalMount);
rootEl.appendChild(toastMount);

interface AppViewState {
  data: DashboardState | null;
  activeTab: TabId;
  selectedProject: string;
  busy: boolean;
  syncing: boolean;
  pendingApproval: MutationPreview | null;
  toasts: ToastItem[];
  detourGoal: string;
  detourOutput: string;
  notebookPromptOutput: string;
  lastDetourResult: DetourPromptResult | null;
  roughNoteInput: string;
  triageOutput: string;
  triageOpen: boolean;
  diagOpen: boolean;
  helperDraft: HelperDraftState | null;
  memoryDraft: MemoryRouterDraftState | null;
  jobLogId: string;
  jobLogOffset: number;
  jobLogText: string;
}

const view: AppViewState = {
  data: null,
  activeTab: "projects",
  selectedProject: "",
  busy: false,
  syncing: false,
  pendingApproval: null,
  toasts: [],
  detourGoal: "",
  detourOutput: "",
  notebookPromptOutput: "",
  lastDetourResult: null,
  roughNoteInput: "",
  triageOutput: "",
  triageOpen: false,
  diagOpen: false,
  helperDraft: null,
  memoryDraft: null,
  jobLogId: "",
  jobLogOffset: 0,
  jobLogText: "",
};

const DANGER_ACTIONS = new Set(["cancel_deep_research", "reset_quarantine"]);

let logTimer: number | null = null;
let initializedFromResult = false;
let hostExplicitTheme = false;
let toastSeq = 0;
let lastModalTrigger: HTMLElement | null = null;
let activeModalApprovalId: string | null = null;
let initialResultWasFiltered = false;

window.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && view.pendingApproval && !view.busy) {
    ev.preventDefault();
    closeModal(true);
  }
});

function setThemeAttribute(theme: "dark" | "light"): void {
  document.documentElement.dataset.theme = theme;
  document.body.dataset.theme = theme;
}

function applyThemeContext(ctx: McpUiHostContext | null | undefined): void {
  if (!ctx) return;
  if (ctx.theme === "dark" || ctx.theme === "light") {
    hostExplicitTheme = true;
    applyDocumentTheme(ctx.theme);
    setThemeAttribute(ctx.theme);
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
}

const darkMedia =
  typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : null;
if (darkMedia) {
  setThemeAttribute(darkMedia.matches ? "dark" : "light");
  darkMedia.addEventListener("change", (ev) => {
    if (!hostExplicitTheme) {
      setThemeAttribute(ev.matches ? "dark" : "light");
    }
  });
}

function pushToast(text: string, tone: ToastTone = "info"): void {
  const clean = text.trim();
  if (!clean) return;
  const id = ++toastSeq;
  // Keep stack concise (max 3 visible)
  view.toasts = [...view.toasts.slice(-2), { id, tone, text: clean }];
  renderToasts();
  if (tone !== "error") {
    window.setTimeout(() => dismissToast(id), 4500);
  }
}

function dismissToast(id: number): void {
  const next = view.toasts.filter((t) => t.id !== id);
  if (next.length !== view.toasts.length) {
    view.toasts = next;
    renderToasts();
  }
}

function renderToasts(): void {
  clearEl(toastMount);
  for (const t of view.toasts) {
    const iconName: IconName =
      t.tone === "error" ? "alert" : t.tone === "success" ? "check" : "spark";
    toastMount.appendChild(
      el("div", {
        className: `toast toast-${t.tone}`,
        attrs: {
          role: t.tone === "error" ? "alert" : "status",
          "aria-live": t.tone === "error" ? "assertive" : "polite",
        },
        children: [
          svgIcon(iconName, 14),
          el("span", { className: "toast-text", text: t.text }),
          el("button", {
            className: "btn btn-ghost btn-icon",
            attrs: { type: "button", "aria-label": "Dismiss notification" },
            children: [svgIcon("close", 13)],
            onClick: () => dismissToast(t.id),
          }),
        ],
      }),
    );
  }
}

function syncHelperDraftFromData(data: DashboardState, force = false): void {
  if (!force && view.helperDraft?.dirty) return;
  const h = data.small_helper;
  view.helperDraft = {
    mode: h.mode,
    provider: h.provider,
    endpoint: h.endpoint,
    model_id: h.model_id,
    credential_env: h.credential_env,
    dirty: false,
  };
}

function syncMemoryDraftFromData(data: DashboardState, force = false): void {
  if (!force && view.memoryDraft?.dirty) return;
  const m = data.memory_router;
  view.memoryDraft = {
    mode: m?.mode ?? "off",
    embedding_provider: m?.embedding_provider ?? "gemini",
    embedding_model: m?.embedding_model ?? "gemini-embedding-2",
    embedding_dim: m?.embedding_dim ?? 768,
    embedding_endpoint: m?.embedding_endpoint ?? "",
    decision_model: m?.decision_model ?? "gemini-decision-1",
    credential_env: m?.credential_env ?? "GEMINI_API_KEY",
    dirty: false,
  };
}

function formatShortTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso.slice(0, 16);
  const diffSec = Math.floor((Date.now() - dt.getTime()) / 1000);
  if (diffSec >= 0 && diffSec < 60) return "just now";
  if (diffSec >= 60 && diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec >= 3600 && diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return dt.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function formatExpiryClock(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function formatCadenceLabel(interval: PollInterval): string {
  return interval === "manual" ? "Manual" : `Auto · ${interval}`;
}

async function copyText(value: string, label: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value);
    pushToast(`Copied ${label} to clipboard.`, "success");
  } catch {
    pushToast(`Clipboard blocked; select text manually to copy ${label}.`, "info");
  }
}

async function refreshState(silent = false): Promise<void> {
  if (view.busy) return;
  view.busy = true;
  renderMain();
  try {
    // Always fetch the full global snapshot so KPI strip & Project Filter stay accurate.
    const fresh = await rpc.getState("");
    if (!fresh || !Array.isArray(fresh.projects)) {
      throw new Error("Received incomplete dashboard state from plugin server.");
    }
    view.data = fresh;
    syncHelperDraftFromData(fresh);
    syncMemoryDraftFromData(fresh);
    if (view.selectedProject && !fresh.projects.some((p) => p.slug === view.selectedProject)) {
      view.selectedProject = "";
    } else if (!view.selectedProject && fresh.selected_project && fresh.projects.some((p) => p.slug === fresh.selected_project)) {
      view.selectedProject = fresh.selected_project;
    }
    updateLogPolling();
    if (!silent) {
      pushToast("Dashboard refreshed.", "info");
    }
  } catch (err) {
    pushToast(err instanceof Error ? err.message : String(err), "error");
  } finally {
    view.busy = false;
    renderMain();
  }
}

async function requestPreview(action: string, payload: Record<string, unknown>): Promise<void> {
  if (view.busy) return;
  lastModalTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  view.busy = true;
  renderMain();
  try {
    view.pendingApproval = await rpc.previewMutation(action, payload);
  } catch (err) {
    pushToast(err instanceof Error ? err.message : String(err), "error");
  } finally {
    view.busy = false;
    renderMain();
    renderModal();
  }
}

function closeModal(restoreFocus = true): void {
  view.pendingApproval = null;
  activeModalApprovalId = null;
  renderModal();
  if (restoreFocus && lastModalTrigger && lastModalTrigger.isConnected) {
    lastModalTrigger.focus();
  }
  lastModalTrigger = null;
}

async function confirmPending(): Promise<void> {
  const pending = view.pendingApproval;
  if (!pending || view.busy) return;
  view.busy = true;
  renderModal();
  try {
    const res = await rpc.confirmMutation(
      pending.approval_id,
      pending.state_revision,
      pending.projects_json_sha256,
    );
    closeModal(false);
    if (pending.action === "triage_rough_note" && res.triage && typeof res.triage === "object") {
      const t = res.triage as Record<string, unknown>;
      view.triageOpen = true;
      view.triageOutput =
        `Project: ${String(t.suggested_slug || "(unmatched)")} · ` +
        `Model used: ${String(Boolean(t.used_model))}\n${String(t.summary || "")}`;
    }
    if (pending.action === "configure_helper" && view.helperDraft) {
      view.helperDraft.dirty = false;
    }
    if (pending.action === "configure_memory_router" && view.memoryDraft) {
      view.memoryDraft.dirty = false;
    }
    let toastMsg = pending.summary;
    if (pending.action === "reindex_memory" && res.reindex && typeof res.reindex === "object") {
      const rx = res.reindex as Record<string, unknown>;
      toastMsg = `Indexed ${String(rx.indexed_docs ?? 0)} docs (${String(rx.embedded_new ?? 0)} new, ${String(rx.reused_vectors ?? 0)} cached).`;
    }
    pushToast(toastMsg, "success");
    view.busy = false;
    await refreshState(true);
    return;
  } catch (err) {
    closeModal(true);
    pushToast(err instanceof Error ? err.message : String(err), "error");
  } finally {
    view.busy = false;
    renderMain();
    renderModal();
  }
}

function stopLogPolling(): void {
  if (logTimer !== null) {
    window.clearInterval(logTimer);
    logTimer = null;
  }
}

function updateLogPolling(): void {
  stopLogPolling();
  const hasRunningJob = Boolean(
    view.data?.jobs?.some((j) => j.status === "running" || j.status === "queued" || j.status === "in_progress"),
  );
  if (!hasRunningJob || view.activeTab !== "builds" || document.hidden || !view.jobLogId) {
    return;
  }
  logTimer = window.setInterval(async () => {
    if (document.hidden || !view.jobLogId) return;
    try {
      const chunk = await rpc.tailJobLog(view.jobLogId, view.jobLogOffset);
      if (chunk.chunk) {
        view.jobLogText = (view.jobLogText + chunk.chunk).slice(-32768);
        view.jobLogOffset = chunk.next_offset;
        const pre = document.getElementById("ge-log-viewer");
        if (pre) {
          pre.textContent = view.jobLogText;
          pre.scrollTop = pre.scrollHeight;
        } else {
          renderMain();
        }
      }
    } catch {
      // Ignore transient poll glitches while active job runs
    }
  }, 3000);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopLogPolling();
  } else {
    updateLogPolling();
  }
});

async function switchTab(tab: TabId): Promise<void> {
  if (view.activeTab === tab) return;
  view.activeTab = tab;
  updateLogPolling();
  renderMain();
  try {
    await rpc.saveUiPrefs(tab, view.selectedProject);
  } catch {
    // Best-effort preference persistence
  }
}

async function setSelectedProject(slug: string, jumpTab?: TabId): Promise<void> {
  view.selectedProject = slug;
  if (jumpTab) {
    view.activeTab = jumpTab;
  }
  updateLogPolling();
  renderMain();
  if (slug === "" && initialResultWasFiltered) {
    initialResultWasFiltered = false;
    void refreshState(true);
  }
  try {
    await rpc.saveUiPrefs(view.activeTab, view.selectedProject);
  } catch {
    // Best-effort preference persistence
  }
}

async function runSyncNow(): Promise<void> {
  if (view.busy) return;
  view.busy = true;
  view.syncing = true;
  renderMain();
  try {
    const res = await rpc.syncNow(view.selectedProject);
    const landed = Number(res.landed ?? 0);
    const idle304 = Number(res.not_modified_304 ?? 0);
    const delegated = Number(res.skipped_delegated ?? 0);
    const msg =
      res.status === "locked"
        ? String(res.message ?? "Sync already in progress.")
        : landed > 0
          ? `Synced ${landed} new plan${landed === 1 ? "" : "s"} (${idle304} idle, ${delegated} delegated).`
          : `Up to date (${idle304} idle 304 · 0 tokens).`;
    pushToast(msg, landed > 0 ? "success" : "info");
    view.busy = false;
    view.syncing = false;
    await refreshState(true);
    return;
  } catch (err) {
    pushToast(err instanceof Error ? err.message : String(err), "error");
  } finally {
    view.busy = false;
    view.syncing = false;
    renderMain();
  }
}

async function openJobLog(jobId: string): Promise<void> {
  const cleanId = jobId.trim();
  if (!cleanId) return;
  view.jobLogId = cleanId;
  view.jobLogOffset = 0;
  try {
    const res = await rpc.tailJobLog(cleanId, 0);
    view.jobLogOffset = res.next_offset;
    view.jobLogText = res.exists ? res.chunk || "(empty log)" : `No log found for '${cleanId}'.`;
    view.activeTab = "builds";
    updateLogPolling();
    renderMain();
    void rpc.saveUiPrefs("builds", view.selectedProject).catch(() => {});
  } catch (err) {
    pushToast(err instanceof Error ? err.message : String(err), "error");
  }
}

function projectTagLookup(data: DashboardState, slug: string): string {
  const match = data.projects.find((p) => p.slug === slug);
  return match?.tag || slug.toUpperCase().slice(0, 4);
}

/* ==================== TAB 1: PROJECTS ==================== */

function renderProjectsTab(data: DashboardState): HTMLElement {
  const visible = view.selectedProject
    ? data.projects.filter((p) => p.slug === view.selectedProject)
    : data.projects;

  if (!visible.length) {
    return emptyState({
      icon: "projects",
      title: view.selectedProject ? "No matching project" : "No registered projects yet",
      description: view.selectedProject
        ? "Clear the active project filter to view all registered repositories."
        : "Run ecosystem-init (or ecosystem-init --register-only) in a workspace, then refresh.",
      actionLabel: view.selectedProject ? "Show All Projects" : "Refresh",
      onAction: () => {
        if (view.selectedProject) {
          void setSelectedProject("");
        } else {
          void refreshState(false);
        }
      },
    });
  }

  const grid = el("div", { className: "grid-projects" });
  for (const p of visible) {
    grid.appendChild(renderProjectCard(p));
  }
  return grid;
}

function renderProjectCard(p: ProjectInfo): HTMLElement {
  const statusText =
    p.quarantined_count > 0
      ? `${p.quarantined_count} Quarantined`
      : p.pending_notes_count > 0
        ? `${p.pending_notes_count} Ready`
        : "Synced";
  const statusTone: BadgeTone =
    p.quarantined_count > 0 ? "danger" : p.pending_notes_count > 0 ? "warn" : "success";

  const modeToggle = segmentedControl<ExecutionMode>({
    ariaLabel: `Execution mode for ${p.slug}`,
    value: p.execution_mode,
    compact: true,
    disabled: view.busy,
    options: [
      { value: "review", label: "Review first" },
      { value: "auto_branch", label: "Auto-branch" },
    ],
    onChange: (nextMode) => {
      void requestPreview("set_project_mode", {
        project_slug: p.slug,
        execution_mode: nextMode,
      });
    },
  });

  const hubSummary = p.hub_repo || (p.handoff_mode === "1B" ? "Google Drive" : p.handoff_mode);
  const storageLabel = p.obsidian_enabled ? "Obsidian" : "Plain .handoff";

  return el("div", {
    className: p.quarantined_count > 0 ? "card card-danger" : p.pending_notes_count > 0 ? "card card-accent" : "card",
    children: [
      el("div", {
        className: "card-head",
        children: [
          el("div", {
            className: "card-title-group",
            children: [
              el("span", { className: "card-title", text: p.project }),
              badge(p.tag || "PR", "neutral", { mono: true }),
            ],
          }),
          badge(statusText, statusTone, { pulse: p.pending_notes_count > 0 }),
        ],
      }),
      el("div", {
        className: "muted",
        text: `Hub: ${hubSummary} · ${storageLabel}`,
        attrs: p.repo ? { title: p.repo } : {},
      }),
      el("div", {
        className: "row-between",
        children: [
          modeToggle,
          el("div", {
            className: "row",
            children: [
              el("button", {
                className: "btn btn-ghost",
                attrs: { type: "button" },
                children: [svgIcon("inbox", 13), "Inbox"],
                onClick: () => void setSelectedProject(p.slug, "inbox"),
              }),
              el("button", {
                className: "btn btn-ghost",
                attrs: { type: "button" },
                children: [svgIcon("research", 13), "Research"],
                onClick: () => void setSelectedProject(p.slug, "research"),
              }),
              p.quarantined_count > 0
                ? el("button", {
                    className: "btn btn-danger",
                    attrs: { type: "button" },
                    text: "Reset & Retry",
                    onClick: () => void requestPreview("reset_quarantine", { project_slug: p.slug }),
                  })
                : null,
            ],
          }),
        ],
      }),
    ],
  });
}

/* ==================== TAB 2: INBOX (DECISION-FIRST) ==================== */

function renderInboxNoteCard(
  data: DashboardState,
  n: InboxNote,
  canSendMessage: boolean,
  isReady: boolean,
): HTMLElement {
  const tone: BadgeTone =
    n.status === "approved" ? "warn" : n.status === "implemented" ? "success" : "neutral";
  const statusLabel =
    n.status === "approved"
      ? "Approved"
      : n.status === "implemented"
        ? "Implemented"
        : n.status || "Draft";
  const tagLabel = projectTagLookup(data, n.project_slug);
  const datePart = n.updated ? formatShortTime(n.updated) : "";

  const actions = el("div", {
    className: "row",
    children: [
      isReady
        ? el("button", {
            className: "btn btn-primary",
            attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
            children: [svgIcon("builds", 13), "Approve & Build"],
            onClick: () => {
              void requestPreview("approve_and_build", {
                project_slug: n.project_slug,
                plan_path: n.path,
                push_and_pr: true,
              });
            },
          })
        : null,
      canSendMessage
        ? el("button", {
            className: "btn btn-secondary",
            attrs: { type: "button" },
            children: [svgIcon("chat", 13), "Review in Chat"],
            onClick: async () => {
              const ok = await rpc.openPlanInNewChat(n.project_slug, n.filename, n.path);
              pushToast(
                ok
                  ? `Opened read-only review chat for ${n.filename}.`
                  : "Host declined new chat request.",
                ok ? "success" : "info",
              );
            },
          })
        : null,
      el("button", {
        className: "btn btn-ghost",
        attrs: { type: "button" },
        children: [svgIcon("file", 13), "Open File"],
        onClick: async () => {
          const ok = await rpc.openFileInAuxPane(n.file_uri);
          if (!ok) {
            pushToast(`Plan file: ${n.path}`, "info");
          }
        },
      }),
    ],
  });

  return el("div", {
    className: isReady ? "card card-accent" : "card card-subtle",
    children: [
      el("div", {
        className: "card-head",
        children: [
          el("div", {
            className: "card-title-group",
            children: [
              badge(tagLabel, "neutral", { mono: true }),
              el("span", { className: "card-title", text: n.title || n.filename }),
            ],
          }),
          badge(statusLabel, tone, { pulse: isReady }),
        ],
      }),
      el("div", {
        className: "subtle-meta mono",
        text: datePart ? `${datePart} · ${n.filename}` : n.filename,
      }),
      actions,
    ],
  });
}

function renderInboxTab(data: DashboardState): HTMLElement {
  const wrap = el("div", { className: "stack" });
  const caps = app.getHostCapabilities();
  const canSendMessage = Boolean(caps?.message);

  const quarantined = view.selectedProject
    ? data.quarantined.filter((q) => q.project_slug === view.selectedProject)
    : data.quarantined;

  for (const q of quarantined) {
    wrap.appendChild(
      el("div", {
        className: "card card-danger",
        children: [
          el("div", {
            className: "card-head",
            children: [
              el("div", {
                className: "card-title-group",
                children: [
                  svgIcon("warn", 15),
                  el("span", {
                    className: "card-title",
                    text: `Quarantined · ${q.project_slug} (${q.strikes} strikes)`,
                  }),
                ],
              }),
              badge("Blocked", "danger"),
            ],
          }),
          q.last_error ? el("div", { className: "error-inline", text: q.last_error }) : null,
          el("div", {
            className: "row",
            children: [
              el("button", {
                className: "btn btn-danger",
                attrs: { type: "button" },
                text: "Reset & Retry",
                onClick: () =>
                  void requestPreview("reset_quarantine", {
                    project_slug: q.project_slug,
                    plan_sha256: q.plan_sha256,
                  }),
              }),
            ],
          }),
        ],
      }),
    );
  }

  const filteredNotes = view.selectedProject
    ? data.inbox_notes.filter((n) => n.project_slug === view.selectedProject)
    : data.inbox_notes;

  const readyNotes = filteredNotes
    .filter((n) => n.status === "approved")
    .sort((a, b) => b.mtime - a.mtime);
  const otherNotes = filteredNotes
    .filter((n) => n.status !== "approved")
    .sort((a, b) => b.mtime - a.mtime);

  if (readyNotes.length > 0) {
    wrap.appendChild(el("div", { className: "section-label", text: `Ready to Act (${readyNotes.length})` }));
    for (const n of readyNotes) {
      wrap.appendChild(renderInboxNoteCard(data, n, canSendMessage, true));
    }
  } else if (otherNotes.length === 0 && quarantined.length === 0) {
    wrap.appendChild(
      emptyState({
        icon: "inbox",
        title: "Inbox is clear",
        description: view.selectedProject
          ? "No local handoff plans found for this project yet."
          : "No approved plans waiting. Click Sync Now to pull freshly approved plans from your private Hub.",
        actionLabel: "Sync Now",
        onAction: () => void runSyncNow(),
      }),
    );
  }

  if (otherNotes.length > 0) {
    wrap.appendChild(el("div", { className: "section-label", text: `Other Plans (${otherNotes.length})` }));
    for (const n of otherNotes) {
      wrap.appendChild(renderInboxNoteCard(data, n, canSendMessage, false));
    }
  }

  // Collapsed Rough Note Triage drawer sits cleanly BELOW actionable plans
  const roughInput = el("textarea", {
    className: "input",
    attrs: { placeholder: "Paste an unstructured note or idea to classify its target project..." },
  }) as HTMLTextAreaElement;
  roughInput.value = view.roughNoteInput;
  roughInput.addEventListener("input", () => {
    view.roughNoteInput = roughInput.value;
  });

  const triageDetails = el("details", {
    className: "collapsible-panel",
    attrs: view.triageOpen ? { open: "true" } : {},
    children: [
      el("summary", {
        children: [
          el("span", {
            className: "row",
            children: [
              svgIcon("chevron", 14, "collapsible-chevron"),
              "Rough Note Triage",
            ],
          }),
          badge(
            data.small_helper.mode === "off" ? "0-token local" : "Helper active",
            data.small_helper.mode === "off" ? "neutral" : "accent",
          ),
        ],
      }),
      el("div", {
        className: "collapsible-body",
        children: [
          roughInput,
          el("div", {
            className: "row",
            children: [
              el("button", {
                className: "btn btn-secondary",
                attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
                children: [svgIcon("spark", 13), "Triage Note"],
                onClick: () => {
                  const text = roughInput.value.trim();
                  if (!text) {
                    pushToast("Enter a rough note first.", "info");
                    return;
                  }
                  void requestPreview("triage_rough_note", { text });
                },
              }),
            ],
          }),
          view.triageOutput ? el("pre", { className: "pre-box", text: view.triageOutput }) : null,
        ],
      }),
    ],
  }) as HTMLDetailsElement;
  triageDetails.addEventListener("toggle", () => {
    view.triageOpen = triageDetails.open;
  });
  wrap.appendChild(triageDetails);

  return wrap;
}

/* ==================== TAB 3: RESEARCH (TRACK A & B) ==================== */

function renderResearchTab(data: DashboardState): HTMLElement {
  const split = el("div", { className: "grid-split" });
  const leftCol = el("div", { className: "stack" });
  const rightCol = el("div", { className: "stack" });

  const slugOptions = [
    el("option", {
      text:
        data.memory_router?.mode === "decision_and_embedding"
          ? "Auto-detect project (gemini-decision-1)"
          : "Auto-detect project (local match)",
      attrs: { value: "" },
    }),
    ...data.projects.map((p) =>
      el("option", { text: `${p.tag} · ${p.project}`, attrs: { value: p.slug } }),
    ),
  ];
  const projSelect = el("select", {
    className: "input",
    attrs: { "aria-label": "Target project for research" },
    children: data.projects.length
      ? slugOptions
      : [el("option", { text: "No registered project", attrs: { value: "" } })],
  }) as HTMLSelectElement;

  const targetDefault =
    view.selectedProject && data.projects.some((p) => p.slug === view.selectedProject)
      ? view.selectedProject
      : "";
  projSelect.value = targetDefault;
  projSelect.addEventListener("change", () => {
    void setSelectedProject(projSelect.value);
  });

  const goalInput = el("textarea", {
    className: "input",
    attrs: { placeholder: "Describe the feature, architecture change, or problem to research..." },
  }) as HTMLTextAreaElement;
  goalInput.value = view.detourGoal;
  goalInput.addEventListener("input", () => {
    view.detourGoal = goalInput.value;
  });

  const mrSummary = data.memory_router;
  const routerBadgeText =
    mrSummary?.mode === "decision_and_embedding"
      ? `${mrSummary.decision_model} + ${mrSummary.embedding_model}`
      : mrSummary?.mode === "embedding_only"
        ? mrSummary.embedding_model
        : "0 tokens";

  const trackBCard = el("div", {
    className: "subcard",
    children: [
      el("div", {
        className: "row-between",
        children: [
          el("span", { className: "card-title", text: "Track B · Notebook + Web App" }),
          badge(routerBadgeText, mrSummary?.mode === "off" || !mrSummary ? "success" : "accent"),
        ],
      }),
      el("div", {
        className: "subtle-meta",
        text: "Generates BOTH 1-click prompts (Notebook search <= 900 chars + Web App plan) enriched with cross-project memory.",
      }),
      el("div", {
        className: "row",
        children: [
          el("button", {
            className: "btn btn-primary",
            attrs: { type: "button", ...(data.projects.length ? {} : { disabled: "true" }) },
            children: [svgIcon("spark", 13), "Generate Smart Prompts"],
            onClick: async () => {
              const slug = projSelect.value;
              const goal = goalInput.value.trim();
              if (!goal) {
                pushToast("Enter a goal description first.", "info");
                return;
              }
              try {
                const res = await rpc.generateDetourPrompt(slug, goal);
                view.lastDetourResult = res;
                view.detourOutput = res.prompt;
                view.notebookPromptOutput = res.notebook_search_prompt || "";
                renderMain();
                const routedMsg = res.decision?.used_decision_model
                  ? `Routed to ${res.project} via gemini-decision-1 (risk ${res.decision.risk_score}/5).`
                  : `Generated Notebook + Web App prompts for ${res.project}.`;
                pushToast(routedMsg, "success");
              } catch (err) {
                pushToast(err instanceof Error ? err.message : String(err), "error");
              }
            },
          }),
          view.notebookPromptOutput
            ? el("button", {
                className: "btn btn-secondary",
                attrs: { type: "button" },
                children: [svgIcon("copy", 13), "Copy Notebook"],
                onClick: () => void copyText(view.notebookPromptOutput, "Notebook search prompt"),
              })
            : null,
          view.detourOutput
            ? el("button", {
                className: "btn btn-secondary",
                attrs: { type: "button" },
                children: [svgIcon("copy", 13), "Copy Web App"],
                onClick: () => void copyText(view.detourOutput, "Web App plan prompt"),
              })
            : null,
        ],
      }),
    ],
  });

  const trackACard = el("div", {
    className: "subcard",
    children: [
      el("div", {
        className: "row-between",
        children: [
          el("span", { className: "card-title", text: "Track A · Deep Research API" }),
          badge(
            `${data.deep_research.daily_count}/${data.deep_research.daily_job_cap} today`,
            data.deep_research.enabled ? "accent" : "neutral",
          ),
        ],
      }),
      el("div", {
        className: "subtle-meta",
        text: data.deep_research.enabled
          ? "Optional API autopilot — runs async research, stages Notebook, commits approved plan."
          : `Optional: set ${data.deep_research.credential_env || "GEMINI_API_KEY"} for API-driven Track A.`,
      }),
      el("div", {
        className: "row",
        children: [
          el("button", {
            className: "btn btn-secondary",
            attrs: { type: "button", ...(data.projects.length && !view.busy ? {} : { disabled: "true" }) },
            children: [svgIcon("research", 13), "Launch Deep Research"],
            onClick: () => {
              const slug = projSelect.value || data.projects[0]?.slug || "";
              const goal = goalInput.value.trim();
              if (!slug || !goal) {
                pushToast("Select a project and enter a goal first.", "info");
                return;
              }
              void requestPreview("start_deep_research", { project_slug: slug, goal });
            },
          }),
        ],
      }),
    ],
  });

  const detour = view.lastDetourResult;
  const insightBox = detour
    ? el("div", {
        className: "subcard",
        children: [
          el("div", {
            className: "row-between",
            children: [
              el("span", { className: "card-title", text: `Route & Memory · ${detour.project}` }),
              el("div", {
                className: "row",
                children: [
                  detour.decision
                    ? badge(
                        detour.decision.recommended_route === "review_existing_plan"
                          ? "Possible Duplicate"
                          : detour.decision.recommended_route === "direct_build"
                            ? "Direct Build Ready"
                            : "Track B Research",
                        detour.decision.is_duplicate
                          ? "warn"
                          : detour.decision.recommended_route === "direct_build"
                            ? "success"
                            : "accent",
                      )
                    : null,
                  detour.decision
                    ? badge(
                        `Risk ${detour.decision.risk_score}/5`,
                        detour.decision.risk_score >= 4 ? "danger" : detour.decision.risk_score >= 3 ? "warn" : "neutral",
                      )
                    : null,
                  badge(detour.used_embeddings ? "Vector recall" : "Local recall", "neutral"),
                ],
              }),
            ],
          }),
          detour.memory_hits && detour.memory_hits.length > 0
            ? el("div", {
                className: "stack",
                children: detour.memory_hits.map((hit) =>
                  el("div", {
                    className: "diag-row",
                    children: [
                      el("span", {
                        className: "diag-key",
                        text: `[${hit.project_slug}] ${hit.title}`,
                      }),
                      el("span", {
                        className: "diag-val",
                        text: `${hit.kind} · ${Math.round(hit.score * 100)}%`,
                      }),
                    ],
                  }),
                ),
              })
            : el("div", {
                className: "subtle-meta",
                text: "No closely matching past notes found across registered projects.",
              }),
        ],
      })
    : null;

  leftCol.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", { className: "card-title", text: "Research & Plan Intake" }),
        el("div", { className: "field", children: [el("label", { text: "Project" }), projSelect] }),
        el("div", { className: "field", children: [el("label", { text: "Goal" }), goalInput] }),
        el("div", { className: "track-grid", children: [trackBCard, trackACard] }),
        insightBox,
        view.notebookPromptOutput
          ? el("div", {
              className: "stack",
              children: [
                el("div", {
                  className: "row-between",
                  children: [
                    el("span", {
                      className: "section-label",
                      text: `Step 1 · Notebook Search Prompt (${view.notebookPromptOutput.length}/900 chars)`,
                    }),
                    el("button", {
                      className: "btn btn-ghost",
                      attrs: { type: "button" },
                      children: [svgIcon("copy", 13), "Copy Notebook Prompt"],
                      onClick: () => void copyText(view.notebookPromptOutput, "Notebook search prompt"),
                    }),
                  ],
                }),
                el("pre", { className: "pre-box", text: view.notebookPromptOutput }),
              ],
            })
          : null,
        view.detourOutput
          ? el("div", {
              className: "stack",
              children: [
                el("div", {
                  className: "row-between",
                  children: [
                    el("span", { className: "section-label", text: "Step 2 · Gemini Web App Plan Prompt" }),
                    el("button", {
                      className: "btn btn-ghost",
                      attrs: { type: "button" },
                      children: [svgIcon("copy", 13), "Copy Web App Prompt"],
                      onClick: () => void copyText(view.detourOutput, "Web App plan prompt"),
                    }),
                  ],
                }),
                el("pre", { className: "pre-box", text: view.detourOutput }),
              ],
            })
          : null,
      ],
    }),
  );

  const visibleJobs = view.selectedProject
    ? data.research_jobs.filter((j) => j.project_slug === view.selectedProject)
    : data.research_jobs;

  rightCol.appendChild(
    el("div", { className: "section-label", text: `Track A Job Queue (${visibleJobs.length})` }),
  );

  if (!visibleJobs.length) {
    rightCol.appendChild(
      emptyState({
        icon: "research",
        title: "No Track A research jobs",
        description: "Async Deep Research jobs launched from the intake panel appear here with live status and reports.",
      }),
    );
  } else {
    for (const rj of visibleJobs) {
      const active = rj.status === "queued" || rj.status === "in_progress";
      const tone: BadgeTone = rj.status === "completed" ? "success" : active ? "warn" : "danger";
      rightCol.appendChild(
        el("div", {
          className: active ? "card card-accent" : "card",
          children: [
            el("div", {
              className: "card-head",
              children: [
                el("div", {
                  className: "card-title-group",
                  children: [
                    badge(projectTagLookup(data, rj.project_slug), "neutral", { mono: true }),
                    el("span", { className: "card-title", text: rj.goal.slice(0, 72) }),
                  ],
                }),
                badge(rj.status, tone, { pulse: active }),
              ],
            }),
            el("div", {
              className: "subtle-meta mono",
              text: `${rj.job_id} · polls: ${rj.poll_count}${rj.updated_at ? ` · ${formatShortTime(rj.updated_at)}` : ""}`,
            }),
            rj.error ? el("div", { className: "error-inline", text: rj.error }) : null,
            el("div", {
              className: "row",
              children: [
                active
                  ? el("button", {
                      className: "btn btn-primary",
                      attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
                      text: "Poll Status",
                      onClick: () => void requestPreview("poll_deep_research", { job_id: rj.job_id }),
                    })
                  : null,
                active
                  ? el("button", {
                      className: "btn btn-danger",
                      attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
                      text: "Cancel",
                      onClick: () => void requestPreview("cancel_deep_research", { job_id: rj.job_id }),
                    })
                  : null,
                rj.status === "completed"
                  ? el("button", {
                      className: "btn btn-secondary",
                      attrs: { type: "button" },
                      children: [svgIcon("terminal", 13), "View Report"],
                      onClick: () => void openJobLog(rj.job_id),
                    })
                  : null,
              ],
            }),
          ],
        }),
      );
    }
  }

  split.appendChild(leftCol);
  split.appendChild(rightCol);
  return split;
}

/* ==================== TAB 4: BUILDS & DRAFT PRS ==================== */

function renderBuildsTab(data: DashboardState): HTMLElement {
  const split = el("div", { className: "grid-split" });
  const leftCol = el("div", { className: "stack" });
  const rightCol = el("div", { className: "stack sticky-pane" });

  leftCol.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "row-between",
          children: [
            el("div", {
              className: "stack",
              children: [
                el("div", { className: "card-title", text: "Mode 3 Isolated Builds & Draft PRs" }),
                el("div", {
                  className: "muted",
                  text: "Runs on isolated eco/* worktrees with 4-check pre-push gate. Zero pushes to main.",
                }),
              ],
            }),
            el("button", {
              className: "btn btn-primary",
              attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
              children: [svgIcon("refresh", 13), "Refresh Merged PRs"],
              onClick: () => void requestPreview("refresh_merged_snapshot", {}),
            }),
          ],
        }),
      ],
    }),
  );

  const visibleBuilds = view.selectedProject
    ? data.builds.filter((b) => b.project_slug === view.selectedProject)
    : data.builds;

  if (!visibleBuilds.length) {
    leftCol.appendChild(
      emptyState({
        icon: "builds",
        title: "No Mode 3 builds yet",
        description: "Approve a plan in the Inbox tab to launch an isolated branch build and Draft PR.",
        actionLabel: "Go to Inbox",
        onAction: () => void switchTab("inbox"),
      }),
    );
  } else {
    for (const b of visibleBuilds) {
      const isActive = b.status === "running";
      const tone: BadgeTone =
        b.status === "merged" || b.status === "draft_pr_open" || b.status === "verified_local"
          ? "success"
          : isActive
            ? "warn"
            : "danger";
      leftCol.appendChild(
        el("div", {
          className: b.status === "draft_pr_open" || isActive ? "card card-accent" : "card",
          children: [
            el("div", {
              className: "card-head",
              children: [
                el("div", {
                  className: "card-title-group",
                  children: [
                    badge(projectTagLookup(data, b.project_slug), "neutral", { mono: true }),
                    el("span", { className: "card-title mono", text: b.branch }),
                  ],
                }),
                badge(b.status, tone, { pulse: isActive }),
              ],
            }),
            el("div", {
              className: "row",
              children: [
                badge(b.runner_profile, "neutral"),
                b.pr_number ? badge(`PR #${b.pr_number}`, "accent", { mono: true }) : null,
                b.merge_commit ? badge(`merged ${b.merge_commit.slice(0, 7)}`, "success", { mono: true }) : null,
                b.updated_at ? el("span", { className: "subtle-meta", text: formatShortTime(b.updated_at) }) : null,
              ],
            }),
            b.error ? el("div", { className: "error-inline", text: b.error }) : null,
            el("div", {
              className: "row",
              children: [
                el("button", {
                  className: view.jobLogId === b.job_id ? "btn btn-primary" : "btn btn-secondary",
                  attrs: { type: "button" },
                  children: [svgIcon("terminal", 13), "View Log"],
                  onClick: () => void openJobLog(b.job_id),
                }),
              ],
            }),
          ],
        }),
      );
    }
  }

  // Right Pane: Bounded Monospace Log Viewer (<= 32 KiB/slice)
  const jobInput = el("input", {
    className: "input",
    attrs: { type: "text", placeholder: "Enter job-id to inspect log..." },
  }) as HTMLInputElement;
  jobInput.value = view.jobLogId;
  jobInput.addEventListener("input", () => {
    view.jobLogId = jobInput.value.trim();
  });

  const isTailing = logTimer !== null;
  rightCol.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "row-between",
          children: [
            el("div", {
              className: "card-title-group",
              children: [
                svgIcon("terminal", 14),
                el("span", {
                  className: "card-title",
                  text: view.jobLogId ? `Log · ${view.jobLogId}` : "Job Log Viewer",
                }),
              ],
            }),
            el("div", {
              className: "row",
              children: [
                isTailing ? badge("Auto-tailing (3s)", "warn", { pulse: true }) : null,
                view.jobLogText
                  ? el("button", {
                      className: "btn btn-ghost btn-icon",
                      attrs: { type: "button", "aria-label": "Copy log", title: "Copy log" },
                      children: [svgIcon("copy", 13)],
                      onClick: () => void copyText(view.jobLogText, "job log"),
                    })
                  : null,
                view.jobLogText
                  ? el("button", {
                      className: "btn btn-ghost btn-icon",
                      attrs: { type: "button", "aria-label": "Clear log", title: "Clear log" },
                      children: [svgIcon("close", 13)],
                      onClick: () => {
                        view.jobLogId = "";
                        view.jobLogOffset = 0;
                        view.jobLogText = "";
                        stopLogPolling();
                        renderMain();
                      },
                    })
                  : null,
              ],
            }),
          ],
        }),
        el("pre", {
          className: "log-viewer",
          attrs: { id: "ge-log-viewer" },
          text: view.jobLogText || "Select any build or research job to inspect bounded logs (<= 32 KiB/slice).",
        }),
        el("div", {
          className: "row",
          children: [
            el("div", { className: "field", attrs: { style: "flex:1 1 160px" }, children: [jobInput] }),
            el("button", {
              className: "btn btn-secondary",
              attrs: { type: "button" },
              text: "Tail",
              onClick: () => void openJobLog(jobInput.value),
            }),
          ],
        }),
      ],
    }),
  );

  split.appendChild(leftCol);
  split.appendChild(rightCol);
  return split;
}

/* ==================== TAB 5: SETTINGS ==================== */

function renderSettingsTab(data: DashboardState): HTMLElement {
  const wrap = el("div", { className: "stack" });
  const grid = el("div", { className: "grid-settings" });

  // Card 1: Hub Polling Cadence (Segmented Control)
  const pollControl = segmentedControl<PollInterval>({
    ariaLabel: "Hub polling interval",
    value: data.poll_interval,
    disabled: view.busy,
    options: [
      { value: "1m", label: "1m" },
      { value: "5m", label: "5m" },
      { value: "15m", label: "15m" },
      { value: "manual", label: "Manual" },
    ],
    onChange: (next) => {
      void requestPreview("set_poll_interval", { interval: next });
    },
  });

  grid.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "card-head",
          children: [
            el("span", { className: "card-title", text: "Hub Polling Cadence" }),
            badge(formatCadenceLabel(data.poll_interval), "accent"),
          ],
        }),
        pollControl,
        el("div", {
          className: "muted",
          text: "Dual-ETag HTTP 304 polling spends 0 AI tokens on idle ticks and automatically updates your installed hub-watcher sidecar cadence without touching config.json.",
        }),
      ],
    }),
  );

  // Card 2: Optional Small Helper (Segmented Controls + Progressive Disclosure)
  if (!view.helperDraft) {
    syncHelperDraftFromData(data, true);
  }
  const draft = view.helperDraft!;
  const savedHelper = data.small_helper;
  const helperChanged =
    draft.mode !== savedHelper.mode ||
    draft.provider !== savedHelper.provider ||
    draft.endpoint !== savedHelper.endpoint ||
    draft.model_id !== savedHelper.model_id ||
    draft.credential_env !== savedHelper.credential_env;

  const modeSeg = segmentedControl<"off" | "triage_preview">({
    ariaLabel: "Small helper mode",
    value: draft.mode,
    disabled: view.busy,
    options: [
      { value: "off", label: "Off (0 tok)" },
      { value: "triage_preview", label: "On (Triage & Preview)" },
    ],
    onChange: (next) => {
      draft.mode = next;
      draft.dirty = true;
      renderMain();
    },
  });

  const helperChildren: Array<Node | null> = [
    el("div", {
      className: "card-head",
      children: [
        el("span", { className: "card-title", text: "Optional Small Helper" }),
        badge(
          draft.mode === "off"
            ? "Off (0 tok)"
            : savedHelper.credential_present
              ? "Key detected"
              : "Keyless / Unset",
          draft.mode === "off" ? "neutral" : savedHelper.credential_present ? "success" : "warn",
        ),
      ],
    }),
    modeSeg,
  ];

  if (draft.mode === "triage_preview") {
    const providerSeg = segmentedControl<"openai_compatible" | "cloud_fast_tier">({
      ariaLabel: "Small helper provider",
      value: draft.provider,
      compact: true,
      disabled: view.busy,
      options: [
        { value: "openai_compatible", label: "OpenAI-Compatible" },
        { value: "cloud_fast_tier", label: "Cloud Fast Tier" },
      ],
      onChange: (next) => {
        draft.provider = next;
        draft.dirty = true;
        renderMain();
      },
    });

    const endpointInput = el("input", {
      className: "input",
      attrs: { type: "text", placeholder: "https://openrouter.ai/api/v1 or http://127.0.0.1:11434/v1" },
    }) as HTMLInputElement;
    endpointInput.value = draft.endpoint;
    endpointInput.addEventListener("input", () => {
      draft.endpoint = endpointInput.value;
      draft.dirty = true;
    });

    const modelInput = el("input", {
      className: "input",
      attrs: { type: "text", placeholder: "e.g. openrouter/... or local model id" },
    }) as HTMLInputElement;
    modelInput.value = draft.model_id;
    modelInput.addEventListener("input", () => {
      draft.model_id = modelInput.value;
      draft.dirty = true;
    });

    const envInput = el("input", {
      className: "input mono",
      attrs: { type: "text", placeholder: "ECOSYSTEM_HELPER_KEY (env var name only)" },
    }) as HTMLInputElement;
    envInput.value = draft.credential_env;
    envInput.addEventListener("input", () => {
      draft.credential_env = envInput.value;
      draft.dirty = true;
    });

    helperChildren.push(
      el("div", { className: "field", children: [el("label", { text: "Provider" }), providerSeg] }),
      el("div", { className: "field", children: [el("label", { text: "Endpoint URL" }), endpointInput] }),
      el("div", { className: "field", children: [el("label", { text: "Model ID" }), modelInput] }),
      el("div", {
        className: "field",
        children: [
          el("label", { text: "API Key Env Var Name" }),
          envInput,
          el("div", {
            className: "subtle-meta",
            text: "Environment variable name only — never paste raw API keys.",
          }),
        ],
      }),
    );
  } else {
    helperChildren.push(
      el("div", {
        className: "muted",
        text: "Disabled by default (0 tokens). Structured plans bypass the helper automatically even when enabled.",
      }),
    );
  }

  if (draft.mode === "triage_preview" || helperChanged) {
    helperChildren.push(
      el("div", {
        className: "row",
        children: [
          el("button", {
            className: "btn btn-primary",
            attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
            text: "Save Helper Settings",
            onClick: () => {
              void requestPreview("configure_helper", {
                mode: draft.mode,
                provider: draft.provider,
                endpoint: draft.endpoint.trim(),
                model_id: draft.model_id.trim(),
                credential_env: draft.credential_env.trim(),
              });
            },
          }),
          helperChanged
            ? el("button", {
                className: "btn btn-ghost",
                attrs: { type: "button" },
                text: "Reset",
                onClick: () => {
                  syncHelperDraftFromData(data, true);
                  renderMain();
                },
              })
            : null,
        ],
      }),
    );
  }

  grid.appendChild(el("div", { className: "card", children: helperChildren }));

  // Card 3: v2.1 Cross-Project Memory & Decision Router (gemini-embedding-2 + gemini-decision-1)
  if (!view.memoryDraft) {
    syncMemoryDraftFromData(data, true);
  }
  const mrDraft = view.memoryDraft!;
  const savedMr = data.memory_router;
  const mrChanged =
    mrDraft.mode !== (savedMr?.mode ?? "off") ||
    mrDraft.embedding_provider !== (savedMr?.embedding_provider ?? "gemini") ||
    mrDraft.embedding_model !== (savedMr?.embedding_model ?? "gemini-embedding-2") ||
    mrDraft.embedding_dim !== (savedMr?.embedding_dim ?? 768) ||
    mrDraft.embedding_endpoint !== (savedMr?.embedding_endpoint ?? "") ||
    mrDraft.decision_model !== (savedMr?.decision_model ?? "gemini-decision-1") ||
    mrDraft.credential_env !== (savedMr?.credential_env ?? "GEMINI_API_KEY");

  const mrModeSeg = segmentedControl<MemoryRouterMode>({
    ariaLabel: "Memory and decision router mode",
    value: mrDraft.mode,
    compact: true,
    disabled: view.busy,
    options: [
      { value: "off", label: "Off (0 tok)" },
      { value: "embedding_only", label: "Embeddings" },
      { value: "decision_and_embedding", label: "Decision + Embeddings" },
    ],
    onChange: (next) => {
      mrDraft.mode = next;
      mrDraft.dirty = true;
      renderMain();
    },
  });

  const mrChildren: Array<Node | null> = [
    el("div", {
      className: "card-head",
      children: [
        el("span", { className: "card-title", text: "Memory & Decision Router (Track B)" }),
        el("div", {
          className: "row",
          children: [
            badge(
              `${savedMr?.indexed_docs ?? 0} docs indexed`,
              (savedMr?.indexed_docs ?? 0) > 0 ? "success" : "neutral",
            ),
            badge(
              mrDraft.mode === "off"
                ? "Off"
                : savedMr?.credential_present
                  ? "Key detected"
                  : "Env unset",
              mrDraft.mode === "off" ? "neutral" : savedMr?.credential_present ? "success" : "warn",
            ),
          ],
        }),
      ],
    }),
    mrModeSeg,
  ];

  if (mrDraft.mode !== "off") {
    const embProvSeg = segmentedControl<EmbeddingProvider>({
      ariaLabel: "Embedding provider",
      value: mrDraft.embedding_provider,
      compact: true,
      disabled: view.busy,
      options: [
        { value: "gemini", label: "Google AI Studio (gemini-embedding-2)" },
        { value: "openai_compatible", label: "Local OpenAI-Compatible" },
      ],
      onChange: (next) => {
        mrDraft.embedding_provider = next;
        mrDraft.dirty = true;
        renderMain();
      },
    });

    const embModelInput = el("input", {
      className: "input mono",
      attrs: { type: "text", placeholder: "gemini-embedding-2" },
    }) as HTMLInputElement;
    embModelInput.value = mrDraft.embedding_model;
    embModelInput.addEventListener("input", () => {
      mrDraft.embedding_model = embModelInput.value;
      mrDraft.dirty = true;
    });

    const decModelInput = el("input", {
      className: "input mono",
      attrs: { type: "text", placeholder: "gemini-decision-1" },
    }) as HTMLInputElement;
    decModelInput.value = mrDraft.decision_model;
    decModelInput.addEventListener("input", () => {
      mrDraft.decision_model = decModelInput.value;
      mrDraft.dirty = true;
    });

    const mrEnvInput = el("input", {
      className: "input mono",
      attrs: { type: "text", placeholder: "GEMINI_API_KEY" },
    }) as HTMLInputElement;
    mrEnvInput.value = mrDraft.credential_env;
    mrEnvInput.addEventListener("input", () => {
      mrDraft.credential_env = mrEnvInput.value;
      mrDraft.dirty = true;
    });

    const dimSeg = segmentedControl<"768" | "1536" | "3072">({
      ariaLabel: "Embedding vector dimensions",
      value: (String(mrDraft.embedding_dim) === "1536" || String(mrDraft.embedding_dim) === "3072"
        ? String(mrDraft.embedding_dim)
        : "768") as "768" | "1536" | "3072",
      compact: true,
      disabled: view.busy,
      options: [
        { value: "768", label: "768d (Compact)" },
        { value: "1536", label: "1536d" },
        { value: "3072", label: "3072d (Full)" },
      ],
      onChange: (next) => {
        mrDraft.embedding_dim = Number(next);
        mrDraft.dirty = true;
        renderMain();
      },
    });

    mrChildren.push(
      el("div", { className: "field", children: [el("label", { text: "Embedding Provider" }), embProvSeg] }),
      el("div", { className: "field", children: [el("label", { text: "Embedding Model" }), embModelInput] }),
      el("div", { className: "field", children: [el("label", { text: "Vector Dimensions (MRL)" }), dimSeg] }),
    );

    if (mrDraft.embedding_provider === "openai_compatible") {
      const embUrlInput = el("input", {
        className: "input",
        attrs: { type: "text", placeholder: "http://127.0.0.1:11434/v1" },
      }) as HTMLInputElement;
      embUrlInput.value = mrDraft.embedding_endpoint;
      embUrlInput.addEventListener("input", () => {
        mrDraft.embedding_endpoint = embUrlInput.value;
        mrDraft.dirty = true;
      });
      mrChildren.push(
        el("div", { className: "field", children: [el("label", { text: "Embedding Endpoint URL" }), embUrlInput] }),
      );
    }

    if (mrDraft.mode === "decision_and_embedding") {
      mrChildren.push(
        el("div", { className: "field", children: [el("label", { text: "Decision Model (0 output tokens)" }), decModelInput] }),
      );
    }

    mrChildren.push(
      el("div", {
        className: "field",
        children: [
          el("label", { text: "API Key Env Var Name" }),
          mrEnvInput,
          el("div", {
            className: "subtle-meta",
            text: "Env-var name only (e.g. GEMINI_API_KEY). Zero secrets stored on disk.",
          }),
        ],
      }),
    );
  } else {
    mrChildren.push(
      el("div", {
        className: "muted",
        text: "Off by default (0 API calls). Track B still generates both 1-click Notebook + Web App prompts using fast local keyword recall.",
      }),
    );
  }

  mrChildren.push(
    el("div", {
      className: "row",
      children: [
        mrChanged || mrDraft.mode !== "off"
          ? el("button", {
              className: "btn btn-primary",
              attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
              text: "Save Router Settings",
              onClick: () => {
                void requestPreview("configure_memory_router", {
                  mode: mrDraft.mode,
                  embedding_provider: mrDraft.embedding_provider,
                  embedding_model: mrDraft.embedding_model.trim() || "gemini-embedding-2",
                  embedding_dim: mrDraft.embedding_dim,
                  embedding_endpoint: mrDraft.embedding_endpoint.trim(),
                  decision_model: mrDraft.decision_model.trim() || "gemini-decision-1",
                  credential_env: mrDraft.credential_env.trim(),
                });
              },
            })
          : null,
        el("button", {
          className: "btn btn-secondary",
          attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
          children: [svgIcon("refresh", 13), "Reindex Memory"],
          onClick: () => void requestPreview("reindex_memory", {}),
        }),
      ],
    }),
  );

  wrap.appendChild(grid);
  wrap.appendChild(el("div", { className: "card", children: mrChildren }));

  // Full-width collapsible Technical Diagnostics footer (progressive disclosure)
  const diagRows: Array<[string, string]> = [
    ["Version / Milestone", data.milestone],
    ["CAS State Revision", String(data.state_revision)],
    ["Registry SHA-256", data.projects_json_sha256.slice(0, 16)],
    ["Shared State Dir", data.state_dir],
    ["Registry Path", data.registry_path],
    ["Last Poll Event", data.poll_status.last_event_ts || "(none yet)"],
    ["Total Poll Events", String(data.poll_status.total_events)],
  ];

  const diagDetails = el("details", {
    className: "collapsible-panel",
    attrs: view.diagOpen ? { open: "true" } : {},
    children: [
      el("summary", {
        children: [
          el("span", {
            className: "row",
            children: [
              svgIcon("chevron", 14, "collapsible-chevron"),
              "Technical Diagnostics",
            ],
          }),
          badge(`rev ${data.state_revision}`, "neutral", { mono: true }),
        ],
      }),
      el("div", {
        className: "collapsible-body",
        children: [
          el("div", {
            className: "diag-grid",
            children: diagRows.map(([k, v]) =>
              el("div", {
                className: "diag-row",
                children: [
                  el("span", { className: "diag-key", text: k }),
                  el("span", { className: "diag-val", text: v }),
                ],
              }),
            ),
          }),
        ],
      }),
    ],
  }) as HTMLDetailsElement;
  diagDetails.addEventListener("toggle", () => {
    view.diagOpen = diagDetails.open;
  });
  wrap.appendChild(diagDetails);

  return wrap;
}

/* ==================== ACCESSIBLE CONFIRMATION MODAL ==================== */

function renderModal(): void {
  clearEl(modalMount);
  const p = view.pendingApproval;
  if (!p) return;

  const isDanger = DANGER_ACTIONS.has(p.action);
  const confirmBtn = el("button", {
    className: isDanger ? "btn btn-danger-solid" : "btn btn-primary",
    attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
    text: view.busy ? "Applying…" : "Confirm & Apply",
    onClick: () => void confirmPending(),
  }) as HTMLButtonElement;

  const cancelBtn = el("button", {
    className: "btn btn-secondary",
    attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
    text: "Cancel",
    onClick: () => closeModal(true),
  }) as HTMLButtonElement;

  const closeBtn = el("button", {
    className: "btn btn-ghost btn-icon",
    attrs: { type: "button", "aria-label": "Cancel" },
    children: [svgIcon("close", 15)],
    onClick: () => closeModal(true),
  }) as HTMLButtonElement;

  const dialog = el("div", {
    className: "modal-dialog",
    attrs: {
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": "ge-modal-title",
      "aria-describedby": "ge-modal-desc",
    },
    children: [
      el("div", {
        className: "modal-head",
        children: [
          el("div", {
            className: "modal-title-wrap",
            children: [
              svgIcon(isDanger ? "warn" : "check", 16),
              el("h2", {
                className: "modal-title",
                attrs: { id: "ge-modal-title" },
                text: "Confirm Action",
              }),
            ],
          }),
          closeBtn,
        ],
      }),
      el("p", {
        className: "modal-summary",
        attrs: { id: "ge-modal-desc" },
        text: p.summary,
      }),
      el("div", {
        className: "modal-meta",
        text: `Single-use token · expires ${formatExpiryClock(p.expires_at)}`,
      }),
      el("div", {
        className: "modal-actions",
        children: [cancelBtn, confirmBtn],
      }),
    ],
  });

  const backdrop = el("div", {
    className: "modal-backdrop",
    children: [dialog],
  });

  backdrop.addEventListener("click", (ev) => {
    if (ev.target === backdrop && !view.busy) {
      closeModal(true);
    }
  });

  dialog.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !view.busy) {
      ev.preventDefault();
      closeModal(true);
      return;
    }
    if (ev.key === "Tab") {
      const focusables = [closeBtn, cancelBtn, confirmBtn].filter((b) => !b.disabled);
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (ev.shiftKey && document.activeElement === first) {
        ev.preventDefault();
        last.focus();
      } else if (!ev.shiftKey && document.activeElement === last) {
        ev.preventDefault();
        first.focus();
      }
    }
  });

  modalMount.appendChild(backdrop);

  if (activeModalApprovalId !== p.approval_id) {
    activeModalApprovalId = p.approval_id;
    window.requestAnimationFrame(() => {
      (isDanger ? cancelBtn : confirmBtn).focus();
    });
  }
}

/* ==================== MAIN EXECUTIVE SHELL ==================== */

function renderSkeleton(): HTMLElement {
  return el("div", {
    className: "stack",
    children: [
      el("div", {
        className: "kpi-grid",
        children: [
          el("div", { className: "skeleton-box skeleton-kpi" }),
          el("div", { className: "skeleton-box skeleton-kpi" }),
          el("div", { className: "skeleton-box skeleton-kpi" }),
          el("div", { className: "skeleton-box skeleton-kpi" }),
        ],
      }),
      el("div", {
        className: "grid-projects",
        children: [
          el("div", { className: "skeleton-box skeleton-card" }),
          el("div", { className: "skeleton-box skeleton-card" }),
        ],
      }),
    ],
  });
}

function renderMain(): void {
  clearEl(mainMount);
  const data = view.data;

  // Compute global KPI metrics (defensively handling optional arrays)
  const inboxNotes = Array.isArray(data?.inbox_notes) ? data.inbox_notes : [];
  const buildsList = Array.isArray(data?.builds) ? data.builds : [];
  const researchList = Array.isArray(data?.research_jobs) ? data.research_jobs : [];
  const quarantinedList = Array.isArray(data?.quarantined) ? data.quarantined : [];
  const readyCount = inboxNotes.filter((n) => n.status === "approved").length;
  const openDraftPrCount = buildsList.filter((b) => b.status === "draft_pr_open").length;
  const activeResearchCount = researchList.filter((r) => r.status === "queued" || r.status === "in_progress").length;
  const quarantinedTotal = quarantinedList.length;

  // 1. Calm Executive Header
  const hasErrorToast = view.toasts.some((t) => t.tone === "error");
  const healthTone: BadgeTone = hasErrorToast
    ? "danger"
    : view.busy || quarantinedTotal > 0 || activeResearchCount > 0
      ? "warn"
      : "success";
  const lastSyncLabel = data?.poll_status.last_event_ts
    ? `Synced ${formatShortTime(data.poll_status.last_event_ts)}`
    : data
      ? "Ready · 0 tok idle"
      : "Connecting…";

  mainMount.appendChild(
    el("header", {
      className: "topbar",
      children: [
        el("div", {
          className: "brand-block",
          children: [
            el("div", {
              className: "brand-row",
              children: [
                el("h1", { className: "title", text: "Google Ecosystem" }),
                data ? el("span", { className: "cadence-pill", text: formatCadenceLabel(data.poll_interval) }) : null,
              ],
            }),
            el("div", {
              className: "status-line",
              children: [
                el("span", {
                  className: `status-dot dot-${healthTone}${view.syncing || activeResearchCount > 0 ? " pulse" : ""}`,
                }),
                el("span", { text: view.syncing ? "Polling Hub…" : lastSyncLabel }),
              ],
            }),
          ],
        }),
        el("div", {
          className: "toolbar-actions",
          children: [
            el("button", {
              className: "btn btn-primary",
              attrs: { type: "button", ...(view.busy ? { disabled: "true" } : {}) },
              children: [
                svgIcon("sync", 14, view.syncing ? "spin" : ""),
                view.syncing ? "Syncing…" : "Sync Now",
              ],
              onClick: () => void runSyncNow(),
            }),
            el("button", {
              className: "btn btn-secondary btn-icon",
              attrs: {
                type: "button",
                "aria-label": "Refresh state",
                title: "Refresh state",
                ...(view.busy ? { disabled: "true" } : {}),
              },
              children: [svgIcon("refresh", 14)],
              onClick: () => void refreshState(false),
            }),
          ],
        }),
      ],
    }),
  );

  if (!data) {
    mainMount.appendChild(renderSkeleton());
    return;
  }

  // 2. 4 Clickable KPI Tiles
  const kpiDefs: Array<{
    tab: TabId;
    icon: IconName;
    label: string;
    value: string;
    sub: string;
    highlight?: string;
    pulse?: boolean;
  }> = [
    {
      tab: "projects",
      icon: "projects",
      label: "Projects",
      value: String(data.projects.length),
      sub: view.selectedProject ? `Filtered: ${projectTagLookup(data, view.selectedProject)}` : "Registered",
    },
    {
      tab: "inbox",
      icon: "inbox",
      label: "Ready Plans",
      value: String(readyCount),
      sub: readyCount > 0 ? "Needs decision" : "All clear",
      highlight: readyCount > 0 ? "kpi-warn" : "",
    },
    {
      tab: "builds",
      icon: "builds",
      label: "Open Draft PRs",
      value: String(openDraftPrCount),
      sub: `${data.builds.length} total builds`,
      highlight: openDraftPrCount > 0 ? "kpi-accent" : "",
    },
    {
      tab: "research",
      icon: "research",
      label: "Research Today",
      value: `${data.deep_research.daily_count}/${data.deep_research.daily_job_cap}`,
      sub: activeResearchCount > 0 ? `${activeResearchCount} active` : data.deep_research.enabled ? "Track A ready" : "Track B (0 tok)",
      pulse: activeResearchCount > 0,
    },
  ];

  const kpiGrid = el("div", { className: "kpi-grid" });
  for (const k of kpiDefs) {
    const isCurrent = view.activeTab === k.tab;
    kpiGrid.appendChild(
      el("button", {
        className: `kpi-tile${isCurrent ? " active" : ""}${k.highlight ? ` ${k.highlight}` : ""}`,
        attrs: { type: "button", "aria-current": isCurrent ? "page" : "false" },
        children: [
          el("div", {
            className: "kpi-head",
            children: [
              el("span", { className: "kpi-label", text: k.label }),
              svgIcon(k.icon, 14),
            ],
          }),
          el("div", {
            className: "kpi-value-row",
            children: [
              el("span", { className: "kpi-value", text: k.value }),
              el("span", {
                className: "kpi-sub",
                children: [
                  k.pulse ? el("span", { className: "status-dot dot-warn pulse", attrs: { style: "margin-right:4px" } }) : null,
                  k.sub,
                ],
              }),
            ],
          }),
        ],
        onClick: () => void switchTab(k.tab),
      }),
    );
  }
  mainMount.appendChild(kpiGrid);

  // 3. Segmented Tab Bar + Project Filter Pill
  const tabDefs: Array<{ id: TabId; icon: IconName; label: string; count: number }> = [
    { id: "projects", icon: "projects", label: "Projects", count: data.projects.length },
    { id: "inbox", icon: "inbox", label: "Inbox", count: readyCount },
    { id: "research", icon: "research", label: "Research", count: activeResearchCount },
    { id: "builds", icon: "builds", label: "Builds & PRs", count: openDraftPrCount },
    { id: "settings", icon: "settings", label: "Settings", count: 0 },
  ];

  const tabStrip = el("div", {
    className: "tab-strip",
    attrs: { role: "tablist", "aria-label": "Dashboard sections" },
  });
  for (const t of tabDefs) {
    const active = view.activeTab === t.id;
    tabStrip.appendChild(
      el("button", {
        className: active ? "tab-btn active" : "tab-btn",
        attrs: { type: "button", role: "tab", "aria-selected": active ? "true" : "false" },
        children: [
          svgIcon(t.icon, 13),
          t.label,
          t.count > 0 ? el("span", { className: "tab-count", text: String(t.count) }) : null,
        ],
        onClick: () => void switchTab(t.id),
      }),
    );
  }

  const filterSelect = el("select", {
    className: view.selectedProject ? "filter-pill filtered" : "filter-pill",
    attrs: { "aria-label": "Filter by project" },
    children: [
      el("option", { text: "All Projects", attrs: { value: "" } }),
      ...data.projects.map((p) =>
        el("option", { text: `${p.tag} · ${p.project}`, attrs: { value: p.slug } }),
      ),
    ],
  }) as HTMLSelectElement;
  filterSelect.value = view.selectedProject;
  filterSelect.addEventListener("change", () => {
    void setSelectedProject(filterSelect.value);
  });

  const filterWrap = el("div", {
    className: "filter-wrap",
    children: [
      filterSelect,
      view.selectedProject
        ? el("button", {
            className: "btn btn-ghost btn-icon",
            attrs: { type: "button", "aria-label": "Clear project filter", title: "Clear filter" },
            children: [svgIcon("close", 13)],
            onClick: () => void setSelectedProject(""),
          })
        : null,
    ],
  });

  mainMount.appendChild(
    el("nav", {
      className: "nav-bar",
      attrs: { "aria-label": "Dashboard navigation" },
      children: [tabStrip, filterWrap],
    }),
  );

  // 4. Active Tab Content
  const panel = el("main", { attrs: { role: "tabpanel" } });
  if (view.activeTab === "projects") {
    panel.appendChild(renderProjectsTab(data));
  } else if (view.activeTab === "inbox") {
    panel.appendChild(renderInboxTab(data));
  } else if (view.activeTab === "research") {
    panel.appendChild(renderResearchTab(data));
  } else if (view.activeTab === "builds") {
    panel.appendChild(renderBuildsTab(data));
  } else {
    panel.appendChild(renderSettingsTab(data));
  }
  mainMount.appendChild(panel);
}

/* ==================== MCP APP LIFECYCLE ==================== */

app.ontoolinput = ({ arguments: args }) => {
  if (args && typeof args.project_slug === "string") {
    view.selectedProject = args.project_slug;
  }
  if (
    args &&
    typeof args.tab === "string" &&
    ["projects", "inbox", "research", "builds", "settings"].includes(args.tab)
  ) {
    view.activeTab = args.tab as TabId;
  }
  renderMain();
};

app.ontoolresult = (result) => {
  const payload = result?.structuredContent as DashboardState | undefined;
  if (payload && Array.isArray(payload.projects)) {
    initializedFromResult = true;
    initialResultWasFiltered = Boolean(payload.selected_project);
    view.data = payload;
    syncHelperDraftFromData(payload);
    syncMemoryDraftFromData(payload);
    view.activeTab = payload.active_tab || view.activeTab;
    view.selectedProject = payload.selected_project || view.selectedProject;
    updateLogPolling();
    renderMain();
  }
};

app.ontoolcancelled = () => {
  view.busy = false;
  view.syncing = false;
  pushToast("Tool call cancelled.", "info");
  renderMain();
};

app.onhostcontextchanged = (ctx) => {
  applyThemeContext(ctx);
};

async function boot(): Promise<void> {
  renderMain();
  try {
    await app.connect();
    applyThemeContext(app.getHostContext());
    if (!initializedFromResult) {
      await refreshState(true);
    }
  } catch (err) {
    pushToast(err instanceof Error ? err.message : String(err), "error");
    renderMain();
  }
}

void boot();
