import {
  activateDocumentScope,
  type DocumentScope,
  isCurrentDocumentScope,
} from "../document/authorityState";
import { canReviewPendingEdit } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type {
  HistoryEntryId,
  PendingEditView,
  Selection,
} from "../types/project";
import { codedCopy, RUNNING_HELD_CODE, runningToast } from "./debleedCopy";
import {
  PENDING_REVIEW_QUEUED_MESSAGE,
  ROOM_TONE_WAIT_MESSAGE,
} from "./pendingEditLabels";

export type BulkReviewAction = "approve" | "reject";

function pendingEdits(n: number): string {
  return n === 1 ? "1 pending edit" : `${n} pending edits`;
}

function bulkReviewDoneMessage(
  action: BulkReviewAction,
  count: number,
  outcome?: Pick<ReviewOutcome, "held">,
): string {
  const held = outcome?.held ?? [];
  if (action === "approve" && held.length > 0)
    return bulkReviewHeldMessage(count, held);
  return `${action === "approve" ? "Approved" : "Rejected"} ${pendingEdits(count)}`;
}

/** A cut Approve all left pending, with the reason the list shows. */
export type HeldCut = Readonly<{
  id: string;
  label: string;
  reason: string;
  code?: string;
}>;

export type ReviewOutcome = Readonly<
  | {
      queued: true;
      count: null;
      historyHead: null;
      held?: readonly HeldCut[];
      whenMeasuring?: Promise<boolean>;
      landing?: Promise<ReviewOutcome | null>;
    }
  | {
      queued: false;
      count: number;
      historyHead: HistoryEntryId | null;
      held?: readonly HeldCut[];
      droppedChapterTitles?: readonly string[];
    }
>;

/** The server's held reason in plain words; one it has no copy for shows as sent. */
export const heldReasonText = (reason: string) =>
  reason === "unsure_word"
    ? "It has a word we're not sure of. Check the word first, then cut."
    : reason;

/** "Applied 80, held 6" with the first two held cuts named; the rest stay in the list. */
export function bulkReviewHeldMessage(
  count: number,
  all: readonly HeldCut[],
): string {
  const running = all.find((h) => h.code === RUNNING_HELD_CODE);
  const held = all.filter((h) => h.code !== RUNNING_HELD_CODE);
  const started = running ? runningToast(running.reason) : "";
  if (running && held.length === 0)
    return count ? `Applied ${pendingEdits(count)}. ${started}` : started;
  const alone =
    all.length === 1 && !count ? codedCopy(all[0]?.code) : undefined;
  if (alone) return alone;
  const named = held
    .slice(0, 2)
    .map((h) =>
      `${h.label} is held: ${codedCopy(h.code) ?? heldReasonText(h.reason)}`.replace(
        /\.?$/,
        ".",
      ),
    )
    .join(" ");
  const more =
    held.length > 2 ? ` ${held.length - 2} more are held in the list.` : "";
  if (running && !count) return `${started} ${named}${more}`;
  return `Applied ${count}, held ${held.length}. ${named}${more}${started && ` ${started}`}`;
}

export type PendingReviewCapture = Readonly<{
  action: BulkReviewAction;
  projectPath: string;
  projectEpoch: number;
  scope: DocumentScope;
  /** A selected capture belongs to a review request containing only this edit. */
  selected: Readonly<{
    selection: Selection;
    edit: Pick<PendingEditView, "id" | "track_id" | "type" | "timebase">;
  }> | null;
}>;

export function capturePendingReview(
  action: BulkReviewAction,
  projectPath: string,
  edit?: PendingEditView,
): PendingReviewCapture {
  const state = useDawStore.getState();
  return {
    action,
    projectPath,
    projectEpoch: state.projectEpoch,
    scope: activateDocumentScope(projectPath),
    selected: edit
      ? {
          selection: state.selection,
          edit: {
            id: edit.id,
            track_id: edit.track_id,
            type: edit.type,
            timebase: edit.timebase,
          },
        }
      : null,
  };
}

function currentPendingReview(
  capture: PendingReviewCapture,
  beforeSend: boolean,
): boolean {
  const state = useDawStore.getState();
  if (
    state.projectPath !== capture.projectPath ||
    state.projectEpoch !== capture.projectEpoch ||
    !isCurrentDocumentScope(capture.scope)
  )
    return false;
  if (
    beforeSend &&
    !canReviewPendingEdit(state.projectPath, state.shareCapabilities)
  )
    return false;
  if (!capture.selected) return true;
  if (state.selection !== capture.selected.selection) return false;
  const expected = capture.selected.edit;
  const edit = state.project?.pending_edits.find(
    (item) => item.id === expected.id,
  );
  return edit
    ? edit.applied === false &&
        edit.track_id === expected.track_id &&
        edit.type === expected.type &&
        (edit.timebase ?? "source") === (expected.timebase ?? "source")
    : !beforeSend;
}

export function pendingReviewFeedback(
  action: BulkReviewAction,
  outcome: ReviewOutcome,
): {
  message: string;
  undo: HistoryEntryId | null;
  droppedChapterTitles?: readonly string[];
} | null {
  if (outcome.queued)
    return { message: PENDING_REVIEW_QUEUED_MESSAGE, undo: null };
  const started = outcome.held?.some((h) => h.code === RUNNING_HELD_CODE);
  if (action === "approve" && outcome.count === 0 && started)
    return {
      message: bulkReviewHeldMessage(0, outcome.held ?? []),
      undo: null,
    };
  return outcome.count === 0
    ? {
        message:
          action === "approve"
            ? "No pending edits were approved"
            : "No pending edits were rejected",
        undo: null,
      }
    : {
        message: bulkReviewDoneMessage(action, outcome.count, outcome),
        undo: outcome.historyHead,
        ...(outcome.droppedChapterTitles?.length
          ? { droppedChapterTitles: outcome.droppedChapterTitles }
          : {}),
      };
}

/** Say the approval is waiting, then report it once it lands in the same project. */
export function finishWhenLanded<T>(
  projectPath: string,
  landing: Promise<T | null>,
  report: (landed: T) => void,
  whenMeasuring?: Promise<boolean>,
): void {
  const { projectEpoch, announceStatus } = useDawStore.getState();
  const current = () => {
    const live = useDawStore.getState();
    return (
      live.projectPath === projectPath && live.projectEpoch === projectEpoch
    );
  };
  if (whenMeasuring) {
    void whenMeasuring.then((waiting) => {
      if (waiting && current()) announceStatus(ROOM_TONE_WAIT_MESSAGE);
    });
  } else announceStatus(ROOM_TONE_WAIT_MESSAGE);
  void landing.then((landed) => {
    if (landed && current()) report(landed);
  });
}

export function finishPendingReview(
  capture: PendingReviewCapture,
  outcome: ReviewOutcome,
): void {
  if (outcome.queued && outcome.landing) {
    finishWhenLanded(
      capture.projectPath,
      outcome.landing,
      (landed) => {
        const stayed =
          useDawStore.getState().selection === capture.selected?.selection;
        finishPendingReview(
          stayed ? capture : { ...capture, selected: null },
          landed,
        );
      },
      outcome.whenMeasuring,
    );
    if (!outcome.whenMeasuring) return;
  }
  if (!currentPendingReview(capture, false)) return;
  const feedback = pendingReviewFeedback(capture.action, outcome);
  if (!feedback) return;
  const state = useDawStore.getState();
  state.announceStatus(feedback.message, {
    undo: feedback.undo,
    ...(feedback.droppedChapterTitles?.length
      ? { droppedChapterTitles: feedback.droppedChapterTitles }
      : {}),
  });
  const selected = capture.selected;
  const after = useDawStore.getState();
  if (
    !outcome.queued &&
    selected &&
    after.selection === selected.selection &&
    (outcome.count > 0 ||
      !after.project?.pending_edits.some(
        (edit) => edit.id === selected.edit.id,
      ))
  )
    after.setSelection(null, null);
}
