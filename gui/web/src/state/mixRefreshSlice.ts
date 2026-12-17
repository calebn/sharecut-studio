import type { StateCreator } from "zustand";
import type { DawStore } from "./types";

type MixRefreshSlice = Pick<
  DawStore,
  | "mixRefreshFailed"
  | "recordSessionsRev"
  | "bumpRecordSessions"
  | "renderPreviewCancelledJob"
  | "setMixRefreshFailed"
  | "setRenderPreviewCancelledJob"
>;

export function mixRefreshProjectInitial() {
  return {
    mixRefreshFailed: null,
    renderPreviewCancelledJob: null,
    recordSessionsRev: 0,
  };
}

export const createMixRefreshSlice: StateCreator<
  DawStore,
  [],
  [],
  MixRefreshSlice
> = (set) => ({
  ...mixRefreshProjectInitial(),
  setMixRefreshFailed: (mixRefreshFailed) => set({ mixRefreshFailed }),
  bumpRecordSessions: () =>
    set((s) => ({ recordSessionsRev: s.recordSessionsRev + 1 })),
  setRenderPreviewCancelledJob: (renderPreviewCancelledJob) =>
    set({ renderPreviewCancelledJob }),
});
