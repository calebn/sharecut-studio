import {
  type HostRevoked,
  type RestoreRefusalCode,
  restoreHostRoom,
  restoreHostShare,
  restoreRefusal,
  revokeHostRoom,
  revokeHostShare,
} from "../../api";
import type { ReverseAction } from "../../state/types";
import type { Ending } from "./shareVisit";

export async function revokeEndingTarget(
  path: string,
  target: Ending,
): Promise<HostRevoked> {
  return target.kind === "link"
    ? revokeHostShare(path, target.token, { restorable: true })
    : revokeHostRoom(path, target.sessionId, { restorable: true });
}

export async function restoreEndingTarget(
  path: string,
  target: Ending,
  liftEnded: (sessionId: string) => void,
): Promise<void> {
  if (target.kind === "link") {
    await restoreHostShare(path, target.token);
    return;
  }
  await restoreHostRoom(path, target.sessionId);
  liftEnded(target.sessionId);
}

export function buildShareUndoReverse({
  copy,
  what,
  projectPath,
  projectEpoch,
  dwellMs,
  restore,
  onSettled,
  relist,
}: {
  copy: UndoCopy;
  what: "link" | "room";
  projectPath: string;
  projectEpoch: number;
  dwellMs: number;
  restore: () => Promise<void>;
  onSettled?: () => void;
  relist: () => void;
}): ReverseAction {
  return {
    done: copy.restored,
    ...(copy.undoAriaLabel ? { undoAriaLabel: copy.undoAriaLabel } : {}),
    share: {
      projectPath,
      projectEpoch,
      deadline: Date.now() + dwellMs,
    },
    run: async () => {
      try {
        await restore();
      } catch (err) {
        const code = restoreRefusal(err);
        if (code === null) throw err;
        return refusalCopy(code, what);
      } finally {
        onSettled?.();
      }
      relist();
      return true;
    },
  };
}

/** What the toast says about one ended link or room, and what Undo brings back. */
export type UndoCopy = {
  ended: string;
  restored: string;
  undoAriaLabel?: string;
};

export const LINK_UNDO: UndoCopy = {
  ended: "Link stopped.",
  restored: "Link restored.",
};

export const LISTEN_UPDATE_UNDO: UndoCopy = {
  ended: "Link now plays the latest export.",
  restored: "Link restored to the earlier export.",
  undoAriaLabel: "Undo link update",
};

export const ROOM_UNDO: UndoCopy = {
  ended: "Room ended.",
  restored: "Room restored.",
};

/**
 * The room's toast copy. `notRestorable` counts ended links Undo will not bring back (those
 * the server holds no row to restore); 0 is the plain copy.
 */
export function roomUndoCopy(notRestorable: number): UndoCopy {
  if (!(notRestorable > 0)) return ROOM_UNDO;
  const one = notRestorable === 1;
  return {
    ended: `Room ended. ${one ? "1 link" : `${notRestorable} links`} can't be restored by Undo.`,
    restored: one
      ? "Room restored. 1 link stays ended; send a new invite."
      : `Room restored. ${notRestorable} links stay ended; send new invites.`,
  };
}

/** The toast leaves this much before the server stops honoring Undo. */
const UNDO_MARGIN_MS = 500;

/** How long the toast stays up for the window the server gave, or null when there is no time left to offer Undo. */
export function undoDwellMs(restoreMs: number | null): number | null {
  if (restoreMs === null) return null;
  const dwell = restoreMs - UNDO_MARGIN_MS;
  return dwell > 0 ? dwell : null;
}

/** Why Undo was refused, in the words of the thing that stayed ended. */
export function refusalCopy(
  code: RestoreRefusalCode,
  what: "link" | "room",
): string {
  switch (code) {
    case "restore_window_closed":
      return "Too late to undo.";
    case "share_expired":
      return "This link had already expired, so it stays stopped.";
    case "record_room_conflict":
      return "Another room is live, so this one stays ended.";
    case "listen_conflicts":
      return "Another listen link is already live, so this link stays ended.";
    case "share_not_found":
    case "record_room_not_found":
      return `That ${what} is already gone, so there is nothing to undo.`;
  }
}
