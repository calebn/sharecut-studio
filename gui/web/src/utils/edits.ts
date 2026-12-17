import type { PendingEditView } from "../types/project";

const PROPOSAL_OP_TYPES = new Set([
  "add_chapter",
  "apply_ducking",
  "set_envelope",
  "command",
]);

/** True when `type` is a reviewable chapter, ducking, or envelope proposal. */
export function isPendingProposalOp(type: string): boolean {
  return PROPOSAL_OP_TYPES.has(type);
}

/** True when `edit` is on the timeline clock and is not a retimeable split. */
export function isNonSplitTimelineOp(
  edit: Pick<PendingEditView, "type" | "timebase">,
): boolean {
  return (
    isPendingProposalOp(edit.type) ||
    (edit.timebase === "timeline" && edit.type !== "split")
  );
}

/** Tracks a pending edit shows on: `track_ids` when set, else `track_id` alone (empty for trackless proposals). */
export function pendingEditTrackIds(e: PendingEditView): readonly string[] {
  if (e.type === "command") return [];
  return e.track_ids?.length ? e.track_ids : e.track_id ? [e.track_id] : [];
}
