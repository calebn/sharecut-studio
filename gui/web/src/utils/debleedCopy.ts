import type { PipelineJobSnapshot } from "../types/pipeline";
import { plainError } from "./plainError";

export const RUNNING_HELD_CODE = "running";

export const DEBLEED_COMMANDS: ReadonlySet<string> = new Set([
  "DebleedTracks",
  "SetTrackDebleed",
]);

const HELD_COPY: Readonly<Record<string, string>> = {
  job_slot_busy:
    "This did not start because a job was still running. Approve again when that job ends.",
  track_not_found:
    "The track this change is for is no longer in the project. Reject it.",
  project_busy: "The project was busy. Approve again.",
  pending_edit_changed:
    "This edit or a setting it depends on changed. Check it, then approve again.",
  debleed_stale:
    "The recordings or transcript changed while bleed was being removed. Approve again to redo it.",
  debleed_failed:
    "Bleed removal failed. Nothing changed. Approve again to retry.",
  replay_not_applied:
    "There was nothing to change, so it is still waiting. Reject it, or change what it needs and approve again.",
  approval_needs_studio:
    "Open ShareCut Studio and approve it there, or reject it and do it yourself.",
  align_accept_required:
    "The lineup of the tracks isn't accepted yet. Check it, then approve again.",
  transcript_refine_required:
    "The transcript isn't checked yet. Check it, then approve again.",
  pipeline_run_changed:
    "The pipeline's steps changed since this was proposed. Reject it and ask again.",
  approval_files_unreadable:
    "A file the approval needs could not be read. Check that it opens, then approve again.",
};

const FAILED = "That did not run. Nothing changed. Approve again to retry.";

const STOPPED = "Bleed removal stopped. Approve again to redo it.";

export const codedCopy = (code: string | null | undefined) =>
  code ? HELD_COPY[code] : undefined;

export const REPLACE_FIXES_YOURSELF =
  "To replace them yourself, open Prepare, then Advanced, open More on Transcribe each track, and choose Run again from here. The steps after it run again too.";

const WOULD_REPLACE =
  "This run would replace words you fixed by hand, which your assistant can't do. Reject it.";

/** What `actor_not_permitted` means for an approved pipeline run. */
export const RUN_WOULD_REPLACE_FIXES = `${WOULD_REPLACE} ${REPLACE_FIXES_YOURSELF}`;

/** The server names a command for each track Run again from here does not transcribe. */
function runWouldReplaceFixes(error: string | null | undefined): string {
  const commands = error?.match(/`podcast transcribe --project [^`]+`/g);
  if (!commands) return RUN_WOULD_REPLACE_FIXES;
  const lead = error?.includes("Run again from here")
    ? `${REPLACE_FIXES_YOURSELF} For the other tracks`
    : "To replace them yourself";
  return `${WOULD_REPLACE} ${lead}, run ${commands.join(" and ")}.`;
}

export function heldCopy(
  code: string | null | undefined,
  reason: string | null | undefined,
): string {
  const known = codedCopy(code);
  if (known) return known;
  return reason ? plainError(reason) : FAILED;
}

/** Why a run failed, as the card of the item still waiting on it says it. */
export const failedRunCopy = (job: PipelineJobSnapshot) =>
  job.kind === "pipeline" && job.error_code === "actor_not_permitted"
    ? runWouldReplaceFixes(job.error)
    : heldCopy(job.error_code, job.error ?? job.message);

export const runningToast = (reason: string) =>
  `${reason}. You can keep working.`;

/** The toast an approved run raises on its own, worded by the server's held reason. */
export const RUN_STARTED_TOAST =
  /(Running the pipeline|Transcribing( .+)?) in the background\. You can keep working\./;

export const DEBLEED_FIND_REASON =
  "Find more is off until the bleed removal job ends.";

export const debleedTitle = (job: Pick<PipelineJobSnapshot, "label">) =>
  job.label === "Turn off bleed removal"
    ? "Turning off bleed removal"
    : "Removing bleed";

export function debleedEndReason(job: PipelineJobSnapshot): string | null {
  if (job.status === "cancelled") return STOPPED;
  if (job.status !== "error") return null;
  return heldCopy(job.error_code || "debleed_failed", job.error ?? job.message);
}

/** What the card of an item says about a run of it that ended without applying it. */
export function endedRunCopy(job: PipelineJobSnapshot): string | null {
  if (job.kind === "debleed") return debleedEndReason(job);
  return job.status === "error" ? failedRunCopy(job) : null;
}

export function debleedDoneMessage(job: PipelineJobSnapshot): string {
  const said = job.message ?? "Removed bleed";
  if (said !== "Removed bleed") return said;
  const count = job.result?.debleed_tracks;
  return typeof count === "number" && count > 0
    ? `Bleed removed on ${count} ${count === 1 ? "track" : "tracks"}`
    : "Bleed removed";
}
