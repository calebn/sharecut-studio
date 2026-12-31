import { useCallback, useEffect, useRef, useState } from "react";
import { executePointerCommand } from "../../commands/pointer";
import {
  OPEN_REVIEW_ATTENTION_EVENT,
  REVIEW_ATTENTION_ID,
} from "../../review/reviewQueueModel";
import {
  refreshOfflineAttention,
  selectRecoveryOutcome,
  useOfflineAttention,
} from "../../services/offlineQueue/offlineAttention";
import { requestHostDrainLazy } from "../../services/offlineQueue/requestDrainLazy";
import { isShareProjectKey, shareTokenFromKey } from "../../shareMode";
import { useEditHold } from "../../state/editHold";
import { useHostCause } from "../../state/hostReach";
import { useReadsSavedCopy } from "../../state/savedCopy";
import { useStorageHealth } from "../../state/storageHealth";
import { useDaw } from "../../state/useDaw";
import { useDocumentBusy } from "../../state/useDocumentBusy";
import { latestSaveOutcome, type SaveState, saveStateOf } from "./saveState";

export type SaveAttention =
  { kind: "passive" } | { kind: "button"; activate: () => void };

const FOCUS_FRAMES = 30;

export const RETRY_HOLD_MS = 800;

function focusWhenMounted(id: string, frames = FOCUS_FRAMES) {
  const target = document.getElementById(id);
  if (target) target.focus();
  else if (frames > 0) {
    // On a phone the group sits in the queue sheet, which the stage opens on this request.
    window.dispatchEvent(new Event(OPEN_REVIEW_ATTENTION_EVENT));
    requestAnimationFrame(() => focusWhenMounted(id, frames - 1));
  }
}

/** Opens Review and focuses the Needs attention group, where every attention row lives. */
function focusAttention() {
  void executePointerCommand("stage.review").then(() =>
    focusWhenMounted(REVIEW_ATTENTION_ID),
  );
}

/**
 * The project's save state from the sends this tab has in flight and the
 * offline queue and conflicts the Needs attention rows list. A share guest's
 * queue is the edits waiting to reach the host; a guest reading the saved copy
 * is unreachable.
 */
export function useSaveState(): {
  state: SaveState | null;
  attention: SaveAttention;
  retriesInPlace: boolean;
} {
  const projectPath = useDaw((s) => s.projectPath);
  const guest = isShareProjectKey(projectPath);
  const unreachable = useReadsSavedCopy();
  const busy = useDocumentBusy(projectPath);
  const token = shareTokenFromKey(projectPath);
  const hostCause = useHostCause(token);
  const editHold = useEditHold(token);
  const attention = useOfflineAttention(projectPath || null);
  const storage = useStorageHealth();
  const [retrying, setRetrying] = useState(false);
  const holdTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(holdTimer.current), []);
  const realState = !projectPath
    ? null
    : saveStateOf({
        busy,
        pending: attention.pending + attention.waitingPosts,
        guest,
        conflicts: attention.conflicts,
        unreachable,
        away: unreachable ? null : hostCause,
        // A pause holds no comments, so a comment on its way is not held by it.
        hold: editHold === "paused" && !attention.pending ? null : editHold,
        unreadable:
          attention.status === "unreadable" || attention.status === "retrying",
        loaded: attention.loaded,
        settling: attention.settling,
        storage,
      });
  const state: SaveState | null = retrying ? { kind: "saving" } : realState;
  const latest = latestSaveOutcome(attention.conflicts);
  const showsDismissedOutcome = latest?.dismissed && latest.kind === "unknown";

  useEffect(() => {
    if (attention.recoverySelection) {
      focusAttention();
    }
  }, [attention.recoverySelection]);

  const sendsAgainInPlace =
    realState?.kind === "unknown" &&
    realState.recovery === "retry-same-command" &&
    !guest &&
    !showsDismissedOutcome &&
    !!projectPath;

  const retryInPlace = useCallback(() => {
    if (holdTimer.current !== undefined || !projectPath) return;
    setRetrying(true);
    holdTimer.current = window.setTimeout(() => {
      holdTimer.current = undefined;
      setRetrying(false);
    }, RETRY_HOLD_MS);
    requestHostDrainLazy(projectPath);
  }, [projectPath]);

  return {
    state,
    retriesInPlace: sendsAgainInPlace,
    attention:
      realState?.kind === "failed" && realState.cause === "unreadable"
        ? projectPath
          ? {
              kind: "button",
              activate: () => refreshOfflineAttention(projectPath),
            }
          : { kind: "passive" }
        : sendsAgainInPlace
          ? {
              kind: "button",
              activate: retryInPlace,
            }
          : {
              kind: "button",
              activate: () => {
                if (projectPath && latest && showsDismissedOutcome) {
                  selectRecoveryOutcome(projectPath, latest);
                }
                focusAttention();
              },
            },
  };
}
