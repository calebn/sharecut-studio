import { useSyncExternalStore } from "react";

let approving = 0;
const listeners = new Set<() => void>();
const followed = new Set<string>();

function setApproving(next: number): void {
  approving = next;
  for (const listener of listeners) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

export function holdMixForApproval(): () => void {
  setApproving(approving + 1);
  return () => setApproving(approving - 1);
}

export const useApprovalHeld = (): boolean =>
  useSyncExternalStore(subscribe, () => approving > 0);

export function followDebleedJob(jobId: string): void {
  followed.add(jobId);
}

export function claimDebleedOutcome(jobId: string): boolean {
  return followed.delete(jobId);
}

export function resetDebleedRuns(): void {
  followed.clear();
  setApproving(0);
}
