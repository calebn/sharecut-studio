import { rejectEdits } from "../api";
import { playPendingPreview } from "../audio/pendingPreview";
import type { EditFacts } from "../edit/editSelection";
import { attentionNow } from "../services/offlineQueue/offlineAttention";
import { canReviewPendingEdit } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { inspectorOpenFor } from "../state/selection";
import {
  ApiError,
  errorMessage,
  REFINE_GATE_GUI_MESSAGE,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "../utils/apiError";
import { ROOM_TONE_WAIT_LABEL } from "../utils/pendingEditLabels";
import {
  capturePendingReview,
  finishPendingReview,
} from "../utils/pendingReviewPass";
import { selectedBleedRegion } from "./clipBleed";
import {
  currentSeam,
  type DawState,
  disabled,
  HEAR_PAD_SEC,
  OK,
  selectedPendingId,
} from "./editVerbFacts";
import { acceptPending } from "./pendingAccept";
import {
  decideThroughSheet,
  EXACT_RANGE_REVIEW_REASON,
  focusPendingTimingField,
  pendingDecisionBusy,
} from "./pendingDecision";
import { playSpan } from "./playSpan";
import { executePointerCommand } from "./pointer";
import {
  keepSelectedAppliedMute,
  restoreCutWords,
  restoreSeam,
} from "./seamCommands";
import { seekTransport } from "./seek";
import type { ExecuteResult } from "./types";

const SELECT_TO_HEAR_APPLIED = "Select a suggestion to hear it applied.";

/**
 * Before is the source audio as recorded, after is the full mix with the reduction applied.
 */
async function hearBleed(before: boolean): Promise<ExecuteResult> {
  const region = selectedBleedRegion();
  if (!region) return disabled("Select one automatic region below");
  const mode = await executePointerCommand("transport.audition", {
    mode: before ? "raw" : "mix",
  });
  if (mode.status !== "ok") return mode;
  const { start, end } = region.timelineSpan;
  return playSpan(start, end, HEAR_PAD_SEC);
}

/**
 * Plays the server-rendered preview of the selected suggestion. `null` is plain Hear (the only
 * hear a read-only guest's bar has): the suggested side, or the current side where the server
 * cannot render a suggested one.
 */
export async function hearSide(
  facts: EditFacts,
  side: "current" | "suggested" | null,
): Promise<ExecuteResult> {
  if (facts.kind === "bleed") return hearBleed(side === "current");
  const s = useDawStore.getState();
  if (facts.kind !== "suggestion" || s.selection?.kind !== "pending")
    return side === "suggested"
      ? { status: "disabled", reason: SELECT_TO_HEAR_APPLIED, hint: true }
      : disabled("Select a suggestion to hear it");
  const id = s.selection.id;
  const mode =
    side ??
    (s.project?.pending_edits.find((e) => e.id === id)?.suggest_reason
      ? "current"
      : "suggested");
  const outcome = await playPendingPreview(s.projectPath, id, mode);
  if (outcome.status === "ok" || outcome.status === "superseded") return OK;
  return disabled(outcome.reason);
}

/** Moves the playhead to the start of the selected suggestion. */
export async function seekPending(facts: EditFacts): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (facts.kind !== "suggestion" || s.selection?.kind !== "pending")
    return disabled("Select a suggestion to seek to it");
  const id = s.selection.id;
  const edit = s.project?.pending_edits.find((e) => e.id === id);
  const at = edit ? (edit.timeline_start ?? edit.source_start) : null;
  if (at == null)
    return disabled("This suggestion has no place on the timeline");
  return seekTransport(at, null);
}

const waitsForRoomTone = (projectPath: string | null, id: string | null) =>
  projectPath !== null &&
  id !== null &&
  attentionNow(projectPath).waitingEditIds?.includes(id) === true;

export function pendingVerbReason(
  facts: EditFacts,
  s: DawState,
  busyReason: string,
): string | undefined {
  if (!canReviewPendingEdit(s.projectPath, s.shareCapabilities))
    return facts.exactRange
      ? EXACT_RANGE_REVIEW_REASON
      : "This link cannot decide suggestions";
  const id = selectedPendingId(s);
  if (waitsForRoomTone(s.projectPath, id)) return ROOM_TONE_WAIT_LABEL;
  return pendingDecisionBusy(s, id) ? busyReason : undefined;
}

export async function decidePending(
  action: "approve" | "reject",
  busyReason: string,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const selection = s.selection;
  if (selection?.kind !== "pending" || !s.project)
    return disabled("Select a suggestion first");
  const edit = s.project.pending_edits.find((e) => e.id === selection.id);
  if (!edit || edit.applied) return disabled("That suggestion is gone");
  if (!canReviewPendingEdit(s.projectPath, s.shareCapabilities))
    return disabled(
      edit.exact_range
        ? EXACT_RANGE_REVIEW_REASON
        : "This link cannot decide suggestions",
    );
  if (waitsForRoomTone(s.projectPath, edit.id))
    return disabled(ROOM_TONE_WAIT_LABEL);
  if (pendingDecisionBusy(s, edit.id)) return disabled(busyReason);
  const { projectPath, projectEpoch } = s;
  const sameProject = () => {
    const live = useDawStore.getState();
    return (
      live.projectPath === projectPath && live.projectEpoch === projectEpoch
    );
  };
  s.setPendingDecisionInFlight(edit.id);
  s.setPendingRefineGate(null);
  try {
    const sheet = await decideThroughSheet(edit.id, action);
    if (sheet) return sheet;
    if (action === "approve") {
      await acceptPending(projectPath, edit);
      return OK;
    }
    const capture = capturePendingReview(action, projectPath, edit);
    const outcome = await rejectEdits(projectPath, [edit.id]);
    if (sameProject()) finishPendingReview(capture, outcome);
    return OK;
  } catch (error) {
    const reason = errorMessage(error);
    if (sameProject()) {
      const gated =
        error instanceof ApiError &&
        error.code === TRANSCRIPT_REFINE_REQUIRED_CODE;
      const live = useDawStore.getState();
      // The sheet's recovery form reads this: the refusal came from the bar, not the sheet.
      const stillSelected =
        live.selection?.kind === "pending" && live.selection.id === edit.id;
      if (gated && stillSelected) live.setPendingRefineGate(edit.id);
      live.announceStatus(gated ? REFINE_GATE_GUI_MESSAGE : reason, {
        tone: "error",
        ...(gated
          ? {
              action: {
                label: "Open Inspect",
                run: () => {
                  const now = useDawStore.getState();
                  if (
                    now.selection?.kind === "pending" &&
                    now.selection.id === edit.id
                  )
                    now.setInspectorOpen(true);
                },
              },
            }
          : {}),
      });
    }
    return { status: "disabled", reason, told: true };
  } finally {
    const live = useDawStore.getState();
    if (live.pendingDecisionInFlight === edit.id)
      live.setPendingDecisionInFlight(null);
  }
}

export async function inspectPending(open = false): Promise<ExecuteResult> {
  const result = await executePointerCommand(
    "edit.inspect",
    open ? { open } : {},
  );
  const s = useDawStore.getState();
  if (
    s.selection?.kind === "pending" &&
    inspectorOpenFor(s.selection, s.inspectorKey)
  )
    focusPendingTimingField(s.selection.id);
  return result;
}

export async function keepVerb(
  facts: EditFacts,
  busyReason: string,
): Promise<ExecuteResult> {
  if (facts.kind === "suggestion") return decidePending("reject", busyReason);
  if (facts.kind === "bleed")
    return executePointerCommand("edit.restoreClipBleed");
  if (facts.kind === "seam") {
    const seam = currentSeam();
    if (seam?.kind !== "cut") return disabled("Nothing was cut here");
    return restoreSeam(seam);
  }
  if (facts.kind === "appliedMute") return keepSelectedAppliedMute();
  if (facts.kind === "words") {
    const selection = useDawStore.getState().selection;
    if (facts.keep === null || selection?.kind !== "transcriptRange")
      return disabled("Nothing was cut here");
    if (typeof facts.keep === "object") return disabled(facts.keep.disabled);
    return restoreCutWords(selection);
  }
  return disabled("Nothing to keep here");
}
