import { shareUndoOpen, UNDO_STILL_OPEN } from "../../state/shareUndoOpen";
import { ANOTHER_CHANGE, type ShareFlow } from "./shareFlowContext";

/** An end the revoke would refuse: an earlier Stop sharing or End room still has its Undo open, or a link change holds the flow. */
export function endRoomBlockedReason(flow: ShareFlow | null): string | null {
  if (shareUndoOpen()) return UNDO_STILL_OPEN;
  return flow?.busy ? ANOTHER_CHANGE : null;
}
