export type TabId = "projects" | "inbox" | "research" | "builds" | "settings";
export type ExecutionMode = "review" | "auto_branch";
export type PollInterval = "1m" | "5m" | "15m" | "manual";

export type IconName =
  | "sync"
  | "refresh"
  | "projects"
  | "inbox"
  | "research"
  | "builds"
  | "settings"
  | "check"
  | "warn"
  | "alert"
  | "file"
  | "chat"
  | "copy"
  | "terminal"
  | "chevron"
  | "close"
  | "spark";

export type BadgeTone = "neutral" | "success" | "warn" | "danger" | "accent";
export type ToastTone = "info" | "success" | "error";

export interface ToastItem {
  id: number;
  tone: ToastTone;
  text: string;
}

export interface HelperDraftState {
  mode: "off" | "triage_preview";
  provider: "openai_compatible" | "cloud_fast_tier";
  endpoint: string;
  model_id: string;
  credential_env: string;
  dirty: boolean;
}

export type MemoryRouterMode = "off" | "embedding_only" | "decision_and_embedding";
export type EmbeddingProvider = "gemini" | "openai_compatible";

export interface MemoryRouterSummary {
  mode: MemoryRouterMode;
  embedding_provider: EmbeddingProvider;
  embedding_model: string;
  embedding_dim: number;
  embedding_endpoint: string;
  decision_model: string;
  credential_env: string;
  credential_present: boolean;
  indexed_docs: number;
  embedded_docs: number;
  indexed_at: string | null;
}

export interface MemoryRouterDraftState {
  mode: MemoryRouterMode;
  embedding_provider: EmbeddingProvider;
  embedding_model: string;
  embedding_dim: number;
  embedding_endpoint: string;
  decision_model: string;
  credential_env: string;
  dirty: boolean;
}

export interface MemoryHit {
  project_slug: string;
  kind: string;
  title: string;
  filename: string;
  path: string;
  score: number;
  snippet: string;
}

export interface DecisionOutcome {
  used_decision_model: boolean;
  suggested_slug: string;
  project_confidence: number;
  is_duplicate: boolean;
  duplicate_prob: number;
  needs_research: boolean;
  research_prob: number;
  risk_score: number;
  recommended_route: string;
  decision_error?: string;
}

export interface ProjectInfo {
  slug: string;
  project: string;
  tag: string;
  repo: string;
  handoff_mode: string;
  hub_repo: string;
  obsidian_enabled: boolean;
  notebook_id: string;
  execution_mode: ExecutionMode;
  pending_notes_count: number;
  total_notes_count: number;
  quarantined_count: number;
}

export interface InboxNote {
  project_slug: string;
  filename: string;
  path: string;
  file_uri: string;
  title: string;
  status: string;
  updated: string;
  handler: string;
  bytes: number;
  mtime: number;
}

export interface QuarantinedItem {
  project_slug: string;
  plan_sha256: string;
  strikes: number;
  status: string;
  last_error: string | null;
  updated_at: string;
}

export interface HelperSummary {
  mode: "off" | "triage_preview";
  provider: "openai_compatible" | "cloud_fast_tier";
  endpoint: string;
  model_id: string;
  credential_env: string;
  credential_present: boolean;
  max_output_tokens: number;
  timeout_seconds: number;
}

export interface ResearchJob {
  job_id: string;
  interaction_id: string;
  project_slug: string;
  project: string;
  goal: string;
  status: string;
  created_at: string;
  updated_at: string;
  poll_count: number;
  next_poll_seconds: number;
  error: string | null;
}

export interface BuildJob {
  job_id: string;
  project_slug: string;
  branch: string;
  runner_profile: string;
  status: string;
  pr_number: number | null;
  pr_url: string | null;
  merge_commit: string | null;
  quarantine_patch: string | null;
  created_at: string;
  updated_at: string;
  error: string | null;
}

export interface DashboardState {
  generated_at: string;
  milestone: string;
  state_dir: string;
  registry_path: string;
  state_revision: number;
  projects_json_sha256: string;
  poll_interval: PollInterval;
  selected_project: string;
  active_tab: TabId;
  projects: ProjectInfo[];
  inbox_notes: InboxNote[];
  quarantined: QuarantinedItem[];
  poll_status: {
    interval: PollInterval;
    last_event_ts: string | null;
    total_events: number;
  };
  small_helper: HelperSummary;
  memory_router?: MemoryRouterSummary;
  deep_research: {
    enabled: boolean;
    daily_count: number;
    milestone_note: string;
    credential_env: string;
    daily_job_cap: number;
  };
  research_jobs: ResearchJob[];
  mode3_status: {
    worktree_runner_ready: boolean;
    milestone_note: string;
  };
  builds: BuildJob[];
  jobs: Array<{ job_id: string; status: string; project_slug: string }>;
}

export interface MutationPreview {
  approval_id: string;
  action: string;
  summary: string;
  state_revision: number;
  projects_json_sha256: string;
  expires_at: string;
}

export interface DetourPromptResult {
  project_slug: string;
  project: string;
  handoff_mode: string;
  hub_repo: string;
  notebook_id: string | null;
  notebook_search_prompt?: string;
  prompt: string;
  memory_hits?: MemoryHit[];
  used_embeddings?: boolean;
  decision?: DecisionOutcome;
}
