import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { codedCopy, failedRunCopy, runningToast } from "../utils/debleedCopy";
import {
  jobFailureLine,
  pipelineStateSentence,
} from "../utils/pipelineProgress";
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
  const why =
    waiting && codedCopy(job.error_code)
      ? failedRunCopy(job)
      : (jobFailureLine(job) ?? "The run did not finish.");
  return `${what}. ${why}`;
}

/**
 * Shows why an assistant's run failed: nobody at the screen started it, and
 * Prepare marks no row for a run that stops between steps (#3125).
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
    if (!job?.agent_run || job.status !== "error") return;
    if (spoken && !saysStarted) return;
    const state = useDawStore.getState();
    state.announceStatus(failureToast(job, waiting), { tone: "error" });
    state.markJobResultsSpoken([job.id]);
  }, [job, spoken, waiting, saysStarted]);
}
