import type { StateCreator } from "zustand";
import type { DawStore } from "./types";

type MixRefreshSlice = Pick<
  DawStore,
  | "mixRefreshFailed"
  | "renderPreviewCancelledJob"
  | "setMixRefreshFailed"
  | "setRenderPreviewCancelledJob"
>;

export function mixRefreshProjectInitial() {
  return { mixRefreshFailed: null, renderPreviewCancelledJob: null };
}

export const createMixRefreshSlice: StateCreator<
  DawStore,
  [],
  [],
  MixRefreshSlice
> = (set) => ({
  ...mixRefreshProjectInitial(),
  setMixRefreshFailed: (mixRefreshFailed) => set({ mixRefreshFailed }),
  setRenderPreviewCancelledJob: (renderPreviewCancelledJob) =>
    set({ renderPreviewCancelledJob }),
});
