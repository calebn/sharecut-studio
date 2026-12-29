import { isShareProjectKey, SHARE_PREFIX } from "./can";

const pausedShareTokens = new Set<string>();
const pausedListeners = new Set<() => void>();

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
  return pausedShareTokens.has(projectPath.slice(SHARE_PREFIX.length));
}

/** Why this link may not edit: the host's pause, or else *otherwise*. */
export function editOffReason(
  projectPath: string | null,
  otherwise: string,
): string {
  return isSharingPausedKey(projectPath)
    ? "The host has paused updates. You can still play and comment."
    : otherwise;
}
