import { useEffect } from "react";
import { replyHistoryHead } from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import {
  claimDebleedOutcome,
  followDebleedJob,
  rememberEndedDebleed,
  useEndedDebleedJob,
} from "../state/debleedRuns";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { debleedDoneMessage, debleedEndReason } from "../utils/debleedCopy";
import { isPipelineRunning } from "../utils/pipeline";

export type DebleedJob = Readonly<{
  live: PipelineJobSnapshot | null;
  ended: PipelineJobSnapshot | null;
}>;

export function useDebleedJob(): DebleedJob {
  const activity = useDawStore((s) => s.activityJob);
  const projectPath = useDawStore((s) => s.projectPath);
  const remembered = useEndedDebleedJob();
  const job =
    activity?.kind === "debleed" && activity.item_id ? activity : null;
  const live = job && isPipelineRunning(job) ? job : null;
  const ended = live
    ? null
    : (job ?? (remembered?.project_path === projectPath ? remembered : null));
  return { live, ended };
}

async function announceOutcome(
  job: PipelineJobSnapshot,
  projectPath: string,
): Promise<void> {
  if (job.status === "ok")
    await refreshDocumentProject(projectPath).catch(() => null);
  const store = useDawStore.getState();
  if (store.projectPath !== projectPath) return;
  if (job.status === "ok") {
    store.announceStatus(debleedDoneMessage(job), {
      undo: replyHistoryHead(job.result ?? {}),
    });
    return;
  }
  const waiting = store.project?.pending_edits.some(
    (e) => e.id === job.item_id,
  );
  const reason = debleedEndReason(job);
  if (waiting && reason)
    store.announceStatus(reason, {
      tone: job.status === "error" ? "error" : undefined,
    });
}

export function useDebleedJobFeedback(): void {
  const activity = useDawStore((s) => s.activityJob);
  const projectPath = useDawStore((s) => s.projectPath);
  useEffect(() => {
    if (activity?.kind !== "debleed") return;
    if (isPipelineRunning(activity)) {
      followDebleedJob(activity.id);
      rememberEndedDebleed(null);
      return;
    }
    rememberEndedDebleed(activity);
    if (claimDebleedOutcome(activity.id))
      void announceOutcome(activity, projectPath);
  }, [activity, projectPath]);
}
