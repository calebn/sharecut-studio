import { redoHistory, undoHistory } from "../api";
import {
  type DocumentScope,
  documentScope,
  isCurrentDocumentScope,
  ownCommandHead,
  retireOwnCommandHead,
} from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import {
  documentActivityBusy,
  editSavesInFlight,
  headLandedSince,
  savesLandedMark,
} from "../state/documentSendOrder";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import {
  ApiError,
  errorMessage,
  HISTORY_REFUSAL_CODES,
  HISTORY_STALE_CODE,
} from "../utils/apiError";
import { historyStepOf, undoStepLabel } from "../utils/historyStepLabel";
import { toastCopy } from "../utils/toastCatalog";
import { movedText } from "../utils/undoneText";
import { execute, registerCommand } from "./execute";
import { historyRoleRefusal } from "./historyAvailability";
import { knownHead, ownHeadForDisplay } from "./historyHead";
import { registerHistoryRestoreCommands } from "./historyRestore";
import { restoreConsumedRange } from "./rangeUndo";
import { flushPendingMix } from "./trackMix";
import type { ExecuteResult } from "./types";
import { queueMove, runsAfterSaveCopy } from "./undoWait";

const FAILED_COPY = {
  undo: "Undo did not run.",
  redo: "Redo did not run.",
} as const;

const NO_HEAD = "Open a project first.";

/**
 * This tab's own undo/redo moves (Mod+Z, Mod+Shift+Z, the History tab, the
 * toast Undo, the phone two-finger tap). They run one at a time: a press made
 * while an earlier one is in flight waits for its reply and expects the head
 * that reply returned. The tab's own undo moved the head; that is not someone
 * else's change, so it must not make the next press stale.
 */
const moves: {
  /** The last queued move; settles with the head it left (null: none). */
  tail: {
    scope: DocumentScope;
    landed: Promise<HistoryEntryId | null>;
  } | null;
} = { tail: null };

/**
 * Undo or redo, guarded by the history head the person saw. A toast passes its
 * own change (`expectedHeadId`); other callers send the head this tab knows,
 * read after flushing its pending mix edits, or, behind an earlier move of
 * this tab, the head that move landed on. A press also waits behind the edit
 * saves this tab had in flight when it was made, and expects the head the
 * latest of this tab's own commands left, so Undo reverts the edit the person
 * just made. The wait has no cutoff of its own, because a press that gave up
 * would be a lost tap; every save ends by its own transport timeout. A peer
 * edit that arrives while a press waits its turn is never adopted: the server
 * refuses (`history_stale`) instead of reverting an edit the person had not
 * seen.
 */
function moveHistory(
  action: "undo" | "redo",
  projectPath: string,
  args: Record<string, unknown>,
): Promise<ExecuteResult> {
  const roleRefusal = historyRoleRefusal(useDawStore.getState(), action);
  if (roleRefusal !== null) {
    return Promise.resolve({ status: "disabled", reason: roleRefusal });
  }
  const explicit = parseHistoryEntryId(args.expectedHeadId);
  const scope = documentScope();
  const ahead =
    moves.tail?.scope.path === projectPath &&
    isCurrentDocumentScope(moves.tail.scope)
      ? moves.tail.landed
      : null;
  const shownAtPress = useDawStore.getState().project?.history.head_id ?? null;
  const ownAtPress = ownHeadForDisplay(projectPath, shownAtPress);
  const landedAtPress = savesLandedMark(projectPath);
  const savesAhead = editSavesInFlight(projectPath);
  const queued = documentActivityBusy(projectPath)
    ? queueMove(projectPath, action, explicit)
    : null;
  let waitingToast: number | null = null;
  if (queued) {
    const daw = useDawStore.getState();
    daw.announceStatus(
      runsAfterSaveCopy(action),
      explicit ? { toast: false } : undefined,
    );
    waitingToast = explicit
      ? null
      : (useDawStore.getState().feedbackToast?.id ?? null);
  }
  let settle: (landed: HistoryEntryId | null) => void = () => {};
  const tail = {
    scope,
    landed: new Promise<HistoryEntryId | null>((resolve) => {
      settle = resolve;
    }),
  };
  moves.tail = tail;

  const run = async (): Promise<ExecuteResult> => {
    let landed: HistoryEntryId | null = null;
    try {
      const refuse = (
        reason: string = toastCopy(
          action === "undo" ? "feedback.undoStale" : "feedback.redoStale",
        ),
      ): ExecuteResult => {
        queued?.drop(reason);
        const standing = useDawStore.getState().feedbackToast;
        useDawStore
          .getState()
          .announceStatus(
            reason,
            queued && standing?.undo && standing.undo !== explicit
              ? { toast: false, tone: "error" }
              : { tone: "error" },
          );
        return {
          status: "disabled",
          reason,
          told: true,
        };
      };
      const refuseObsolete = (): ExecuteResult | null =>
        isCurrentDocumentScope(scope) ? null : refuse();
      const aheadLanded = ahead ? await ahead : null;
      const afterMove = refuseObsolete();
      if (afterMove) return afterMove;
      await savesAhead;
      const afterSave = refuseObsolete();
      if (afterSave) return afterSave;
      await flushPendingMix();
      const afterMix = refuseObsolete();
      if (afterMix) return afterMix;
      const shown = useDawStore.getState().project?.history.head_id ?? null;
      const observation = ownCommandHead(scope, shown);
      const expectedHeadId =
        explicit ??
        headLandedSince(projectPath, landedAtPress, scope) ??
        aheadLanded ??
        ownAtPress?.head ??
        (ahead ? shownAtPress : knownHead(projectPath));
      if (expectedHeadId === null) {
        return { status: "disabled", reason: NO_HEAD };
      }
      // Named now: the answer can come after the project it changed.
      const before = useDawStore.getState().project;
      try {
        landed = await (action === "undo" ? undoHistory : redoHistory)(
          projectPath,
          { expectedHeadId, scope },
        );
      } catch (e) {
        if (e instanceof ApiError && HISTORY_REFUSAL_CODES.has(e.code)) {
          return e.code === HISTORY_STALE_CODE ? refuse() : refuse(e.message);
        }
        throw e;
      }
      queued?.fire();
      if (waitingToast !== null)
        useDawStore.getState().dismissFeedbackToast(waitingToast);
      if (landed !== null) retireOwnCommandHead(observation);
      if (action === "undo") {
        restoreConsumedRange(projectPath, expectedHeadId);
        useDawStore.getState().clearLandedCut();
      }
      if (!explicit)
        sayMoved(
          action,
          action === "undo" ? expectedHeadId : landed,
          action === "undo"
            ? before?.history.head_id === expectedHeadId
              ? undoStepLabel(before)
              : historyStepOf(before, expectedHeadId)
            : historyStepOf(before, landed),
        );
      return { status: "ok" };
    } finally {
      queued?.drop(FAILED_COPY[action]);
      if (moves.tail === tail) moves.tail = null;
      settle(landed);
    }
  };
  return run();
}

/** Tell a screen reader what a key press took back, unless the edit's own message will say so. */
function sayMoved(
  action: "undo" | "redo",
  entry: HistoryEntryId | null,
  step: string | undefined,
): void {
  const daw = useDawStore.getState();
  const toast = daw.feedbackToast;
  const spokenBy =
    toast && toast.tone !== "error"
      ? (toast.merged?.entries.at(-1) ??
        toast.undo ??
        toast.lapsed?.entries.at(-1))
      : null;
  if (action === "undo" && entry !== null && spokenBy === entry) return;
  daw.announceStatus(
    movedText(action === "undo" ? "Undone" : "Redone", step ?? ""),
    { toast: false },
  );
}

export function _resetHistoryMovesForTests(): void {
  moves.tail = null;
}

export function registerHistoryCommands(): void {
  registerHistoryRestoreCommands();
  registerCommand("history.undo", (args, ctx) =>
    moveHistory("undo", ctx.projectPath, args),
  );
  registerCommand("history.redo", (args, ctx) =>
    moveHistory("redo", ctx.projectPath, args),
  );
}

const HISTORY_LABEL = { undo: "Undo", redo: "Redo" } as const;

/**
 * Runs Undo or Redo from a control or gesture. A failure is announced
 * ("Undo failed: …"), never dropped. A refusal that is already a sentence is
 * announced as it is, the same words the key press speaks. `dispatch` is `execute` (keyboard-style
 * gates) unless the caller passes the pointer bridge.
 */
export function runHistoryAction(
  action: keyof typeof HISTORY_LABEL,
  dispatch: (id: string) => Promise<ExecuteResult> = (id) => execute(id),
): void {
  const announce = (message: string) =>
    useDawStore.getState().announceStatus(message, { tone: "error" });
  const report = (reason: string) =>
    announce(toastCopy("action.failed", HISTORY_LABEL[action], reason));
  void dispatch(`history.${action}`)
    .then((result) => {
      if (result.status === "ok") return;
      if (result.status === "disabled") {
        if (!result.told && result.reason.trim()) announce(result.reason);
        return;
      }
      report("unavailable");
    })
    .catch((error: unknown) => report(errorMessage(error)));
}
