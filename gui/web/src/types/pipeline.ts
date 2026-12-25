import type { ExportPresetCatalogueResponse } from "./api.generated";

export type LoudnessId = "podcast" | "broadcast" | "streaming";

export type PartExportRange = {
  readonly start: number;
  readonly end: number;
  readonly name?: string;
};

/**
 * How many results a step took from the cache and how many it made new.
 * The engine does not report this yet; Prepare shows "1 new · 3 reused" and
 * the run's reuse line only for steps that carry it.
 */
export interface PipelineStepReuse {
  reused: number;
  recomputed: number;
}

export interface PipelineStepTiming {
  name: string;
  status: string;
  elapsed_sec: number;
  error: string | null;
  summary?: string | null;
  /** Left out (or null) when the step does not report reuse. */
  reuse?: PipelineStepReuse | null;
}

export interface PipelineStepProgress {
  step: string;
  unit: "tracks" | "seconds" | "items" | (string & {});
  current: number;
  total: number;
  fraction: number;
  eta_sec: number | null;
}

export interface PipelineJobSnapshot {
  id: string;
  retry_of?: string;
  /** A copy Studio started by itself; a person's action stops it. */
  automatic?: boolean;
  item_id?: string;
  /** An assistant asked for this run; Prepare never retries it (#3125). */
  agent_run?: boolean;
  project_path: string;
  from_step: string | null;
  only_step: string | null;
  kind?:
    | "pipeline"
    | "render_preview"
    | "storage_release"
    | "storage_restore"
    | "storage_sync"
    | "bounce"
    | "export"
    | "analyze"
    | "split_speakers"
    | "debleed"
    | "agent"
    | (string & {});
  label?: string | null;
  tool_id?: string | null;
  result?: { paths?: string[]; [key: string]: unknown } | null;
  status: "queued" | "running" | "ok" | "error" | "cancelled" | (string & {});
  current: number | null;
  total: number | null;
  message: string | null;
  error: string | null;
  error_code?: string | null;
  error_model?: Record<string, unknown> | null;
  elapsed_sec: number;
  last_progress_at?: number | null;
  unattended?: boolean;
  skip_steps?: string[];
  steps: PipelineStepTiming[];
  step_progress?: PipelineStepProgress;
}

export interface PipelineStatusResponse {
  running: boolean;
  job: PipelineJobSnapshot | null;
  jobs?: PipelineJobSnapshot[];
  running_count?: number;
  waiting_for_setup?: boolean;
}

export interface PipelineEvent {
  type: "status" | "progress" | "done" | (string & {});
  kind?: string;
  task_id?: string;
  label?: string;
  current?: number | null;
  total?: number | null;
  elapsed_sec?: number;
  message?: string | null;
  job?: PipelineJobSnapshot;
}

export interface ProjectMeta {
  path: string;
  mtime_ns: number;
  size: number;
  server_seq?: number;
}

export type PipelineStepKind = "tooling" | "gate" | "heuristic";

export interface PipelineStepMeta {
  id: string;
  index: number;
  group: string;
  title: string;
  summary: string;
  kind: PipelineStepKind;
  depends_on: string[];
  requires_components: string[];
  param_sections: string[];
  enabled_by_default: boolean;
}

export interface PipelineParamField {
  path: string;
  label: string;
  description: string;
  type:
    | "number"
    | "integer"
    | "boolean"
    | "string"
    | "enum"
    | "object"
    | (string & {});
  default?: unknown;
  minimum?: number;
  maximum?: number;
  unit?: string;
  enum?: string[];
  group: "common" | "advanced" | (string & {});
  section: string;
  affects: string[];
}

/** `unsupported`: this device can never have it (no audio tools on a phone); the row's `hint` says so and no download is offered. */
export type ModelInstallState =
  "installed" | "missing" | "update_needed" | "unsupported";

/** One component's readiness, as GET /api/pipeline/config lists it; the bootstrap `ModelStatus` is the same record. */
export interface PipelineComponentStatus {
  state: ModelInstallState;
  tier?: "required" | "recommended";
  label?: string;
  size?: string;
  model?: string;
  path?: string;
  hint?: string;
  bootstrap?: string;
}

export interface PipelineConfigResponse {
  defaults: Record<string, unknown>;
  config: Record<string, unknown>;
  enabled_steps: string[];
  unattended: boolean;
  steps: PipelineStepMeta[];
  params: PipelineParamField[];
  components: Record<string, PipelineComponentStatus>;
  step_names: string[];
  export_presets: ExportPresetCatalogueResponse;
}
