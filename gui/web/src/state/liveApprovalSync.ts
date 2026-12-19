import { useSyncExternalStore } from "react";
import type { GuestLiveApprovalResponse } from "../types/api.generated";

const revisions = new Map<string, number>();
const guestBootstrapSeeds = new Map<string, GuestLiveApprovalResponse | null>();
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

/** Seed or update initial guest approval state (from review bootstrap) so first ready paint has zero shift. */
export function rememberGuestLiveApproval(
  projectKey: string | null,
  data: GuestLiveApprovalResponse | null,
): void {
  if (!projectKey) return;
  guestBootstrapSeeds.set(projectKey, data);
}

/** Read cached initial guest approval state for *projectKey*, or null if none was bootstrapped. */
export function readGuestLiveApprovalSeed(
  projectKey: string | null,
): GuestLiveApprovalResponse | null {
  return projectKey ? (guestBootstrapSeeds.get(projectKey) ?? null) : null;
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
  guestBootstrapSeeds.clear();
  notify();
}
