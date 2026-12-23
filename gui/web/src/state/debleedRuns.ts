import { useSyncExternalStore } from "react";
import type { PipelineJobSnapshot } from "../types/pipeline";

type State = Readonly<{
  approving: number;
  ended: PipelineJobSnapshot | null;
}>;

let state: State = { approving: 0, ended: null };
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

export const useEndedDebleedJob = (): PipelineJobSnapshot | null =>
  useSyncExternalStore(subscribe, () => state.ended);

export function rememberEndedDebleed(job: PipelineJobSnapshot | null): void {
  if (state.ended !== job) set({ ended: job });
}

export function followDebleedJob(jobId: string): void {
  followed.add(jobId);
}

export function claimDebleedOutcome(jobId: string): boolean {
  return followed.delete(jobId);
}

export function resetDebleedRuns(): void {
  followed.clear();
  set({ approving: 0, ended: null });
}
