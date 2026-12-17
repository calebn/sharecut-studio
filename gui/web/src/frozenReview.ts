import { isShareProjectKey, shareTokenFromKey } from "./shareMode";

const frozenReviewTokens = new Set<string>();
const pausedShareTokens = new Set<string>();

const listeners = new Set<() => void>();
const pausedListeners = new Set<() => void>();

/** Runs after a remembered frozen status changed for a token; returns the unsubscribe. */
export function onFrozenReviewChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function rememberFrozenReview(token: string, frozen: unknown): void {
  const was = frozenReviewTokens.has(token);
  if (frozen === true) frozenReviewTokens.add(token);
  else frozenReviewTokens.delete(token);
  if (was !== (frozen === true)) for (const l of [...listeners]) l();
}

/**
 * Whether this review link plays a published version (the server's
 * `frozen_review_view`, #3605): a Viewer or Commenter whose version holds its
 * frozen timeline. Such a guest plays the review WAV through the audio
 * element, not the live stem proxies; false until the bootstrap says so.
 */
export function isFrozenReviewKey(projectPath: string | null): boolean {
  if (!projectPath || !isShareProjectKey(projectPath)) return false;
  const token = shareTokenFromKey(projectPath);
  return token !== null && frozenReviewTokens.has(token);
}

/** Runs after remembered paused-sharing state changed for a token; returns the unsubscribe. */
export function onSharingPausedChange(listener: () => void): () => void {
  pausedListeners.add(listener);
  return () => pausedListeners.delete(listener);
}

export function rememberSharingPaused(token: string, paused: unknown): void {
  const was = pausedShareTokens.has(token);
  if (paused === true) pausedShareTokens.add(token);
  else pausedShareTokens.delete(token);
  if (was !== (paused === true)) for (const l of [...pausedListeners]) l();
}

/** Whether the host paused live updates on this unpinned review share (`sharing_paused`, #5990). */
export function isSharingPausedKey(projectPath: string | null): boolean {
  if (!projectPath || !isShareProjectKey(projectPath)) return false;
  const token = shareTokenFromKey(projectPath);
  return token !== null && pausedShareTokens.has(token);
}
