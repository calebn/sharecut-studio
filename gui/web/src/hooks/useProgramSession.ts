import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { inspectKeyOf } from "../state/selection";
import type { DawStore } from "../state/types";
import { dispatchProgram } from "../video/programDispatch";
import {
  dropLivePin,
  runEndLivePin,
  runFollowLivePin,
} from "../video/programSessionOps";
import { programShown } from "../video/videoProgramViewModel";

function endOpenPin(endSec?: number): void {
  void dispatchProgram(runEndLivePin(endSec));
}

/** The show as it is now, also while an earlier point of History is on screen. */
const liveOf = (s: DawStore) => s.historyPreviewLive ?? s.project;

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
        const edited =
          s.projectPath === p.projectPath && liveOf(s) !== liveOf(p);
        if (edited) {
          void dispatchProgram(runFollowLivePin(liveOf(p), liveOf(s)));
        }
        const broke =
          (p.isPlaying && !s.isPlaying) ||
          s.playheadSeekRevision !== p.playheadSeekRevision ||
          s.playheadSec < p.playheadSec;
        // After an edit the times of before it are another moment.
        if (broke) endOpenPin(edited ? s.playheadSec : p.playheadSec);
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
