import type { PendingEditView } from "../types/project";
import { isPendingProposalOp } from "./edits";

export function pendingOffersCut(
  edit: Pick<
    PendingEditView,
    "type" | "exact_range" | "suggested_action" | "timebase"
  >,
): boolean {
  return (
    !edit.exact_range &&
    edit.timebase !== "timeline" &&
    edit.type !== "split" &&
    !isPendingProposalOp(edit.type) &&
    edit.suggested_action != null &&
    edit.suggested_action !== "leave"
  );
}

export function pendingCutsAudio(
  edit: Pick<
    PendingEditView,
    "type" | "exact_range" | "suggested_action" | "timebase"
  >,
): boolean {
  if (edit.type !== "remove") return false;
  const action = edit.suggested_action;
  if (action == null || action === "cut") return true;
  return action !== "leave" && !pendingOffersCut(edit);
}
