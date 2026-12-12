import { useEffect, useEffectEvent, useRef } from "react";
import {
  ATTENTION_POLL_MS,
  type AttentionStatus,
} from "../services/offlineQueue/offlineAttention";
import { QUIET_EDIT_FALLBACK_MS } from "../stage/frame/announceAfterNextStatus";
import { attentionRegionLabel } from "../stage/frame/attentionLabel";
import { useDawStore } from "../state/dawStore";

type Input = {
  projectPath: string;
  pending: number;
  guest?: boolean;
  waitingPosts?: number;
  returnedPosts?: number;
  conflictCount: number;
  unreadable: boolean;
  dismissFailed: boolean;
  loaded: boolean;
  status: AttentionStatus;
};

function attentionAnnouncement(input: Input): string | null {
  const visible =
    input.unreadable ||
    input.conflictCount > 0 ||
    input.pending > 0 ||
    (input.waitingPosts ?? 0) > 0 ||
    (input.returnedPosts ?? 0) > 0;
  if (!visible) return null;
  if (!input.loaded && !input.unreadable && input.status !== "dismiss-failed") {
    return null;
  }
  if (input.status === "checking" || input.status === "dismissing") {
    return null;
  }
  return attentionRegionLabel({
    pending: input.pending,
    guest: input.guest,
    waitingPosts: input.waitingPosts,
    returnedPosts: input.returnedPosts,
    conflictCount: input.conflictCount,
    unreadable: input.unreadable,
    dismissFailed: input.dismissFailed,
  });
}

/**
 * Speaks the Needs-attention summary through the app's one live region when
 * it changes. A summary that goes away and comes back is spoken again; one
 * that only waits on a check is not.
 */
export function useOfflineAttentionAnnouncement(input: Input): void {
  const { projectPath, unreadable, loaded, status } = input;
  const spoken = useRef({ projectPath: "", message: "" });
  const hostPendingOnly =
    !input.guest &&
    input.pending > 0 &&
    input.conflictCount === 0 &&
    !input.unreadable &&
    !input.dismissFailed &&
    !(input.waitingPosts ?? 0) &&
    !(input.returnedPosts ?? 0);
  const checkingPending = hostPendingOnly && loaded && status === "checking";
  const effectiveStatus = checkingPending ? "ready" : status;
  const message = attentionAnnouncement({ ...input, status: effectiveStatus });
  const isChecking = useEffectEvent(() => status === "checking");

  useEffect(() => {
    if (spoken.current.projectPath !== projectPath) {
      spoken.current = { projectPath, message: "" };
    }
    if (message) {
      if (message !== spoken.current.message) {
        if (hostPendingOnly) {
          let timer: ReturnType<typeof setTimeout>;
          const schedule = () => {
            clearTimeout(timer);
            timer = setTimeout(() => {
              if (isChecking()) {
                schedule();
                return;
              }
              unsubscribe();
              spoken.current.message = message;
              useDawStore.getState().announceStatus(message, { toast: false });
            }, ATTENTION_POLL_MS + QUIET_EDIT_FALLBACK_MS);
          };
          let sequence = useDawStore.getState().statusAnnouncementSeq;
          const unsubscribe = useDawStore.subscribe((state) => {
            if (state.statusAnnouncementSeq !== sequence) {
              sequence = state.statusAnnouncementSeq;
              schedule();
            }
          });
          schedule();
          return () => {
            unsubscribe();
            clearTimeout(timer);
          };
        }
        spoken.current.message = message;
        useDawStore.getState().announceStatus(message, { toast: false });
      }
    } else if (
      effectiveStatus !== "checking" &&
      effectiveStatus !== "dismissing" &&
      !(unreadable && !loaded)
    ) {
      spoken.current.message = "";
    }
  }, [
    projectPath,
    message,
    effectiveStatus,
    unreadable,
    loaded,
    hostPendingOnly,
  ]);
}
