import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { agentRunAdvice, agentRunStopped } from "../utils/agentRunCopy";
import { runningToast } from "../utils/debleedCopy";
import { pipelineStateSentence } from "../utils/pipelineProgress";
import { ownerRow, ROW_ACTIVITY } from "../utils/prepareRows";

/** The toast an approval raises, worded by the server's held reason. */
const STARTED = runningToast("Running the pipeline in the background");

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
 */
export function useAgentRunFailure(): void {
  const { job, spoken, waiting, saysStarted } = useDaw((s) => ({
    job: s.pipelineJob,
    spoken: s.spokenJobResultIds.includes(s.pipelineJob?.id ?? ""),
    waiting:
      s.project?.pending_edits.some((e) => e.id === s.pipelineJob?.item_id) ??
      false,
    // The approval's own toast can land after the run has already failed.
    saysStarted: s.feedbackToast?.message.includes(STARTED) ?? false,
  }));
  useEffect(() => {
    if (!job?.agent_run) return;
    if (job.status !== "error" && job.status !== "cancelled") return;
    if (spoken && !saysStarted) return;
    const state = useDawStore.getState();
    if (job.status === "cancelled")
      state.announceStatus(agentRunStopped(job, waiting));
    else state.announceStatus(failureToast(job, waiting), { tone: "error" });
    state.markJobResultsSpoken([job.id]);
  }, [job, spoken, waiting, saysStarted]);
}
