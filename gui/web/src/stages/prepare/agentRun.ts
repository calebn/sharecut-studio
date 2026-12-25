import type { PipelineJobSnapshot } from "../../types/pipeline";
import { agentRunCause } from "../../utils/agentRunCopy";
import { ownerRow } from "../../utils/prepareRows";
import type { ReadyRowId } from "./ReadyList";

/** A run that failed or stopped with no failed row to show for it. */
export type StoppedRun = {
  status: "error" | "cancelled";
  error: string | null;
  retry?: false;
};

/**
 * The assistant's run, once it has failed or stopped. It asked for its own
 * steps and settings, so only a row whose step failed is marked failed, and
 * Prepare offers no retry: its own run is every step, unattended (#3125).
 */
export function endedAgentRun(
  job: PipelineJobSnapshot | null,
): PipelineJobSnapshot | null {
  return job?.agent_run &&
    (job.status === "error" || job.status === "cancelled")
    ? job
    : null;
}

/** The failure of a step this row owns, if the run had one. */
export function ownFailure(job: PipelineJobSnapshot, row: ReadyRowId) {
  const failed = job.steps.find(
    (step) => step.status === "error" && ownerRow(step.name) === row,
  );
  return failed
    ? {
        state: "failed" as const,
        // Spoken with the row, so the same plain words as the run's toast.
        error: agentRunCause({
          ...job,
          message: failed.error ?? job.error ?? "This step did not finish.",
        }),
      }
    : null;
}

/** An assistant's run fails the Sources only when transcribing is what failed. */
export function sessionFailed(job: PipelineJobSnapshot | null): boolean {
  const agentRun = endedAgentRun(job);
  return agentRun
    ? ownFailure(agentRun, "transcribe") !== null
    : job?.status === "error";
}
