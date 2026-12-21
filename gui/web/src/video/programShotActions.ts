import { seekTransport } from "../commands/seek";
import { useDawStore } from "../state/dawStore";
import type { StudioIntent } from "../state/programSessionSlice";
import { dispatchProgram } from "./programDispatch";
import { reviewCommand } from "./programEpisodeState";

export function markShotReviewed(shotId: string): Promise<unknown> {
  const { programSession, project } = useDawStore.getState();
  const send = reviewCommand(project?.video?.shots ?? [], [shotId]);
  if (!programSession || send === null) return Promise.resolve();
  return dispatchProgram({
    path: programSession.hostPath,
    send,
    notice: null,
    done: "Marked reviewed",
  });
}

export function openStudioFor(intent: StudioIntent, seekSec?: number): void {
  useDawStore.getState().patchProgramSession({
    studioOpen: true,
    studioIntent: intent,
  });
  if (seekSec !== undefined) void seekTransport(seekSec, null);
}
