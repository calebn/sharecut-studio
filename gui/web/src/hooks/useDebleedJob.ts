import { useEffect } from "react";
import { replyHistoryHead } from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import { claimDebleedOutcome, followDebleedJob } from "../state/debleedRuns";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { debleedDoneMessage, debleedEndReason } from "../utils/debleedCopy";
import { isPipelineRunning } from "../utils/pipeline";

export type DebleedJob = Readonly<{
  live: PipelineJobSnapshot | null;
  ended: PipelineJobSnapshot | null;
}>;

export function useDebleedJob(): DebleedJob {
  const job = useDawStore((s) => s.debleedJob);
  const live = isPipelineRunning(job) ? job : null;
  return { live, ended: live ? null : job };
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
  const { live, ended } = useDebleedJob();
  const projectPath = useDawStore((s) => s.projectPath);
  useEffect(() => {
    if (live) followDebleedJob(live.id);
    else if (ended && claimDebleedOutcome(ended.id))
      void announceOutcome(ended, projectPath);
  }, [live, ended, projectPath]);
}
