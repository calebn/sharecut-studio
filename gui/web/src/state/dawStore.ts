import { create } from "zustand";
import { selectionFromWire } from "../session/wire";
import { createAfterCutSlice } from "./afterCutSlice";
import { agentAuditionIsOver, endAgentAuditionPatch } from "./agentAudition";
import { createHistoryPreviewSlice } from "./historyPreviewSlice";
import { createMixRefreshSlice } from "./mixRefreshSlice";
import { createPresenceSlice } from "./presenceSlice";
import { createProgramSessionSlice } from "./programSessionSlice";
import { createProjectSlice } from "./projectSlice";
import { createSelectionSlice } from "./selectionSlice";
import { createStageSlice } from "./stageSlice";
import { createTransportSlice } from "./transportSlice";
import type { DawStore } from "./types";
import { createUiSlice } from "./uiSlice";
import { createWriteBatch } from "./writeBatch";

export { zoomReclampPatch } from "./storeMath";
export { estimateTimelineViewportWidth } from "./uiSlice";

const dawWrites = createWriteBatch<DawStore>();

/**
 * Batches every store write made inside `fn` into one commit: one listener
 * notify, with `get()`/`getState()` inside `fn` seeing pending writes
 * (read-your-writes). Used to fold a queued inbound sync frame's handler
 * closures into one render instead of one per `set()` call.
 */
export const batchDawWrites = dawWrites.batch;

/**
 * One atomic Zustand store composed from focused state/action slices.
 * `dawWrites.middleware` must stay its only middleware (see `writeBatch.ts`).
 */
export const useDawStore = create<DawStore>()(
  dawWrites.middleware((...args) => ({
    ...createProjectSlice(...args),
    ...createTransportSlice(...args),
    ...createPresenceSlice(...args),
    ...createSelectionSlice(...args),
    ...createUiSlice(...args),
    ...createStageSlice(...args),
    ...createAfterCutSlice(...args),
    ...createMixRefreshSlice(...args),
    ...createHistoryPreviewSlice(...args),
    ...createProgramSessionSlice(...args),
  })),
);

useDawStore.subscribe((state, prev) => {
  const { pendingWireSelection, pendingWireReveal, project } = state;
  if (!pendingWireSelection || !project || project === prev.project) {
    return;
  }
  const selection = selectionFromWire(pendingWireSelection, project);
  if (selection) {
    state.adoptRemoteSelection(selection, null, pendingWireReveal);
  }
});

useDawStore.subscribe(() => {
  if (agentAuditionIsOver(useDawStore.getState())) {
    useDawStore.setState(endAgentAuditionPatch);
  }
});
