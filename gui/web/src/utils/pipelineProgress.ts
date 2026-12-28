import type { PipelineJobSnapshot } from "../types/pipeline";
import { agentRunCause } from "./agentRunCopy";
import {
  modelNeededOfJob,
  notDownloadedLine,
  TRANSCRIPT_REFINE_PLAIN,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "./apiError";
import { isAnalyzeJob, isPipelineKindJob } from "./pipeline";
import { plainError } from "./plainError";
import { stepActivity } from "./prepareRows";

/** True when the job has an honest determinate total (no fake %). */
export function hasDeterminateProgress(
  job: Pick<PipelineJobSnapshot, "current" | "total"> | null | undefined,
): boolean {
  return job?.total != null && job.total > 0 && job.current != null;
}

/** Percent 0–100 when determinate; otherwise null (hide the bar). */
export function pipelineProgressPercent(
  job: Pick<PipelineJobSnapshot, "current" | "total"> | null | undefined,
): number | null {
  if (!hasDeterminateProgress(job) || job == null) {
    return null;
  }
  return Math.min(100, Math.round((job.current! / job.total!) * 100));
}

/** Units companion like "1/2 steps", or "40%" for the unit "%"; omit when total is unknown. */
export function pipelineUnitsLabel(
  job: Pick<PipelineJobSnapshot, "current" | "total"> | null | undefined,
  unit = "steps",
): string | null {
  if (!hasDeterminateProgress(job) || job == null) {
    return null;
  }
  if (unit === "%") return `${pipelineProgressPercent(job)}%`;
  return `${job.current}/${job.total} ${unit}`;
}

/** Unit noun for a job's `current/total`: Analyze counts dialogue tracks, Split speakers embedded windows, Collect media megabytes, an auto-frame of all shots the shots, a camera import, a sync, a check of a camera file or a video export percent, everything else steps. */
export function pipelineUnitNoun(
  kind: PipelineJobSnapshot["kind"] | undefined,
): string {
  if (kind === "split_speakers") {
    return "windows";
  }
  if (kind === "video_collect") return "MB";
  if (kind === "video_frame") return "shots";
  if (
    kind === "video_sync" ||
    kind === "video_import" ||
    kind === "video_relink" ||
    kind === "video_export"
  ) {
    return "%";
  }
  return isAnalyzeJob({ kind }) ? "tracks" : "steps";
}

export function truncateHeadline(
  message: string | null | undefined,
  maxLen = 48,
): string | null {
  if (!message) {
    return null;
  }
  const trimmed = message.trim();
  if (trimmed.length <= maxLen) {
    return trimmed;
  }
  return `${trimmed.slice(0, Math.max(0, maxLen - 1))}…`;
}

/**
 * One sentence for a job's state: "Pipeline is running", "Activity failed".
 * The job's own message is not part of it; callers add it, filtered by
 * `plainError` for a failed job.
 */
export function pipelineStateSentence(
  job: Pick<PipelineJobSnapshot, "kind" | "status">,
): string {
  const subject = pipelineKindLabel(job.kind);
  switch (job.status) {
    case "ok":
      return `${subject} finished`;
    case "error":
      return `${subject} failed`;
    case "cancelled":
      return `${subject} was cancelled`;
    case "queued":
      return `${subject} is waiting`;
    default:
      return `${subject} is running`;
  }
}

const RUNNING_STEP = /^Running (\w+)$/;
const COMPLETED_STEP = /^Completed \w+(:|$)/;
const RENDERING_STEMS = /^Rendering ([1-9]\d*) stems…$/;

function plainJobMessage(
  job: Pick<PipelineJobSnapshot, "kind" | "status" | "skip_steps">,
  message: string,
): string {
  if (!isPipelineKindJob(job) || job.status === "error") return message;
  const rendering = job.status === "running" && RENDERING_STEMS.exec(message);
  if (rendering) {
    const count = rendering[1];
    return `Rendering audio for ${count} ${count === "1" ? "track" : "tracks"}`;
  }
  const running = RUNNING_STEP.exec(message);
  if (running) return stepActivity(running[1]!, job.skip_steps) ?? "";
  return COMPLETED_STEP.test(message) ? "" : message;
}

/** The job's message (or label when it has none), safe to show or speak. */
export function jobHeadline(
  job: Pick<
    PipelineJobSnapshot,
    "kind" | "status" | "message" | "label" | "skip_steps"
  >,
): string | undefined {
  return (
    (job.message ? plainJobMessage(job, job.message) : "") ||
    (job.label ?? undefined)
  );
}

/** Chip prefix: "Pipeline" only for pipeline jobs; "Activity" otherwise. */
export function pipelineKindLabel(
  kind: PipelineJobSnapshot["kind"] | undefined,
): string {
  if (kind == null || isPipelineKindJob({ kind })) {
    return "Pipeline";
  }
  return "Activity";
}

/** A running count closing a message: "53 of 60 s", "(3 of 5)", "2 of 4 tracks", "1.0 of 4.0 MB". */
const TRAILING_COUNT =
  /[\s:,·]*(?:\(\d+(?:\.\d+)?\s+of\s+\d+(?:\.\d+)?\)|\d+(?:\.\d+)?(?:\s+[KMG]B)?\s+of\s+\d+(?:\.\d+)?(?:\s+(?:s|sec|seconds|tracks?|files?|items?|stems?|segments?|clips?|takes?|steps?|chunks?|[KMG]B))?)\s*$/i;

/**
 * A running job's line without its closing count ("Normalizing loudness 53 of
 * 60 s" -> "Normalizing loudness"), so the live region speaks a phase change,
 * not every second or item. Undefined when nothing but the count is left.
 */
export function jobPhaseLine(line: string | undefined): string | undefined {
  return line?.replace(TRAILING_COUNT, "") || undefined;
}

export function jobFailureLine(job: PipelineJobSnapshot): string | undefined {
  if (job.agent_run && job.status === "error") return agentRunCause(job);
  const model = modelNeededOfJob(job);
  if (model) return notDownloadedLine(model);
  if (
    job.status === "error" &&
    job.error_code === TRANSCRIPT_REFINE_REQUIRED_CODE
  )
    return TRANSCRIPT_REFINE_PLAIN;
  if (job.status === "error" && job.error_code === "align_accept_required")
    return "The lineup of the tracks isn't accepted yet. Check it, then try again.";
  const text = jobHeadline(job);
  if (!text || job.status !== "error") return text;
  // Python's "[Errno 17] File exists: " once the host path is stripped.
  return plainError(text.replace(/^\[Errno \d+\] /, "").replace(/:\s*$/, "."));
}

/** Compact chip text for a live job. */
export function pipelineChromeLabel(
  job: PipelineJobSnapshot,
  options?: { headlineMax?: number },
): string {
  const parts = [pipelineStateSentence(job)];
  if (job.status === "cancelled") return parts[0]!;
  const headline = truncateHeadline(
    jobFailureLine(job),
    options?.headlineMax ?? 48,
  );
  if (headline) {
    parts.push(headline);
  }
  const units =
    job.kind === "storage_release" ||
    job.kind === "storage_restore" ||
    job.kind === "storage_sync"
      ? null
      : pipelineUnitsLabel(job, pipelineUnitNoun(job.kind));
  if (units) {
    parts.push(units);
  }
  return parts.join(" · ");
}

/** Seconds without a domain progress event before chrome shows stale copy. */
export const STALE_AFTER_S = 15;

/** True when a running job has gone `STALE_AFTER_S` without a progress event. */
export function isStaleUpdate(
  lastProgressAt: number | null | undefined,
  nowSec: number,
): boolean {
  return lastProgressAt != null && nowSec - lastProgressAt > STALE_AFTER_S;
}

/** Honest stall copy — not a moving bar. Null when heartbeats are still arriving. */
export function staleUpdateLabel(
  lastProgressAt: number | null | undefined,
  nowSec: number,
): string | null {
  if (lastProgressAt == null || !isStaleUpdate(lastProgressAt, nowSec)) {
    return null;
  }
  return `last update ${Math.floor(nowSec - lastProgressAt)}s ago`;
}
