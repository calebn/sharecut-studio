import {
  applySuggestedActions,
  approveEdits,
  type SuggestedActionsOutcome,
} from "../api";
import { useDawStore } from "../state/dawStore";
import type { PendingEditView } from "../types/project";
import {
  capturePendingReview,
  finishPendingReview,
  finishWhenLanded,
} from "../utils/pendingReviewPass";
import { toastCopy } from "../utils/toastCatalog";
import { pendingAcceptRoute } from "./pendingDecision";

export async function acceptPending(
  projectPath: string,
  edit: PendingEditView,
): Promise<{ queued: boolean }> {
  if (pendingAcceptRoute(edit) === "cut") {
    const capture = capturePendingReview("approve", projectPath, edit);
    const outcome = await approveEdits(projectPath, [edit.id], false, true);
    finishPendingReview(capture, outcome);
    // One that waits for room tone reports itself; only an unsent one is left to the caller.
    return { queued: outcome.queued && !(outcome.queued && outcome.landing) };
  }
  const { projectEpoch, selection } = useDawStore.getState();
  const outcome = await applySuggestedActions(projectPath, [edit.id]);
  const live = useDawStore.getState();
  if (live.projectPath !== projectPath || live.projectEpoch !== projectEpoch)
    return { queued: outcome.queued };
  if (outcome.queued && outcome.landing) {
    finishWhenLanded(projectPath, outcome.landing, (landed) =>
      reportApplied(edit.id, selection, landed),
    );
    return { queued: false };
  }
  if (outcome.queued) {
    live.announceStatus(toastCopy("pending.savedOffline"));
    return { queued: true };
  }
  reportApplied(edit.id, selection, outcome);
  return { queued: false };
}

function reportApplied(
  editId: string,
  selection: ReturnType<typeof useDawStore.getState>["selection"],
  outcome: SuggestedActionsOutcome,
): void {
  const live = useDawStore.getState();
  if (outcome.appliedCount === 0) {
    // Already handled elsewhere: its history head is not this action's, so no Undo.
    live.announceStatus(toastCopy("pending.nothingApplied"));
    const stillPending = live.project?.pending_edits.some(
      (item) => item.id === editId,
    );
    if (!stillPending && live.selection === selection)
      live.setSelection(null, null);
    return;
  }
  live.announceStatus(outcome.summary ?? toastCopy("pending.appliedFallback"), {
    undo: outcome.historyHead,
    ...(outcome.summary == null && outcome.droppedChapterTitles?.length
      ? { droppedChapterTitles: outcome.droppedChapterTitles }
      : {}),
  });
  if (live.selection === selection) live.setSelection(null, null);
}
