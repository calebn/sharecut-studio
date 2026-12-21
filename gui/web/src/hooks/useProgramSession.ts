import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { errorMessage } from "../utils/apiError";
import { sendProgramCommand } from "../video/programCommands";
import {
  dropLivePin,
  type ProgramOpResult,
  runEndLivePin,
} from "../video/programSessionOps";
import { programShown } from "../video/videoProgramViewModel";

const SEND_FAILED = "Couldn't update the Program. Try again.";

export function endOpenPin(endSec?: number): void {
  const result: ProgramOpResult | null = runEndLivePin(endSec);
  if (!result?.send) return;
  sendProgramCommand(result.path, result.send).catch((err: unknown) => {
    useDawStore
      .getState()
      .announceStatus(errorMessage(err, SEND_FAILED), { tone: "error" });
  });
}

export function useProgramSession(hostPath: string): void {
  useEffect(() => {
    useDawStore.getState().setProgramSession(emptyProgramSession(hostPath));
    return () => {
      const state = useDawStore.getState();
      if (state.programSession?.hostPath === hostPath) {
        if (programShown(state.project?.video)) {
          endOpenPin(state.playheadSec);
        } else {
          dropLivePin();
        }
        state.setProgramSession(null);
      }
    };
  }, [hostPath]);

  useEffect(
    () =>
      useDawStore.subscribe((s, p) => {
        if (!s.programSession?.livePin) return;
        if (!programShown(s.project?.video)) {
          dropLivePin();
          return;
        }
        const broke =
          (p.isPlaying && !s.isPlaying) ||
          s.playheadSeekRevision !== p.playheadSeekRevision ||
          s.playheadSec < p.playheadSec;
        if (broke) endOpenPin(p.playheadSec);
      }),
    [],
  );
}
