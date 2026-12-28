import type { PipelineJobSnapshot } from "../types/pipeline";

const PIPELINE_SLOT_KINDS = new Set<string>([
  "pipeline",
  "bounce",
  "daw_export",
  "export",
  "render_preview",
  "analyze",
  "split_speakers",
  "debleed",
  "storage_release",
  "storage_restore",
]);

/** Pipeline tab jobs — not bounce/export/agent/render-preview/analyze chrome. */
export function isPipelineKindJob(
  job: Pick<PipelineJobSnapshot, "kind"> | null | undefined,
): boolean {
  return (job?.kind ?? "pipeline") === "pipeline";
}

export function isPipelineSlotJob(
  job: Pick<PipelineJobSnapshot, "kind"> | null | undefined,
): boolean {
  return PIPELINE_SLOT_KINDS.has(job?.kind ?? "pipeline");
}

/** A video render, Collect media, a camera import, a camera sync, a check of a camera file or an auto-frame of all shots: they share a slot of their own, so other jobs run beside them. */
export function isVideoJob(
  job: Pick<PipelineJobSnapshot, "kind"> | null | undefined,
): boolean {
  return (
    job?.kind === "video_export" ||
    job?.kind === "video_collect" ||
    job?.kind === "video_sync" ||
    job?.kind === "video_import" ||
    job?.kind === "video_relink" ||
    job?.kind === "video_frame"
  );
}

export function isDebleedJob(
  job: Pick<PipelineJobSnapshot, "kind"> | null | undefined,
): boolean {
  return job?.kind === "debleed";
}

/**
 * The latest run of each approved item, whatever its kind. `jobs` is a status
 * read's list, newest first for one item; an item the list no longer has keeps
 * what was known. Returns `prev` when nothing changed.
 */
export function withItemRuns(
  prev: ReadonlyMap<string, PipelineJobSnapshot>,
  jobs: readonly PipelineJobSnapshot[],
): ReadonlyMap<string, PipelineJobSnapshot> {
  const latest = new Map<string, PipelineJobSnapshot>();
  for (const job of jobs)
    if (job.item_id && !latest.has(job.item_id)) latest.set(job.item_id, job);
  const changed = [...latest].filter(([id, job]) => {
    const known = prev.get(id);
    return known?.id !== job.id || known.status !== job.status;
  });
  return changed.length ? new Map([...prev, ...changed]) : prev;
}

/** Pipeline tab Analyze (kind=analyze): a slot job whose progress the Pipeline tab shows itself. */
export function isAnalyzeJob(
  job: Pick<PipelineJobSnapshot, "kind"> | null | undefined,
): boolean {
  return job?.kind === "analyze";
}

export function isPipelineRunning(
  job: PipelineJobSnapshot | null | undefined,
): boolean {
  return job?.status === "running" || job?.status === "queued";
}

/** True for a job status that ends a wait (mirrors backend `TERMINAL_JOB_STATUSES`). */
export function isTerminalJobStatus(status: string): boolean {
  return status === "ok" || status === "error" || status === "cancelled";
}

/** True when a slot job occupies the shared pipeline lock. */
export function isPipelineSlotBusy(
  job: PipelineJobSnapshot | null | undefined,
): boolean {
  return isPipelineSlotJob(job) && isPipelineRunning(job);
}

/** Chip may open Pipeline only when Cancel / slot-busy chrome lives there. */
export function pipelineChipOpensPanel(
  job: Pick<PipelineJobSnapshot, "kind"> | null | undefined,
): boolean {
  return isPipelineSlotJob(job);
}

/** Result copy for a job whose cancel arrived after it had written its files. */
export function lateCancelCopy(resultCopy: string): string {
  return `Cancel came too late. ${resultCopy}`;
}

/** Artifact paths from a terminal bounce/export snapshot. */
export function jobResultPaths(
  job: Pick<PipelineJobSnapshot, "result"> | null | undefined,
): string[] {
  const raw = job?.result?.paths;
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.filter((item): item is string => typeof item === "string");
}
