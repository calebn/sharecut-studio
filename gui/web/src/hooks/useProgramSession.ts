import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { dispatchProgram } from "../video/programDispatch";
import { dropLivePin, runEndLivePin } from "../video/programSessionOps";
import { programShown } from "../video/videoProgramViewModel";

export function endOpenPin(endSec?: number): void {
  void dispatchProgram(runEndLivePin(endSec));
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
