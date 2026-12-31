import type { Dispatch, SetStateAction } from "react";
import {
  acceptSessionSuggestionCommand,
  applySuggestedActions,
  approveEdits,
  correctTranscriptWord,
  loadTranscriptCheck,
  rejectEdits,
  replyDroppedChapters,
  replyHistoryHead,
  skipSessionSuggestionCommand,
} from "../../api";
import {
  playPendingPreview,
  playSessionPreview,
} from "../../audio/pendingPreview";
import { playSpan } from "../../commands/playSpan";
import { executePointerCommand } from "../../commands/pointer";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { currentDocumentSeq } from "../../document/cursor";
import { REFINE_GATE_GUI_MESSAGE } from "../../inspector/TranscriptRefineRecovery";
import type { DecisionPlan } from "../../review/advance";
import {
  CHECK_ID,
  editIdOf,
  pickupConfirmation,
  sessionIdOf,
  sessionItemId,
  sessionStartSec,
  takeToPlace,
  type WordTarget,
} from "../../review/reviewItems";
import type { ReviewIntent, ReviewItem } from "../../review/reviewQueueModel";
import { itemVerb } from "../../review/reviewQueueModel";
import {
  markTranscriptCheckDone,
  waiveTranscriptCheckStatus,
} from "../../review/transcriptCheckCache";
import { useDawStore } from "../../state/dawStore";
import type { AuditionSide } from "../../system/auditionWindow";
import type {
  HistoryEntryId,
  PendingEditView,
  SessionSuggestionView,
  TranscriptCheckStatus,
} from "../../types/project";
import {
  ApiError,
  errorMessage,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "../../utils/apiError";
import { PENDING_REVIEW_QUEUED_MESSAGE } from "../../utils/pendingEditLabels";
import type { HeldCut } from "../../utils/pendingReviewPass";
import { toastCopy } from "../../utils/toastCatalog";
import {
  openEditAt,
  openEditOnPending,
  selectReviewWord,
} from "./handoffSelection";
import {
  CHANGED_MESSAGE,
  CLOSER_LOOK,
  OPEN_CHECK,
  PICKUP_HANDLED,
  PICKUP_UNEXPECTED,
  WAIVE_NOTE,
  WORD_LOADING_REASON,
} from "./reviewQueueCopy";

export const HEAR_PAD_SEC = 2;

export const changedMessage = (error: unknown) =>
  error instanceof ApiError && error.code === "transcript_changed"
    ? CHANGED_MESSAGE
    : undefined;

/** The sign-off History steps one decision recorded, around its edit. */
export type Wrote = {
  /** "Cut anyway", recorded before the edit. */
  waived?: HistoryEntryId | null;
  /** The check marked after the word edit. */
  signed?: HistoryEntryId | null;
};

/** One toast Undo takes back every step of a decision, newest first. */
export function undoSteps(
  { waived, signed }: Wrote,
  edit: HistoryEntryId | null,
): { undo: HistoryEntryId | null; undoBefore: HistoryEntryId[] } {
  const [undo = null, ...undoBefore] = [
    ...new Set([signed, edit, waived].filter((id) => id != null)),
  ];
  return { undo, undoBefore };
}

export type Reply = {
  queued: boolean;
  count: number | null;
  historyHead: HistoryEntryId | null;
  held?: readonly HeldCut[];
  loweredToLeave?: number;
  droppedChapterTitles?: readonly string[];
  whenMeasuring?: Promise<boolean>;
  landing?: Promise<Reply | null>;
};

export async function sendReviewDecision({
  path,
  epoch,
  intent,
  ids,
  items,
  word,
  check,
  fingerprint,
  wrote = {},
}: {
  path: string;
  epoch: number;
  intent: ReviewIntent;
  ids: string[];
  items: readonly ReviewItem[];
  word?: { target: WordTarget; text: string };
  check?: boolean;
  fingerprint?: string;
  wrote?: Wrote;
}): Promise<Reply | void | null> {
  if (intent.waive) {
    const waived = await waiveTranscriptCheckStatus(
      path,
      epoch,
      intent.waive.note || WAIVE_NOTE,
    );
    wrote.waived = replyHistoryHead(waived);
  }
  if (word) {
    const { target, text } = word;
    const historyHead = await correctTranscriptWord(
      path,
      target.trackId,
      target.wordIndex,
      text,
      target.text,
      target.sourceId,
    );
    return { queued: false, count: null, historyHead } satisfies Reply;
  }
  if (ids.length === 0) {
    if (check) {
      const marked = await markTranscriptCheckDone(
        path,
        epoch,
        undefined,
        fingerprint,
      );
      wrote.signed = replyHistoryHead(marked);
    }
    return;
  }
  if (intent.result === "kept") return rejectEdits(path, ids);
  const item = items.find((i) => i.id === intent.ids[0]);
  if (ids.length === 1 && item && itemVerb(item) === "lower") {
    const lowered = ({
      held,
      landing,
      ...rest
    }: Awaited<ReturnType<typeof applySuggestedActions>>): Reply => {
      const pending = useDawStore.getState().project?.pending_edits;
      return {
        ...rest,
        held: (held ?? []).map((id) => ({
          id,
          label: pending?.find((e) => e.id === id)?.label ?? "A suggestion",
          reason: CLOSER_LOOK,
        })),
        count: null,
        ...(landing ? { landing: landing.then((o) => o && lowered(o)) } : {}),
      };
    };
    return lowered(await applySuggestedActions(path, ids));
  }
  return approveEdits(
    path,
    ids,
    true,
    true,
    intent.group || ids.length > 1 ? { skipUnsure: true } : undefined,
  );
}

export async function settleTranscriptCheck({
  path,
  epoch,
  seen,
  closes,
  changed,
  complete,
  wrote,
  guest,
  revert,
}: {
  path: string;
  epoch: number;
  seen: TranscriptCheckStatus | null;
  closes: boolean;
  changed: boolean;
  complete: boolean;
  wrote: Wrote;
  guest: boolean;
  revert: (ids: readonly string[]) => void;
}): Promise<string | false | undefined> {
  if (closes) {
    if (!complete) {
      revert([CHECK_ID]);
      return OPEN_CHECK;
    }
    try {
      const next = await markTranscriptCheckDone(
        path,
        epoch,
        undefined,
        (await loadTranscriptCheck(path)).fingerprint,
      );
      wrote.signed = replyHistoryHead(next);
    } catch (error) {
      revert([CHECK_ID]);
      useDawStore
        .getState()
        .announceStatus(
          changedMessage(error) ?? errorMessage(error, undefined, { guest }),
          {
            tone: "error",
          },
        );
      return false;
    }
  } else if (changed && seen?.clear) {
    try {
      if (seen.status === "done")
        wrote.signed = replyHistoryHead(
          await markTranscriptCheckDone(
            path,
            epoch,
            undefined,
            (await loadTranscriptCheck(path)).fingerprint,
          ),
        );
      else if (seen.status === "waived")
        wrote.signed = replyHistoryHead(
          await waiveTranscriptCheckStatus(
            path,
            epoch,
            seen.notes || WAIVE_NOTE,
          ),
        );
    } catch (error) {
      return `The transcript check could not be kept. ${changedMessage(error) ?? "Mark it checked again."}`;
    }
  }
}

/** Accept or Skip one staged record session; a held replace asks before it goes ahead. */
export async function decideSessionPickup({
  intent,
  plan,
  suggestionId,
  guest,
  refreshStatus,
  revert,
  setAskedPickups,
  settled,
  stageRef,
}: {
  intent: ReviewIntent;
  plan: DecisionPlan;
  suggestionId: string;
  guest: boolean;
  refreshStatus: () => Promise<unknown>;
  revert: (ids: readonly string[], from?: string | null) => void;
  setAskedPickups: Dispatch<SetStateAction<ReadonlyMap<string, string>>>;
  settled: { current: Map<string, { head: HistoryEntryId; seq: number }> };
  stageRef: { current: HTMLDivElement | null };
}) {
  const { projectPath: path, projectEpoch: epoch } = useDawStore.getState();
  const { announceStatus: say } = useDawStore.getState();
  const current = () => {
    const s = useDawStore.getState();
    return s.projectPath === path && s.projectEpoch === epoch;
  };
  const itemId = sessionItemId(suggestionId);
  const row = useDawStore
    .getState()
    .project?.session_suggestions?.find((s) => s.id === suggestionId);
  if (!row && intent.result !== "kept") {
    // Another client handled it: the take the user saw is unknown, so send nothing.
    revert(plan.decidedIds, plan.selectedId);
    say(PICKUP_HANDLED, { tone: "error" });
    void refreshDocumentProject(path).catch(() => null);
    return false;
  }
  try {
    const takeIndex = row ? takeToPlace(row) : undefined;
    const reply =
      intent.result === "kept"
        ? await skipSessionSuggestionCommand(path, suggestionId)
        : await acceptSessionSuggestionCommand(path, suggestionId, {
            ...(takeIndex === undefined ? {} : { takeIndex }),
            overrideAudioChecks: intent.override === true,
          });
    if (!current()) return;
    const tracks = useDawStore.getState().project?.tracks ?? [];
    const ask = pickupConfirmation(reply, tracks);
    if (reply.needs_confirmation != null) {
      revert(plan.decidedIds, plan.selectedId);
      if (!ask) {
        say(PICKUP_UNEXPECTED, { tone: "error" });
        return false;
      }
      setAskedPickups((prev) => new Map(prev).set(itemId, ask));
      return false;
    }
    setAskedPickups((prev) => {
      if (!prev.has(itemId)) return prev;
      const next = new Map(prev);
      next.delete(itemId);
      return next;
    });
    if (reply.queued === true) return say(PENDING_REVIEW_QUEUED_MESSAGE);
    const historyHead = replyHistoryHead(reply);
    if (historyHead)
      settled.current.set(itemId, {
        head: historyHead,
        seq: currentDocumentSeq(),
      });
    say(plan.message, {
      undo: historyHead,
      droppedChapterTitles: replyDroppedChapters(reply),
      onUndone: () => {
        revert(plan.decidedIds);
        stageRef.current?.focus({ preventScroll: true });
      },
      returnFocus: () => stageRef.current,
    });
    return true;
  } catch (error) {
    revert(plan.decidedIds, plan.selectedId);
    if (!current()) return false;
    const gate =
      error instanceof ApiError &&
      error.code === TRANSCRIPT_REFINE_REQUIRED_CODE;
    if (gate) void refreshStatus();
    say(
      gate
        ? REFINE_GATE_GUI_MESSAGE
        : errorMessage(error, undefined, { guest }),
      {
        tone: "error",
      },
    );
    return false;
  }
}

export async function hearReviewItem({
  id,
  side,
  projectPath,
  guest,
  sessions,
  wordDisabledReason,
  currentWord,
}: {
  id: string;
  side: AuditionSide;
  projectPath: string;
  guest: boolean;
  sessions: readonly SessionSuggestionView[] | undefined;
  wordDisabledReason: string | undefined;
  currentWord: (id: string) => WordTarget | undefined;
}): Promise<void> {
  const { announceStatus } = useDawStore.getState();
  if (id.startsWith("word:")) {
    const word = currentWord(id);
    if (!word) {
      announceStatus(wordDisabledReason ?? WORD_LOADING_REASON);
      return;
    }
    const { at, endSec } = word;
    if (at === null)
      return announceStatus(toastCopy("review.wordNotOnTimeline"), {
        tone: "error",
      });
    const r = playSpan(at, endSec ?? at, HEAR_PAD_SEC);
    if (r.status === "disabled") announceStatus(r.reason, { tone: "error" });
    return;
  }
  const suggestionId = sessionIdOf(id);
  if (suggestionId) {
    const row = sessions?.find((s) => s.id === suggestionId);
    const takeIndex = row ? takeToPlace(row) : undefined;
    const outcome = await playSessionPreview(
      projectPath,
      suggestionId,
      side === "A" ? "current" : "suggested",
      {
        padSec: HEAR_PAD_SEC + 1,
        side,
        ...(takeIndex === undefined ? {} : { takeIndex }),
      },
    );
    if (outcome.status === "disabled")
      announceStatus(outcome.reason, { tone: "error" });
    return;
  }
  const editId = editIdOf(id);
  if (!editId) return;
  const mode = side === "A" ? "current" : "suggested";
  const outcome = await playPendingPreview(projectPath, editId, mode, {
    padSec: 3,
    ...(guest ? {} : { side }),
  });
  if (outcome.status === "disabled")
    useDawStore.getState().announceStatus(outcome.reason, { tone: "error" });
}

export async function openReviewItemInEdit({
  id,
  sessions,
  pending,
  wordDisabledReason,
  currentWord,
}: {
  id: string;
  sessions: readonly SessionSuggestionView[] | undefined;
  pending: readonly PendingEditView[] | undefined;
  wordDisabledReason: string | undefined;
  currentWord: (id: string) => WordTarget | undefined;
}) {
  if (id.startsWith("word:")) {
    const word = currentWord(id);
    if (!word) {
      useDawStore
        .getState()
        .announceStatus(wordDisabledReason ?? WORD_LOADING_REASON);
      return;
    }
    const state = useDawStore.getState();
    await selectReviewWord(word);
    const request = state.requestEditWordReveal({
      trackId: word.trackId,
      sourceId: word.sourceId,
      wordIndex: word.wordIndex,
    });
    state.setPendingScriptShow(true);
    return executePointerCommand("stage.edit", { surface: "text" }).then(
      (result) => {
        if (result.status !== "ok") {
          useDawStore.getState().consumeEditWordReveal(request);
          useDawStore.getState().setPendingScriptShow(false);
        } else
          useDawStore
            .getState()
            .requestSelectionReveal({ shownOn: ["script"] });
        return result;
      },
      (error: unknown) => {
        useDawStore.getState().consumeEditWordReveal(request);
        useDawStore.getState().setPendingScriptShow(false);
        throw error;
      },
    );
  }
  const suggestionId = sessionIdOf(id);
  if (suggestionId) {
    const row = sessions?.find((s) => s.id === suggestionId);
    const at = row ? sessionStartSec(row) : null;
    return openEditAt(at);
  }
  const editId = editIdOf(id);
  const edit = pending?.find((e) => e.id === editId);
  if (!editId || !edit) return;
  return openEditOnPending(editId, edit.track_id);
}
