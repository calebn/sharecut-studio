import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { inspectKeyOf } from "../state/selection";
import { dispatchProgram } from "../video/programDispatch";
import { dropLivePin, runEndLivePin } from "../video/programSessionOps";
import { programShown } from "../video/videoProgramViewModel";

function endOpenPin(endSec?: number): void {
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

  useEffect(
    () =>
      useDawStore.subscribe((s) => {
        const { selection, programSession } = s;
        if (selection?.kind !== "shot" || !programSession) return;
        const shown =
          programSession.reviewShotId === selection.id ||
          programSession.studioOpen ||
          (s.stage === "edit" &&
            programSession.timelineShotId === selection.id) ||
          s.inspectorKey === inspectKeyOf(selection);
        if (!shown) s.setSelection(null, null);
      }),
    [],
  );
}
