import { seekTransport } from "../commands/seek";
import { useDawStore } from "../state/dawStore";
import type { StudioIntent } from "../state/programSessionSlice";

export function openStudioFor(intent: StudioIntent, seekSec?: number): void {
  useDawStore.getState().patchProgramSession({
    studioOpen: true,
    studioIntent: intent,
  });
  if (seekSec !== undefined) void seekTransport(seekSec, null);
}
