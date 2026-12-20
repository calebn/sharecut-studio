import { memo, useCallback } from "react";
import { updatePendingEdit } from "../api";
import { pendingEditBaseline } from "../api/documentEdits";
import { canRetimePendingEdit, canSuggestStructural } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { isPendingProposalOp } from "../utils/edits";
import { EMPTY_OBJ } from "../utils/empty";
import {
  PendingEditOverlayView,
  type PendingEditOverlayViewProps,
} from "./PendingEditOverlayView";

type PendingEditOverlayProps = Omit<
  PendingEditOverlayViewProps,
  "clipsByTrack" | "projectPath" | "canAdjust" | "onCommitSpan"
>;

export const PendingEditOverlay = memo(function PendingEditOverlay(
  props: PendingEditOverlayProps,
) {
  const { projectPath, guestMode, shareCapabilities, frozenReview } = useDaw(
    (state) => ({
      projectPath: state.projectPath,
      guestMode: state.guestMode,
      shareCapabilities: state.shareCapabilities,
      frozenReview: state.frozenReview,
    }),
  );
  const clipsByTrack = useDawStore(
    (state) => state.project?.clips.tracks ?? EMPTY_OBJ,
  );
  const canAdjust =
    !frozenReview &&
    canSuggestStructural(projectPath, guestMode, shareCapabilities);
  const onCommitSpan = useCallback<PendingEditOverlayViewProps["onCommitSpan"]>(
    async (
      capturedPath,
      capturedEpoch,
      editId,
      expectedSourceStart,
      expectedSourceEnd,
      sourceStart,
      sourceEnd,
    ) => {
      const state = useDawStore.getState();
      const current = state.project?.pending_edits.find(
        (edit) => edit.id === editId,
      );
      if (
        state.projectPath !== capturedPath ||
        state.projectEpoch !== capturedEpoch ||
        !current ||
        !canRetimePendingEdit(
          state.projectPath,
          state.shareCapabilities,
          state.shareAuthor,
          current.author,
          state.frozenReview,
        ) ||
        current.exact_range ||
        current.timebase === "timeline" ||
        isPendingProposalOp(current.type) ||
        current.source_start !== expectedSourceStart ||
        current.source_end !== expectedSourceEnd
      ) {
        return;
      }
      await updatePendingEdit(
        capturedPath,
        editId,
        sourceStart,
        sourceEnd,
        false,
        undefined,
        pendingEditBaseline(current),
        // A refused drag says so on the status line and snaps back; a Needs attention row would replace that sentence.
        { refusalInline: true },
      );
    },
    [],
  );
  return (
    <PendingEditOverlayView
      {...props}
      projectPath={projectPath}
      clipsByTrack={clipsByTrack}
      canAdjust={canAdjust}
      onCommitSpan={onCommitSpan}
    />
  );
});
