import { useDawStore } from "../state/dawStore";
import type { StudioIntent } from "../state/programSessionSlice";

export function openStudioFor(intent: StudioIntent): void {
  useDawStore.getState().patchProgramSession({
    studioOpen: true,
    studioIntent: intent,
  });
}
