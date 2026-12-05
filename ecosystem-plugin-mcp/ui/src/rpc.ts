import { App } from "@modelcontextprotocol/ext-apps";
import type { CallToolResult } from "@modelcontextprotocol/sdk/types.js";
import type {
  DashboardState,
  DetourPromptResult,
  MutationPreview,
  TabId,
} from "./types";

const AuxPaneResponseSchema = {
  "~standard": {
    version: 1 as const,
    vendor: "google-ecosystem",
    validate: (value: unknown) => ({
      value: (typeof value === "object" && value !== null ? value : {}) as { isError?: boolean },
    }),
  },
};

function extractToolPayload<T>(result: CallToolResult, fallbackMsg: string): T {
  if (result.isError) {
    const first = result.content?.find((c) => c.type === "text");
    const msg = first && "text" in first ? String(first.text) : fallbackMsg;
    throw new Error(msg || fallbackMsg);
  }
  if (result.structuredContent !== undefined && result.structuredContent !== null) {
    return result.structuredContent as T;
  }
  const textBlock = result.content?.find((c) => c.type === "text");
  if (textBlock && "text" in textBlock) {
    try {
      return JSON.parse(String(textBlock.text)) as T;
    } catch {
      throw new Error(String(textBlock.text));
    }
  }
  throw new Error(fallbackMsg);
}

export class PluginRpc {
  constructor(private readonly app: App) {}

  async getState(projectSlug = "", includeLogs = false): Promise<DashboardState> {
    const res = await this.app.callServerTool({
      name: "app_get_state",
      arguments: { project_slug: projectSlug, include_logs: includeLogs },
    });
    return extractToolPayload<DashboardState>(res, "Failed to load dashboard state");
  }

  async syncNow(projectSlug = ""): Promise<Record<string, unknown>> {
    const res = await this.app.callServerTool({
      name: "app_sync_now",
      arguments: { project_slug: projectSlug },
    });
    return extractToolPayload<Record<string, unknown>>(res, "Sync Now failed");
  }

  async previewMutation(
    action: string,
    payload: Record<string, unknown>,
  ): Promise<MutationPreview> {
    const res = await this.app.callServerTool({
      name: "app_preview_mutation",
      arguments: { action, payload },
    });
    return extractToolPayload<MutationPreview>(res, "Preview mutation failed");
  }

  async confirmMutation(
    approvalId: string,
    expectedRevision: number,
    expectedProjectsSha256: string,
  ): Promise<Record<string, unknown>> {
    const res = await this.app.callServerTool({
      name: "app_confirm_mutation",
      arguments: {
        approval_id: approvalId,
        expected_revision: expectedRevision,
        expected_projects_sha256: expectedProjectsSha256,
      },
    });
    return extractToolPayload<Record<string, unknown>>(res, "Confirm mutation failed");
  }

  async generateDetourPrompt(projectSlug: string, goal: string): Promise<DetourPromptResult> {
    const res = await this.app.callServerTool({
      name: "app_generate_detour_prompt",
      arguments: { project_slug: projectSlug, goal },
    });
    return extractToolPayload<DetourPromptResult>(res, "Failed to generate prompt");
  }

  async saveUiPrefs(activeTab: TabId, selectedProject: string): Promise<void> {
    await this.app.callServerTool({
      name: "app_save_ui_prefs",
      arguments: { active_tab: activeTab, selected_project: selectedProject },
    });
  }

  async tailJobLog(
    jobId: string,
    byteOffset = 0,
  ): Promise<{ chunk: string; next_offset: number; exists: boolean; eof: boolean }> {
    const res = await this.app.callServerTool({
      name: "app_tail_job_log",
      arguments: { job_id: jobId, byte_offset: byteOffset },
    });
    return extractToolPayload(res, "Failed to tail job log");
  }

  async openFileInAuxPane(fileUri: string): Promise<boolean> {
    try {
      const req = {
        method: "com.google.antigravity/toggle-aux-pane",
        params: { tabType: "fileView", uri: fileUri },
      } as unknown as Parameters<App["request"]>[0];
      const schema = AuxPaneResponseSchema as unknown as Parameters<App["request"]>[1];
      const res = await this.app.request(req, schema);
      return !(res as { isError?: boolean })?.isError;
    } catch {
      return false;
    }
  }

  async openPlanInNewChat(projectSlug: string, filename: string, filePath: string): Promise<boolean> {
    const caps = this.app.getHostCapabilities();
    if (!caps?.message) {
      return false;
    }
    const text =
      `Review handoff plan for ${projectSlug}: ${filename} (${filePath}). ` +
      "Read it with read_file only (do not run shell commands or edit files) and wait for approval.";
    const params = {
      role: "user",
      content: [{ type: "text", text }],
      _meta: { "com.google.antigravity/message": { target: "new" } },
    } as unknown as Parameters<App["sendMessage"]>[0];
    const res = await this.app.sendMessage(params);
    return !res.isError;
  }
}
