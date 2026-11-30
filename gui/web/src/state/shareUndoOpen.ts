import { useDawStore } from "./dawStore";

export const UNDO_STILL_OPEN = "Undo is still available.";

/** Whether an earlier Stop sharing or End room still has its Undo open in this project. */
export function shareUndoOpen(): boolean {
  const state = useDawStore.getState();
  const share = state.feedbackToast?.reverse?.share;
  return (
    share !== undefined &&
    share.projectPath === state.projectPath &&
    share.projectEpoch === state.projectEpoch &&
    Date.now() < share.deadline
  );
}
