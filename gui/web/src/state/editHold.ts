import { useSyncExternalStore } from "react";
import { shareProjectKey } from "../shareMode";
import {
  isSharingPausedKey,
  onSharingPausedChange,
} from "../utils/pausedShares";
import { type HostCause, hostCauseNow } from "./hostReach";

/** Why a guest's edits stay on this device although the host answers. */
export type EditHold = "paused" | "sign-in";

/** Why edits wait on a link that opens, and that they go out by themselves. */
export const HOLD_TEXT: Record<EditHold, string> = {
  paused:
    "The host paused updates. Your edits are kept on this device and send on their own when the host resumes.",
  "sign-in":
    "This link needs you to sign in again. Your changes are kept on this device and send on their own once you have.",
};

const signedOut = new Set<string>();
const signInListeners = new Set<() => void>();

/** A review route answered 401 (`needed`), or let the guest in again. */
export function noteGuestSignIn(token: string, needed: boolean): void {
  if (signedOut.has(token) === needed) return;
  if (needed) signedOut.add(token);
  else signedOut.delete(token);
  for (const listener of [...signInListeners]) listener();
}

/** Nothing the guest writes can go out until they sign in again. */
export function guestSignInNeeded(token: string): boolean {
  return signedOut.has(token);
}

/** A pause holds edits alone; comments still go out. */
export function editHoldOf(token: string): EditHold | null {
  if (signedOut.has(token)) return "sign-in";
  return isSharingPausedKey(shareProjectKey(token)) ? "paused" : null;
}

export function onEditHoldChange(listener: () => void): () => void {
  const offPaused = onSharingPausedChange(listener);
  signInListeners.add(listener);
  return () => {
    offPaused();
    signInListeners.delete(listener);
  };
}

export function useEditHold(token: string | null): EditHold | null {
  return useSyncExternalStore(
    onEditHoldChange,
    () => (token === null ? null : editHoldOf(token)),
    () => null,
  );
}

/** What a kept edit waits for. */
export function editWaitsFor(token: string): HostCause | EditHold | null {
  return hostCauseNow(token) ?? editHoldOf(token);
}

/** What a kept comment or reply waits for. */
export function postWaitsFor(token: string): HostCause | "sign-in" | null {
  return hostCauseNow(token) ?? (guestSignInNeeded(token) ? "sign-in" : null);
}
