import type { PipelineJobSnapshot } from "../types/pipeline";
import {
  modelNeededOfJob,
  notDownloadedLine,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "./apiError";
import {
  codedCopy,
  failedRunCopy,
  REPLACE_FIXES_YOURSELF,
} from "./debleedCopy";
import { plainError } from "./plainError";

const AGAIN = "Ask your assistant to run it again.";
/**
 * What happened by the job's `error_code`, then what the host can fix; both
 * hold whether or not the request is still in Review.
 */
const BY_CODE: Readonly<Record<string, readonly [string, string?]>> = {
  [TRANSCRIPT_REFINE_REQUIRED_CODE]: [
    "The transcript isn't checked yet.",
    "Check it.",
  ],
  align_accept_required: [
    "The lineup of the tracks isn't accepted yet.",
    "Check it.",
  ],
  actor_not_permitted: [
    "This run would replace words you fixed by hand, which your assistant can't do.",
    REPLACE_FIXES_YOURSELF,
  ],
  transcript_overwrite_refused: [
    "Transcribing would have replaced words you fixed by hand, so the run stopped.",
    REPLACE_FIXES_YOURSELF,
  ],
  pipeline_run_changed: [
    "The pipeline's steps changed since this was proposed.",
  ],
  track_not_found: ["A track this run is for is no longer in the project."],
  project_busy: ["The project was busy."],
  approval_files_unreadable: [
    "A file the run needs could not be read.",
    "Check that it opens.",
  ],
};

/** A sentence that tells whoever ran it what to run or set; the host did not run it. */
const RUN_ADVICE =
  /\btry\b.*\bagain\b|\bretry\b|\bre-?run\b|\brun (?:attended|again)\b|\bunattended\b|--\w|`|\w=|\bpodcast [a-z]/i;

function cleanedCause(job: PipelineJobSnapshot): string {
  const said = (job.message || job.error || "")
    // Python's "[Errno 17] File exists: " once the host path is stripped.
    .replace(/^\[Errno \d+\] /, "")
    .split(/(?<=[.!?])\s+|;\s+|\n+/)
    .filter((sentence) => !RUN_ADVICE.test(sentence))
    .join(" ")
    .replace(/:\s*$/, ".");
  if (!said) return "The run did not finish.";
  const plain = plainError(said, { nextStep: false }).replace(/^./, (c) =>
    c.toUpperCase(),
  );
  return /[.!?]$/.test(plain) ? plain : `${plain}.`;
}

/**
 * Why an assistant's run failed and what to fix, in words for the host. The
 * server's text is written for whoever ran the pipeline, and Studio has no
 * retry for this run.
 */
export function agentRunCause(job: PipelineJobSnapshot): string {
  const model = modelNeededOfJob(job);
  if (model) return `${notDownloadedLine(model)} Download it.`;
  const coded = BY_CODE[job.error_code ?? ""];
  return coded ? coded.filter(Boolean).join(" ") : cleanedCause(job);
}

/** The cause and the host's next step; `waiting` while the request is still in Review. */
export function agentRunAdvice(
  job: PipelineJobSnapshot,
  waiting: boolean,
): string {
  if (waiting) {
    // The card's words, so the toast and the card agree.
    if (codedCopy(job.error_code) || job.error_code === "actor_not_permitted")
      return failedRunCopy(job);
    return `${agentRunCause(job)} It is still waiting in Review. Approve it again or reject it.`;
  }
  const cause = agentRunCause(job);
  // Studio retries a run that stopped for a model once that model is in.
  if (modelNeededOfJob(job)) return `${cause} Studio then runs it again.`;
  return BY_CODE[job.error_code ?? ""]?.[1] === REPLACE_FIXES_YOURSELF
    ? cause
    : `${cause} ${AGAIN}`;
}

/** The line for an assistant's run that was stopped. */
export function agentRunStopped(
  job: PipelineJobSnapshot,
  waiting: boolean,
): string {
  if (waiting) return "Pipeline stopped. It is still waiting in Review.";
  return job.steps.some((step) => step.status === "ok")
    ? "Pipeline stopped. Finished steps stay and can be undone."
    : "Pipeline stopped.";
}
