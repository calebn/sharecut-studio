import { useEffect, useRef } from "react";
import { useStorageRuns } from "../projectStorage/storageRuns";
import { useDawStore } from "../state/dawStore";
import type { FeedbackToast } from "../state/types";
import type { ToastProgress } from "../ui/Toast";
import { pipelineProgressPercent } from "../utils/pipelineProgress";
import { formatTimeShort } from "../utils/time";

function phaseMilestone(message: string): string {
  if (/^(Rendering \d+ stems|Stem )/.test(message)) return "Rendering stems";
  if (/^(Mixing bounce|Mix ready)/.test(message)) return "Mixing";
  if (
    /^(Preparing selected intervals|Trimming bounce range|Range ready)/.test(
      message,
    )
  )
    return "Preparing range";
  if (/^Writing /.test(message)) return "Writing audio";
  return "Exporting";
}

export function useToastProgress(
  toast: FeedbackToast | null,
): ToastProgress | null {
  const reference = toast?.progressJob;
  // A copy or get-back toast follows its own job, not whichever one the activity chip shows.
  const storageJob = useStorageRuns().runs.get(reference?.projectPath ?? "");
  const job = useDawStore((s) => {
    const activityJob =
      storageJob && storageJob.jobId === reference?.id
        ? storageJob.job
        : s.activityJob;
    return reference &&
      reference.projectEpoch === s.projectEpoch &&
      reference.projectPath === s.projectPath &&
      reference.id === activityJob?.id &&
      reference.projectPath === activityJob.project_path &&
      (activityJob.kind === "bounce" ||
        activityJob.kind === "storage_release" ||
        activityJob.kind === "storage_restore" ||
        activityJob.kind === "storage_sync") &&
      (activityJob.status === "queued" || activityJob.status === "running")
      ? activityJob
      : null;
  });
  const percent = pipelineProgressPercent(job);
  const freeing = job?.kind === "storage_release";
  const restoring = job?.kind === "storage_restore";
  const copying = job?.kind === "storage_sync";
  const checking = copying && storageJob?.verifyOnly === true;
  const message =
    job?.message ??
    (restoring
      ? "Starting download…"
      : copying
        ? `Starting ${checking ? "check" : "copy"}…`
        : freeing
          ? "Freeing up space"
          : "Starting export…");
  const phase = message.startsWith("Stem ") ? "Rendering stems…" : message;
  const bucket = percent === null ? null : Math.floor(percent / 25) * 25;
  const milestone = job
    ? `${freeing ? "Freeing" : restoring ? "Downloading" : copying ? (checking ? "Checking" : "Copying") : phaseMilestone(message)}${bucket === null ? "" : ` · ${bucket}%`}`
    : null;
  const previous = useRef<{ id: number; milestone: string } | null>(null);
  useEffect(() => {
    if (!toast || milestone === null) return;
    const last = previous.current;
    previous.current = { id: toast.id, milestone };
    if (
      last?.id === toast.id &&
      last.milestone !== milestone &&
      useDawStore.getState().feedbackToast?.id === toast.id
    ) {
      useDawStore.getState().announceStatus(milestone, { toast: false });
    }
  }, [milestone, toast]);
  if (!job) return null;
  return {
    detail:
      job.elapsed_sec >= 2
        ? `${phase} · Elapsed ${formatTimeShort(job.elapsed_sec)}`
        : phase,
    percent,
    label: restoring
      ? "Download progress"
      : copying
        ? "Copy progress"
        : freeing
          ? "Free up progress"
          : "Export progress",
  };
}
