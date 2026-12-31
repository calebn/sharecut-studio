import { useMemo } from "react";
import { runPointerCommand } from "../../commands/pointer";
import { PLAY_DENIED_REASON } from "../../commands/rangeActions";
import { copyText } from "../../record";
import {
  attentionRowsOf,
  type ReviewAttention,
} from "../../review/reviewQueueModel";
import { requestHostDrain } from "../../services/offlineQueue/drainOfflineQueue";
import {
  dismissAllConflicts,
  refreshOfflineAttention,
  useOfflineAttention,
} from "../../services/offlineQueue/offlineAttention";
import {
  hasShareCapability,
  isShareProjectKey,
  shareTokenFromKey,
} from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { HOLD_TEXT, useEditHold } from "../../state/editHold";
import { toastCopy } from "../../utils/toastCatalog";
import { conflictRowActions } from "./conflictRowActions";
import { useGuestPostsAttention } from "./useGuestPostsAttention";

/** The project's unsent and unapplied offline edits as the Review queue's Needs attention rows. */
export function useReviewAttention(
  projectPath: string,
): ReviewAttention | undefined {
  const saved = useOfflineAttention(projectPath || null);
  const posts = useGuestPostsAttention(projectPath);
  const hold = useEditHold(shareTokenFromKey(projectPath));
  const canHear = useDawStore((s) =>
    hasShareCapability(s.shareCapabilities, "play"),
  );
  return useMemo<ReviewAttention | undefined>(() => {
    if (!projectPath) return undefined;
    const share = isShareProjectKey(projectPath);
    const active = saved.conflicts.filter((conflict) => !conflict.dismissed);
    return {
      pending: saved.pending,
      pendingNote: hold ? HOLD_TEXT[hold] : undefined,
      guest: share,
      rows: attentionRowsOf(
        saved.recoverySelection ? [...active, saved.recoverySelection] : active,
        share,
      ),
      unreadable: saved.status === "unreadable" || saved.status === "retrying",
      dismissFailed: saved.status === "dismiss-failed",
      checking:
        saved.status === "checking" ||
        saved.status === "retrying" ||
        saved.status === "dismissing",
      canDismiss: active.length > 0,
      refineWaiverProject: share ? undefined : projectPath,
      posts,
      suggestionActions: share
        ? {
            ...conflictRowActions(projectPath),
            hearBlocked: canHear ? undefined : PLAY_DENIED_REASON,
          }
        : undefined,
      onDismissAll: () => dismissAllConflicts(projectPath),
      onRetry: () => refreshOfflineAttention(projectPath),
      onCopyTyped: (text) => {
        const say = useDawStore.getState().announceStatus;
        copyText(text).then(
          () => say(toastCopy("deliver.copied", "your text")),
          () =>
            say(toastCopy("deliver.copyFailed", "your text"), {
              tone: "error",
            }),
        );
      },
      onSendNow: share
        ? undefined
        : () => {
            void requestHostDrain(projectPath);
          },
      onInspectHistory: share
        ? undefined
        : () => runPointerCommand("stage.edit", { sheet: "history" }),
    };
  }, [projectPath, saved, canHear, posts, hold]);
}
