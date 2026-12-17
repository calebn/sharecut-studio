import { useSyncExternalStore } from "react";

const revisions = new Map<string, number>();
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Bump the live-approval revision when a `ReviewApprovalChanged` WS frame arrives. */
export function noteLiveApprovalChanged(projectKey: string | null): void {
  if (!projectKey) return;
  revisions.set(projectKey, (revisions.get(projectKey) ?? 0) + 1);
  notify();
}

export function useLiveApprovalRevision(projectKey: string | null): number {
  return useSyncExternalStore(
    subscribe,
    () => (projectKey ? (revisions.get(projectKey) ?? 0) : 0),
    () => 0,
  );
}

export function resetLiveApprovalSync(): void {
  revisions.clear();
  notify();
}
