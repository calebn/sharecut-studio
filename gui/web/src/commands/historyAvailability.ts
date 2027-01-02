import { hasDocumentDrafts } from "../document/pendingDrafts";
import { canApplyPass12 } from "../shareMode";
import { documentActivityBusy } from "../state/documentSendOrder";
import { HISTORY_PREVIEW_REASON } from "../state/historyPreviewSlice";
import type { DawStore } from "../state/types";
import { ownHeadForDisplay } from "./historyHead";

export type HistoryMoveAvailability =
  | { ok: true }
  /** `quiet`: the move has nothing to do, which is no failure to report as one. */
  | { ok: false; reason: string; quiet?: true };

export type HistoryAvailability = {
  undo: HistoryMoveAvailability;
  redo: HistoryMoveAvailability;
  restore: HistoryMoveAvailability;
  saveSnapshot: HistoryMoveAvailability;
};

export const HOST_ONLY_GO_BACK =
  "Only the host can go back to an earlier point or save a snapshot.";

const NEEDS_EDITOR = {
  undo: "Undo needs Editor access",
  redo: "Redo needs Editor access",
} as const;

const NOTHING = {
  host: { undo: "Nothing to undo", redo: "Nothing to redo" },
  guest: {
    undo: "There is nothing of yours to undo.",
    redo: "There is nothing of yours to redo.",
  },
} as const;

function editUnsaved(projectPath: string): boolean {
  return documentActivityBusy(projectPath) || hasDocumentDrafts();
}

/** The role check alone: a toast's Undo runs without the head flags. */
export function historyRoleRefusal(
  s: HistoryState,
  action: "undo" | "redo",
): string | null {
  return canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)
    ? null
    : NEEDS_EDITOR[action];
}

export function historyRestoreRefusal(s: HistoryState): string | null {
  if (s.guestMode != null) return HOST_ONLY_GO_BACK;
  return s.project ? null : "Open a project first.";
}

type HistoryState = Pick<
  DawStore,
  "project" | "projectPath" | "guestMode" | "shareCapabilities"
> &
  Partial<Pick<DawStore, "historyPreview">>;

/**
 * The one answer to "can this tab Undo or Redo right now". The keys, palette
 * rows, two-finger tap, header, Inspector sheet and History tab all read it.
 * A save in flight counts for Undo in every role: it will be this person's own
 * step by the time the press runs.
 */
export function historyAvailability(s: HistoryState): HistoryAvailability {
  const hostOnly = historyRestoreRefusal(s);
  const restore: HistoryMoveAvailability =
    hostOnly === null ? { ok: true } : { ok: false, reason: hostOnly };
  if (s.historyPreview != null) {
    const viewing = { ok: false, reason: HISTORY_PREVIEW_REASON } as const;
    return { undo: viewing, redo: viewing, restore, saveSnapshot: restore };
  }
  if (historyRoleRefusal(s, "undo") !== null) {
    return {
      undo: { ok: false, reason: NEEDS_EDITOR.undo },
      redo: { ok: false, reason: NEEDS_EDITOR.redo },
      restore,
      saveSnapshot: restore,
    };
  }
  const words = s.guestMode != null ? NOTHING.guest : NOTHING.host;
  const history = s.project?.history;
  const own = history && ownHeadForDisplay(s.projectPath, history.head_id);
  const canUndo =
    (own?.canUndo ?? history?.can_undo ?? false) || editUnsaved(s.projectPath);
  const canRedo = history?.can_redo ?? false;
  return {
    undo: canUndo
      ? { ok: true }
      : { ok: false, reason: words.undo, quiet: true },
    redo: canRedo
      ? { ok: true }
      : { ok: false, reason: words.redo, quiet: true },
    restore,
    saveSnapshot: restore,
  };
}
