import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { agentRunAdvice, agentRunStopped } from "../utils/agentRunCopy";
import { RUN_STARTED_TOAST } from "../utils/debleedCopy";
import { pipelineStateSentence } from "../utils/pipelineProgress";
import { ownerRow, ROW_ACTIVITY } from "../utils/prepareRows";

function failureToast(job: PipelineJobSnapshot, waiting: boolean): string {
  const step = job.steps.find((s) => s.status === "error")?.name;
  const row = step ? ownerRow(step) : undefined;
  const what =
    step === "export_deliverables"
      ? "Export failed"
      : row
        ? `${ROW_ACTIVITY[row]} failed`
        : pipelineStateSentence(job);
  return `${what}. ${agentRunAdvice(job, waiting)}`;
}

/**
 * Says how an assistant's run failed or stopped: nobody at the screen started
 * it, and Prepare marks no row for a run that stops between steps (#3125).
 * A finished run takes down its own "started" toast.
 */
export function useAgentRunFailure(): void {
  const { job, spoken, waiting, startedToast } = useDaw((s) => ({
    job: s.pipelineJob,
    spoken: s.spokenJobResultIds.includes(s.pipelineJob?.id ?? ""),
    waiting:
      s.project?.pending_edits.some((e) => e.id === s.pipelineJob?.item_id) ??
      false,
    // The approval's own toast can land after the run has already failed.
    startedToast: RUN_STARTED_TOAST.test(s.feedbackToast?.message ?? "")
      ? s.feedbackToast
      : null,
  }));
  useEffect(() => {
    if (!job?.agent_run) return;
    const startedOnly =
      startedToast?.message.replace(RUN_STARTED_TOAST, "") === "";
    if (job.status === "ok" && startedOnly && !startedToast.undo)
      useDawStore.getState().dismissFeedbackToast(startedToast.id);
    if (job.status !== "error" && job.status !== "cancelled") return;
    if (spoken && !startedToast) return;
    const state = useDawStore.getState();
    if (job.status === "cancelled")
      state.announceStatus(agentRunStopped(job, waiting));
    else state.announceStatus(failureToast(job, waiting), { tone: "error" });
    state.markJobResultsSpoken([job.id]);
  }, [job, spoken, waiting, startedToast]);
}
