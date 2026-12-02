import type { startPipelineRun } from "../api";
import type { ConfirmQuestion } from "../feedback/ask";
import type {
  PipelineConfigResponse,
  PipelineJobSnapshot,
} from "../types/pipeline";
import { jobErrorText, TRANSCRIPT_REFINE_REQUIRED_CODE } from "./apiError";
import { getByPath, setByPath } from "./configPath";

export const TIGHTEN_INTENSITY_PATH = "tighten.intensity";
const TIGHTEN_ANALYZE_STEP = "analyze_fillers_pauses";

type RunOptions = NonNullable<Parameters<typeof startPipelineRun>[1]>;

function intensityField(cfg: PipelineConfigResponse | null) {
  return cfg?.params?.find((p) => p.path === TIGHTEN_INTENSITY_PATH);
}

/** Working-set value, else the catalog default, else null. */
export function currentTightenIntensity(
  cfg: PipelineConfigResponse | null,
): string | null {
  if (!cfg) return null;
  const value = getByPath(cfg.config, TIGHTEN_INTENSITY_PATH);
  if (typeof value === "string" && value) return value;
  const fallback = intensityField(cfg)?.default;
  return typeof fallback === "string" ? fallback : null;
}

/**
 * Run only analyze_fillers_pauses with this intensity. `tighten.enabled` is forced
 * on for this run only (use_working_set=false) so a later full pipeline run still
 * skips auto-tighten.
 */
export function tightenProposeRunOptions(
  cfg: PipelineConfigResponse,
  intensity: string,
): RunOptions {
  const withIntensity = setByPath(
    cfg.config,
    TIGHTEN_INTENSITY_PATH,
    intensity,
  );
  return {
    onlyStep: TIGHTEN_ANALYZE_STEP,
    config: setByPath(withIntensity, "tighten.enabled", true),
    unattended: cfg.unattended,
    useWorkingSet: false,
  };
}

/** The question before Find more replaces the undecided suggestions; null when there are none to lose. */
export function findHitsConfirm(
  pendingCount: number,
): Omit<ConfirmQuestion, "kind"> | null {
  if (pendingCount <= 0) return null;
  const hits =
    pendingCount === 1
      ? "the 1 pending hit"
      : `the ${pendingCount} pending hits`;
  return {
    title: "Find more again?",
    message: `Tighten analysis runs again and replaces ${hits} in this list, including ones you nudged.`,
    keepLabel: "Keep suggestions",
    actionLabel: "Find more",
    danger: true,
  };
}

/** Error of the Find more job this view started, once that job fails. */
export function findHitsRunError(
  jobId: string | null,
  job: PipelineJobSnapshot | null,
  fallback = "Finding more suggestions failed.",
): string | null {
  if (!jobId || job?.id !== jobId || job.status !== "error") return null;
  return jobErrorText(job) || fallback;
}

export function findHitsRunGated(
  jobId: string | null,
  job: PipelineJobSnapshot | null,
): boolean {
  return (
    !!jobId &&
    job?.id === jobId &&
    job.status === "error" &&
    job.error_code === TRANSCRIPT_REFINE_REQUIRED_CODE
  );
}
