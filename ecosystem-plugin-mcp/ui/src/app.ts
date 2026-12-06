import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import type { McpUiHostContext } from "@modelcontextprotocol/ext-apps";
import { badge, clearEl, el } from "./dom";
import { PluginRpc } from "./rpc";
import type {
  DashboardState,
  ExecutionMode,
  MutationPreview,
  PollInterval,
  ProjectInfo,
  TabId,
} from "./types";

const rootEl = document.getElementById("app-root")!;
const app = new App({ name: "Google Ecosystem", version: "2.0.0" });
const rpc = new PluginRpc(app);

interface AppViewState {
  data: DashboardState | null;
  activeTab: TabId;
  selectedProject: string;
  busy: boolean;
  notice: string;
  error: string;
  pendingApproval: MutationPreview | null;
  detourGoal: string;
  detourOutput: string;
  roughNoteInput: string;
  triageOutput: string;
  jobLogId: string;
  jobLogOffset: number;
  jobLogText: string;
}

const view: AppViewState = {
  data: null,
  activeTab: "projects",
  selectedProject: "",
  busy: false,
  notice: "",
  error: "",
  pendingApproval: null,
  detourGoal: "",
  detourOutput: "",
  roughNoteInput: "",
  triageOutput: "",
  jobLogId: "",
  jobLogOffset: 0,
  jobLogText: "",
};

let logTimer: number | null = null;
let initializedFromResult = false;

function applyThemeContext(ctx: McpUiHostContext | null | undefined): void {
  if (!ctx) return;
  if (ctx.theme) {
    applyDocumentTheme(ctx.theme);
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
}

function setStatus(notice: string, error = ""): void {
  view.notice = notice;
  view.error = error;
  render();
}

async function refreshState(preserveNotice = true): Promise<void> {
  if (view.busy) return;
  view.busy = true;
  if (!preserveNotice) {
    view.notice = "";
    view.error = "";
  }
  render();
  try {
    const fresh = await rpc.getState(view.selectedProject);
    view.data = fresh;
    if (!view.selectedProject && fresh.selected_project) {
      view.selectedProject = fresh.selected_project;
    }
    updateLogPolling();
  } catch (err) {
    view.error = err instanceof Error ? err.message : String(err);
  } finally {
    view.busy = false;
    render();
  }
}

async function requestPreview(action: string, payload: Record<string, unknown>): Promise<void> {
  if (view.busy) return;
  view.busy = true;
  view.error = "";
  render();
  try {
    view.pendingApproval = await rpc.previewMutation(action, payload);
  } catch (err) {
    view.error = err instanceof Error ? err.message : String(err);
  } finally {
    view.busy = false;
    render();
  }
}

async function confirmPending(): Promise<void> {
  const pending = view.pendingApproval;
  if (!pending || view.busy) return;
  view.busy = true;
  view.error = "";
  render();
  try {
    const res = await rpc.confirmMutation(
      pending.approval_id,
      pending.state_revision,
      pending.projects_json_sha256,
    );
    view.pendingApproval = null;
    if (pending.action === "triage_rough_note" && res.triage && typeof res.triage === "object") {
      const t = res.triage as Record<string, unknown>;
      view.triageOutput =
        `Project: ${String(t.suggested_slug || "(unmatched)")} • ` +
        `Model used: ${String(Boolean(t.used_model))}\n${String(t.summary || "")}`;
    }
    view.notice = `Applied: ${pending.summary}`;
    view.busy = false;
    await refreshState(true);
    return;
  } catch (err) {
    view.pendingApproval = null;
    view.error = err instanceof Error ? err.message : String(err);
  } finally {
    view.busy = false;
    render();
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
        render();
      }
    } catch {
      // Ignore transient poll glitches while job runs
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
  view.activeTab = tab;
  updateLogPolling();
  render();
  try {
    await rpc.saveUiPrefs(tab, view.selectedProject);
  } catch {
    // Best-effort preference persistence
  }
}

async function runSyncNow(): Promise<void> {
  if (view.busy) return;
  view.busy = true;
  view.error = "";
  view.notice = "Polling Hub...";
  render();
  try {
    const res = await rpc.syncNow(view.selectedProject);
    const landed = Number(res.landed ?? 0);
    const idle304 = Number(res.not_modified_304 ?? 0);
    const delegated = Number(res.skipped_delegated ?? 0);
    view.notice =
      res.status === "locked"
        ? String(res.message ?? "Sync already in progress.")
        : `Sync complete: ${landed} landed, ${idle304} idle (304), ${delegated} delegated.`;
    view.busy = false;
    await refreshState(true);
    return;
  } catch (err) {
    view.error = err instanceof Error ? err.message : String(err);
  } finally {
    view.busy = false;
    render();
  }
}

async function openJobLog(jobId: string): Promise<void> {
  view.jobLogId = jobId;
  view.jobLogOffset = 0;
  try {
    const res = await rpc.tailJobLog(jobId, 0);
    view.jobLogOffset = res.next_offset;
    view.jobLogText = res.exists ? res.chunk || "(empty log)" : `No log found for '${jobId}'.`;
    await switchTab("builds");
  } catch (err) {
    setStatus("", err instanceof Error ? err.message : String(err));
  }
}

function renderProjectsTab(data: DashboardState): HTMLElement {
  const list = el("div", { className: "card-list" });
  if (!data.projects.length) {
    list.appendChild(
      el("div", {
        className: "card",
        children: [
          el("div", { className: "card-title", text: "No registered projects yet" }),
          el("div", {
            className: "muted",
            text: "Run `ecosystem-init` or `ecosystem-init --register-only` in a project workspace, then click Refresh.",
          }),
        ],
      }),
    );
    return list;
  }

  for (const p of data.projects) {
    list.appendChild(renderProjectCard(p));
  }
  return list;
}

function renderProjectCard(p: ProjectInfo): HTMLElement {
  const modeSelect = el("select", {
    attrs: { "aria-label": `Execution mode for ${p.slug}` },
    children: [
      el("option", { text: "Review first (Mode 2)", attrs: { value: "review" } }),
      el("option", { text: "Auto-build branch (Mode 3)", attrs: { value: "auto_branch" } }),
    ],
  }) as HTMLSelectElement;
  modeSelect.value = p.execution_mode;
  modeSelect.disabled = view.busy;
  modeSelect.addEventListener("change", () => {
    const nextMode = modeSelect.value as ExecutionMode;
    if (nextMode !== p.execution_mode) {
      void requestPreview("set_project_mode", {
        project_slug: p.slug,
        execution_mode: nextMode,
      });
    }
  });

  const badges = el("div", {
    className: "row",
    children: [
      badge(p.tag || "NO-TAG", "neutral"),
      badge(p.handoff_mode, "neutral"),
      badge(
        `${p.pending_notes_count} approved / ${p.total_notes_count} notes`,
        p.pending_notes_count > 0 ? "warn" : "success",
      ),
      p.quarantined_count > 0 ? badge(`${p.quarantined_count} quarantined`, "danger") : null,
      badge(p.obsidian_enabled ? "Obsidian" : "Plain .handoff", "neutral"),
    ],
  });

  const actions = el("div", {
    className: "row",
    children: [
      modeSelect,
      el("button", {
        className: "btn",
        text: "Research",
        onClick: () => {
          view.selectedProject = p.slug;
          void switchTab("research");
        },
      }),
      p.quarantined_count > 0
        ? el("button", {
            className: "btn btn-danger",
            text: "Reset & Retry",
            onClick: () => {
              void requestPreview("reset_quarantine", { project_slug: p.slug });
            },
          })
        : null,
    ],
  });

  return el("div", {
    className: "card",
    children: [
      el("div", {
        className: "card-head",
        children: [
          el("div", { className: "card-title", text: `${p.project} (${p.slug})` }),
          badges,
        ],
      }),
      el("div", {
        className: "muted",
        text: `${p.repo || "No local repo"} • Hub: ${p.hub_repo || "local/Drive"}`,
      }),
      actions,
    ],
  });
}

function renderInboxTab(data: DashboardState): HTMLElement {
  const wrap = el("div", { className: "card-list" });
  const caps = app.getHostCapabilities();
  const canSendMessage = Boolean(caps?.message);

  if (data.quarantined.length > 0) {
    for (const q of data.quarantined) {
      wrap.appendChild(
        el("div", {
          className: "card",
          children: [
            el("div", {
              className: "card-head",
              children: [
                el("div", {
                  className: "card-title",
                  text: `Quarantined: ${q.project_slug} (${q.strikes} strikes)`,
                }),
                badge("QUARANTINED", "danger"),
              ],
            }),
            el("div", { className: "muted", text: q.last_error || "Repeated failure" }),
            el("div", {
              className: "row",
              children: [
                el("button", {
                  className: "btn btn-danger",
                  text: "Reset & Retry",
                  onClick: () => {
                    void requestPreview("reset_quarantine", {
                      project_slug: q.project_slug,
                      plan_sha256: q.plan_sha256,
                    });
                  },
                }),
              ],
            }),
          ],
        }),
      );
    }
  }

  // Rough-note triage box (0 tokens when helper=off; uses configured helper when enabled)
  const roughInput = el("textarea", {
    attrs: { placeholder: "Drop a rough unstructured note to classify its target project..." },
  }) as HTMLTextAreaElement;
  roughInput.value = view.roughNoteInput;
  roughInput.addEventListener("input", () => {
    view.roughNoteInput = roughInput.value;
  });
  wrap.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "card-head",
          children: [
            el("div", { className: "card-title", text: "Rough Note Triage" }),
            badge(data.small_helper.mode === "off" ? "Deterministic (0 tok)" : data.small_helper.provider, "neutral"),
          ],
        }),
        roughInput,
        el("div", {
          className: "row",
          children: [
            el("button", {
              className: "btn",
              text: "Triage Note",
              onClick: () => {
                if (!roughInput.value.trim()) return;
                void requestPreview("triage_rough_note", { text: roughInput.value.trim() });
              },
            }),
          ],
        }),
        view.triageOutput ? el("pre", { className: "pre-box", text: view.triageOutput }) : null,
      ],
    }),
  );

  if (!data.inbox_notes.length) {
    wrap.appendChild(
      el("div", {
        className: "card",
        children: [
          el("div", { className: "card-title", text: "No local handoff notes found" }),
          el("div", {
            className: "muted",
            text: "Click Sync Now to pull newly approved plans from your private Hub.",
          }),
        ],
      }),
    );
    return wrap;
  }

  for (const n of data.inbox_notes) {
    const tone =
      n.status === "approved" ? "warn" : n.status === "implemented" ? "success" : "neutral";
    const rowBtns = el("div", {
      className: "row",
      children: [
        el("button", {
          className: "btn",
          text: "Open Plan File",
          onClick: async () => {
            const ok = await rpc.openFileInAuxPane(n.file_uri);
            if (!ok) {
              setStatus(`Plan path: ${n.path}`);
            }
          },
        }),
        canSendMessage
          ? el("button", {
              className: "btn",
              text: "Open in New Chat",
              onClick: async () => {
                const ok = await rpc.openPlanInNewChat(n.project_slug, n.filename, n.path);
                setStatus(
                  ok
                    ? `Opened read-only review chat for ${n.filename}.`
                    : "Host declined new chat request.",
                );
              },
            })
          : null,
        n.status === "approved"
          ? el("button", {
              className: "btn btn-primary",
              text: "Approve & Build (Draft PR)",
              onClick: () => {
                void requestPreview("approve_and_build", {
                  project_slug: n.project_slug,
                  plan_path: n.path,
                  push_and_pr: true,
                });
              },
            })
          : null,
      ],
    });

    wrap.appendChild(
      el("div", {
        className: "card",
        children: [
          el("div", {
            className: "card-head",
            children: [
              el("div", { className: "card-title", text: n.filename }),
              el("div", {
                className: "row",
                children: [badge(n.project_slug, "neutral"), badge(n.status, tone)],
              }),
            ],
          }),
          el("div", {
            className: "muted",
            text: `${n.title} • handler=${n.handler} • ${n.updated || "no date"}`,
          }),
          rowBtns,
        ],
      }),
    );
  }
  return wrap;
}

function renderResearchTab(data: DashboardState): HTMLElement {
  const wrap = el("div", { className: "card-list" });
  const slugOptions = data.projects.map((p) =>
    el("option", { text: `${p.project} (${p.slug})`, attrs: { value: p.slug } }),
  );
  const projSelect = el("select", {
    attrs: { "aria-label": "Project for research prompt" },
    children: slugOptions.length
      ? slugOptions
      : [el("option", { text: "No registered project", attrs: { value: "" } })],
  }) as HTMLSelectElement;
  if (view.selectedProject && data.projects.some((p) => p.slug === view.selectedProject)) {
    projSelect.value = view.selectedProject;
  } else if (data.projects[0]) {
    projSelect.value = data.projects[0].slug;
    view.selectedProject = data.projects[0].slug;
  }
  projSelect.addEventListener("change", () => {
    view.selectedProject = projSelect.value;
  });

  const goalInput = el("textarea", {
    attrs: { placeholder: "Describe the feature, bug, or architecture goal..." },
  }) as HTMLTextAreaElement;
  goalInput.value = view.detourGoal;
  goalInput.addEventListener("input", () => {
    view.detourGoal = goalInput.value;
  });

  const genCard = el("div", {
    className: "card",
    children: [
      el("div", {
        className: "card-head",
        children: [
          el("div", { className: "card-title", text: "Research & Plan Intake (Track A & Track B)" }),
          badge(
            `Track A: ${data.deep_research.daily_count}/${data.deep_research.daily_job_cap} today`,
            data.deep_research.enabled ? "success" : "neutral",
          ),
        ],
      }),
      el("div", { className: "muted", text: data.deep_research.milestone_note }),
      el("div", { className: "field", children: [el("label", { text: "Project" }), projSelect] }),
      el("div", { className: "field", children: [el("label", { text: "Goal" }), goalInput] }),
      el("div", {
        className: "row",
        children: [
          el("button", {
            className: "btn btn-primary",
            text: "Generate Track B Prompt (0 tok)",
            attrs: data.projects.length ? {} : { disabled: "true" },
            onClick: async () => {
              const targetSlug = projSelect.value;
              if (!targetSlug) return;
              try {
                const res = await rpc.generateDetourPrompt(targetSlug, goalInput.value);
                view.detourOutput = res.prompt;
                setStatus(`Generated Track B prompt for ${res.project_slug}.`);
              } catch (err) {
                setStatus("", err instanceof Error ? err.message : String(err));
              }
            },
          }),
          el("button", {
            className: "btn",
            text: "Launch Track A Deep Research",
            attrs: data.projects.length ? {} : { disabled: "true" },
            onClick: () => {
              const targetSlug = projSelect.value;
              if (!targetSlug || !goalInput.value.trim()) return;
              void requestPreview("start_deep_research", {
                project_slug: targetSlug,
                goal: goalInput.value.trim(),
              });
            },
          }),
          view.detourOutput
            ? el("button", {
                className: "btn",
                text: "Copy Prompt",
                onClick: async () => {
                  try {
                    await navigator.clipboard.writeText(view.detourOutput);
                    setStatus("Copied Track B prompt to clipboard.");
                  } catch {
                    setStatus("Copy blocked by frame; select text from the box below.");
                  }
                },
              })
            : null,
        ],
      }),
      view.detourOutput ? el("pre", { className: "pre-box", text: view.detourOutput }) : null,
    ],
  });
  wrap.appendChild(genCard);

  if (data.research_jobs.length > 0) {
    for (const rj of data.research_jobs) {
      const active = rj.status === "queued" || rj.status === "in_progress";
      wrap.appendChild(
        el("div", {
          className: "card",
          children: [
            el("div", {
              className: "card-head",
              children: [
                el("div", { className: "card-title", text: `${rj.job_id} (${rj.project_slug})` }),
                badge(
                  rj.status,
                  rj.status === "completed" ? "success" : active ? "warn" : "danger",
                ),
              ],
            }),
            el("div", { className: "muted", text: rj.goal }),
            rj.error ? el("div", { className: "muted", text: `Error: ${rj.error}` }) : null,
            el("div", {
              className: "row",
              children: [
                active
                  ? el("button", {
                      className: "btn btn-primary",
                      text: "Poll Status",
                      onClick: () => void requestPreview("poll_deep_research", { job_id: rj.job_id }),
                    })
                  : null,
                active
                  ? el("button", {
                      className: "btn btn-danger",
                      text: "Cancel",
                      onClick: () => void requestPreview("cancel_deep_research", { job_id: rj.job_id }),
                    })
                  : null,
                rj.status === "completed"
                  ? el("button", {
                      className: "btn",
                      text: "View Report",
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
  return wrap;
}

function renderBuildsTab(data: DashboardState): HTMLElement {
  const wrap = el("div", { className: "card-list" });
  wrap.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "card-head",
          children: [
            el("div", { className: "card-title", text: "Mode 3 Isolated Worktree & Draft PRs" }),
            badge("Ready", "success"),
          ],
        }),
        el("div", { className: "muted", text: data.mode3_status.milestone_note }),
        el("div", {
          className: "row",
          children: [
            el("button", {
              className: "btn btn-primary",
              text: "Refresh Merged PRs -> Snapshot",
              onClick: () => void requestPreview("refresh_merged_snapshot", {}),
            }),
          ],
        }),
      ],
    }),
  );

  for (const b of data.builds) {
    const tone =
      b.status === "merged" || b.status === "draft_pr_open"
        ? "success"
        : b.status === "running"
          ? "warn"
          : "danger";
    wrap.appendChild(
      el("div", {
        className: "card",
        children: [
          el("div", {
            className: "card-head",
            children: [
              el("div", { className: "card-title", text: `${b.job_id} (${b.project_slug})` }),
              badge(b.status, tone),
            ],
          }),
          el("div", {
            className: "muted",
            text: `branch=${b.branch} • runner=${b.runner_profile}${b.pr_number ? ` • PR #${b.pr_number}` : ""}${b.merge_commit ? ` • merged ${b.merge_commit}` : ""}`,
          }),
          b.error ? el("div", { className: "muted", text: `Error: ${b.error}` }) : null,
          el("div", {
            className: "row",
            children: [
              el("button", {
                className: "btn",
                text: "Tail Log",
                onClick: () => void openJobLog(b.job_id),
              }),
            ],
          }),
        ],
      }),
    );
  }

  const jobInput = el("input", {
    attrs: { type: "text", placeholder: "job-id (optional log tail)" },
  }) as HTMLInputElement;
  jobInput.value = view.jobLogId;
  jobInput.addEventListener("input", () => {
    view.jobLogId = jobInput.value.trim();
  });

  wrap.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", { className: "card-title", text: "Bounded Job Log Tail (<= 32 KiB/slice)" }),
        el("div", {
          className: "row",
          children: [
            jobInput,
            el("button", {
              className: "btn",
              text: "Tail Log",
              onClick: async () => {
                if (!view.jobLogId) return;
                await openJobLog(view.jobLogId);
              },
            }),
          ],
        }),
        view.jobLogText ? el("pre", { className: "pre-box", text: view.jobLogText }) : null,
      ],
    }),
  );
  return wrap;
}

function renderSettingsTab(data: DashboardState): HTMLElement {
  const wrap = el("div", { className: "card-list" });

  const intervalSelect = el("select", {
    attrs: { "aria-label": "Polling cadence" },
    children: [
      el("option", { text: "Every 1 min (default)", attrs: { value: "1m" } }),
      el("option", { text: "Every 5 min", attrs: { value: "5m" } }),
      el("option", { text: "Every 15 min", attrs: { value: "15m" } }),
      el("option", { text: "Manual only", attrs: { value: "manual" } }),
    ],
  }) as HTMLSelectElement;
  intervalSelect.value = data.poll_interval;
  intervalSelect.addEventListener("change", () => {
    const next = intervalSelect.value as PollInterval;
    if (next !== data.poll_interval) {
      void requestPreview("set_poll_interval", { interval: next });
    }
  });

  wrap.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "card-head",
          children: [
            el("div", { className: "card-title", text: "Polling Cadence & State Integrity" }),
            badge(`rev ${data.state_revision}`, "neutral"),
          ],
        }),
        el("div", { className: "field", children: [el("label", { text: "Hub Poll Interval (auto-syncs installed hub-watcher sidecar)" }), intervalSelect] }),
        el("div", {
          className: "muted",
          text: `Shared state: ${data.state_dir} • Registry SHA256: ${data.projects_json_sha256.slice(0, 12)}`,
        }),
      ],
    }),
  );

  const helper = data.small_helper;
  const helperMode = el("select", {
    children: [
      el("option", { text: "Off (0 tokens)", attrs: { value: "off" } }),
      el("option", { text: "Triage & Preview", attrs: { value: "triage_preview" } }),
    ],
  }) as HTMLSelectElement;
  helperMode.value = helper.mode;

  const helperProvider = el("select", {
    children: [
      el("option", { text: "OpenAI-Compatible (OpenRouter/Ollama/llama.cpp)", attrs: { value: "openai_compatible" } }),
      el("option", { text: "Cloud Fast Tier", attrs: { value: "cloud_fast_tier" } }),
    ],
  }) as HTMLSelectElement;
  helperProvider.value = helper.provider;

  const endpointInput = el("input", {
    attrs: { type: "text", placeholder: "https://openrouter.ai/api/v1 or http://127.0.0.1:11434/v1" },
  }) as HTMLInputElement;
  endpointInput.value = helper.endpoint;

  const modelInput = el("input", {
    attrs: { type: "text", placeholder: "model-id (e.g. openrouter/... or local model)" },
  }) as HTMLInputElement;
  modelInput.value = helper.model_id;

  const envInput = el("input", {
    attrs: { type: "text", placeholder: "ENV_VAR_NAME ONLY (e.g. ECOSYSTEM_HELPER_KEY)" },
  }) as HTMLInputElement;
  envInput.value = helper.credential_env;

  wrap.appendChild(
    el("div", {
      className: "card",
      children: [
        el("div", {
          className: "card-head",
          children: [
            el("div", { className: "card-title", text: "Optional Pluggable Small Helper (Env-Var Auth Only)" }),
            badge(
              helper.mode === "off"
                ? "Off (0 tokens)"
                : helper.credential_present
                  ? `${helper.provider} (key set)`
                  : `${helper.provider} (keyless/unset)`,
              helper.mode === "off" ? "neutral" : helper.credential_present ? "success" : "warn",
            ),
          ],
        }),
        el("div", { className: "field", children: [el("label", { text: "Helper Mode" }), helperMode] }),
        el("div", { className: "field", children: [el("label", { text: "Provider" }), helperProvider] }),
        el("div", { className: "field", children: [el("label", { text: "Endpoint URL" }), endpointInput] }),
        el("div", { className: "field", children: [el("label", { text: "Model ID" }), modelInput] }),
        el("div", { className: "field", children: [el("label", { text: "API Key Env Var Name" }), envInput] }),
        el("div", {
          className: "row",
          children: [
            el("button", {
              className: "btn btn-primary",
              text: "Save Helper Settings",
              onClick: () => {
                void requestPreview("configure_helper", {
                  mode: helperMode.value,
                  provider: helperProvider.value,
                  endpoint: endpointInput.value.trim(),
                  model_id: modelInput.value.trim(),
                  credential_env: envInput.value.trim(),
                });
              },
            }),
          ],
        }),
      ],
    }),
  );

  return wrap;
}

function render(): void {
  clearEl(rootEl);
  const shell = el("div", { className: "shell" });

  const data = view.data;
  const metaText = data
    ? `${data.milestone} • poll ${data.poll_interval} • rev ${data.state_revision}`
    : "Connecting to google-ecosystem MCP...";

  shell.appendChild(
    el("div", {
      className: "topbar",
      children: [
        el("div", {
          className: "title-wrap",
          children: [
            el("h1", { className: "title", text: "Google Ecosystem" }),
            el("div", { className: "meta-line", text: metaText }),
          ],
        }),
        el("div", {
          className: "toolbar-actions",
          children: [
            el("button", {
              className: "btn btn-primary",
              text: view.busy ? "Working..." : "Sync Now",
              attrs: view.busy ? { disabled: "true" } : {},
              onClick: () => void runSyncNow(),
            }),
            el("button", {
              className: "btn",
              text: "Refresh",
              attrs: view.busy ? { disabled: "true" } : {},
              onClick: () => void refreshState(false),
            }),
          ],
        }),
      ],
    }),
  );

  const tabDefs: Array<{ id: TabId; label: string }> = [
    { id: "projects", label: `Projects (${data?.projects.length ?? 0})` },
    { id: "inbox", label: `Inbox (${data?.inbox_notes.length ?? 0})` },
    { id: "research", label: `Research (${data?.research_jobs?.length ?? 0})` },
    { id: "builds", label: `Builds & PRs (${data?.builds?.length ?? 0})` },
    { id: "settings", label: "Settings" },
  ];

  const tabsRow = el("div", { className: "tabs" });
  for (const t of tabDefs) {
    tabsRow.appendChild(
      el("button", {
        className: view.activeTab === t.id ? "tab-btn active" : "tab-btn",
        text: t.label,
        onClick: () => void switchTab(t.id),
      }),
    );
  }
  shell.appendChild(tabsRow);

  if (view.error) {
    shell.appendChild(
      el("div", {
        className: "banner banner-danger",
        children: [el("div", { text: view.error })],
      }),
    );
  } else if (view.notice) {
    shell.appendChild(
      el("div", {
        className: "banner",
        children: [el("div", { text: view.notice })],
      }),
    );
  }

  if (view.pendingApproval) {
    const p = view.pendingApproval;
    shell.appendChild(
      el("div", {
        className: "banner",
        children: [
          el("div", { className: "card-title", text: `Confirm action: ${p.summary}` }),
          el("div", {
            className: "muted",
            text: `CAS rev=${p.state_revision} • expires ${p.expires_at}`,
          }),
          el("div", {
            className: "drawer-actions",
            children: [
              el("button", {
                className: "btn btn-primary",
                text: "Confirm & Apply",
                onClick: () => void confirmPending(),
              }),
              el("button", {
                className: "btn",
                text: "Cancel",
                onClick: () => {
                  view.pendingApproval = null;
                  render();
                },
              }),
            ],
          }),
        ],
      }),
    );
  }

  if (!data) {
    shell.appendChild(el("div", { className: "card", text: "Loading dashboard state..." }));
  } else if (view.activeTab === "projects") {
    shell.appendChild(renderProjectsTab(data));
  } else if (view.activeTab === "inbox") {
    shell.appendChild(renderInboxTab(data));
  } else if (view.activeTab === "research") {
    shell.appendChild(renderResearchTab(data));
  } else if (view.activeTab === "builds") {
    shell.appendChild(renderBuildsTab(data));
  } else {
    shell.appendChild(renderSettingsTab(data));
  }

  rootEl.appendChild(shell);
}

// Register all handlers BEFORE calling app.connect() so zero initial messages are missed.
app.ontoolinput = ({ arguments: args }) => {
  if (args && typeof args.project_slug === "string") {
    view.selectedProject = args.project_slug;
  }
  render();
};

app.ontoolresult = (result) => {
  const payload = result?.structuredContent as DashboardState | undefined;
  if (payload && Array.isArray(payload.projects)) {
    initializedFromResult = true;
    view.data = payload;
    view.activeTab = payload.active_tab || view.activeTab;
    view.selectedProject = payload.selected_project || view.selectedProject;
    updateLogPolling();
    render();
  }
};

app.ontoolcancelled = () => {
  view.busy = false;
  view.notice = "Tool call cancelled.";
  render();
};

app.onhostcontextchanged = (ctx) => {
  applyThemeContext(ctx);
};

async function boot(): Promise<void> {
  render();
  try {
    await app.connect();
    applyThemeContext(app.getHostContext());
    if (!initializedFromResult) {
      await refreshState(true);
    }
  } catch (err) {
    view.error = err instanceof Error ? err.message : String(err);
    render();
  }
}

void boot();
