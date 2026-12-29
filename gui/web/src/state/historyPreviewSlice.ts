import type { StateCreator } from "zustand";
import type { HistoryPreviewViewResponse } from "../types/api.generated";
import type {
  HistoryEntryId,
  HistoryTarget,
  ProjectView,
} from "../types/project";
import { setHistoryPreviewGate } from "../utils/historyPreviewGate";
import type { DawStore } from "./types";

export type HistoryPreviewData = Omit<HistoryPreviewViewResponse, "view"> & {
  view?: unknown;
};

export type HistoryPreviewState = Readonly<{
  target: HistoryTarget;
  rowKey: string;
  label: string;
  at: string | null;
  headAtOpen: HistoryEntryId;
  landedAtOpen: number;
  data: HistoryPreviewData | null;
  error: string | null;
}>;

export const HISTORY_PREVIEW_REASON =
  "You're viewing an earlier point. Go back to this, or Return to now.";

// The preview is not played by proxy: that transport is the guest's and checks its
// manifest against the server's current basis, not the previewed step.
export const HISTORY_PREVIEW_PLAY_REASON =
  "You're viewing an earlier point. Return to now to play.";

export interface HistoryPreviewSliceState {
  historyPreview: HistoryPreviewState | null;
  historyPreviewLive: ProjectView | null;
  snapshotFormRequest: number;
  setHistoryPreview: (preview: HistoryPreviewState | null) => void;
  requestSnapshotForm: () => void;
}

export function historyPreviewProjectInitial() {
  setHistoryPreviewGate(false);
  return { historyPreview: null, historyPreviewLive: null };
}

const LIVE_KEYS = [
  "project_path",
  "meta",
  "history",
  "render_status",
] as const satisfies readonly (keyof ProjectView)[];

function previewView(
  preview: HistoryPreviewState | null,
): Partial<ProjectView> | null {
  const view = preview?.data?.view;
  return view && typeof view === "object"
    ? (view as Partial<ProjectView>)
    : null;
}

export function shownWithPreview(
  live: ProjectView,
  preview: HistoryPreviewState | null,
): ProjectView {
  const view = previewView(preview);
  if (view === null) return live;
  const shown: ProjectView = { ...live, ...view };
  for (const key of LIVE_KEYS) {
    Object.assign(shown, { [key]: live[key] });
  }
  return shown;
}

export function previewProjectPatch(
  state: Pick<DawStore, "historyPreview" | "historyPreviewLive">,
  live: ProjectView | null,
): Pick<DawStore, "project" | "historyPreviewLive"> {
  if (state.historyPreview == null || live === null) {
    return { project: live, historyPreviewLive: null };
  }
  return {
    project: shownWithPreview(live, state.historyPreview),
    historyPreviewLive: live,
  };
}

export const createHistoryPreviewSlice: StateCreator<
  DawStore,
  [],
  [],
  HistoryPreviewSliceState
> = (set) => ({
  ...historyPreviewProjectInitial(),
  snapshotFormRequest: 0,
  setHistoryPreview: (historyPreview) => {
    setHistoryPreviewGate(historyPreview !== null);
    set((s) => {
      const live = s.historyPreviewLive ?? s.project;
      return {
        historyPreview,
        ...previewProjectPatch(
          { historyPreview, historyPreviewLive: s.historyPreviewLive },
          live,
        ),
      };
    });
  },
  requestSnapshotForm: () =>
    set((s) => ({ snapshotFormRequest: s.snapshotFormRequest + 1 })),
});
