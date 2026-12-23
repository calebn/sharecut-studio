import { useSyncExternalStore } from "react";

type State = Readonly<{
  approving: number;
}>;

let state: State = { approving: 0 };
const listeners = new Set<() => void>();
const followed = new Set<string>();

function set(patch: Partial<State>): void {
  state = { ...state, ...patch };
  for (const listener of listeners) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

export function holdMixForApproval(): () => void {
  set({ approving: state.approving + 1 });
  return () => set({ approving: state.approving - 1 });
}

export const useApprovalHeld = (): boolean =>
  useSyncExternalStore(subscribe, () => state.approving > 0);

export function followDebleedJob(jobId: string): void {
  followed.add(jobId);
}

export function claimDebleedOutcome(jobId: string): boolean {
  return followed.delete(jobId);
}

export function resetDebleedRuns(): void {
  followed.clear();
  set({ approving: 0 });
}
