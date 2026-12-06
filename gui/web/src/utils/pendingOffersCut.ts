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
