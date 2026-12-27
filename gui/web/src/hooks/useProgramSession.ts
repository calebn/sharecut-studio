import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { inspectKeyOf } from "../state/selection";
import type { DawStore } from "../state/types";
import { dispatchProgram } from "../video/programDispatch";
import {
  dropLivePin,
  followLivePin,
  runEndLivePin,
  syncLivePinPendingRipple,
} from "../video/programSessionOps";
import { programShown } from "../video/videoProgramViewModel";

function endOpenPin(endSec?: number): void {
  void dispatchProgram(runEndLivePin(endSec));
}

/** The step of History that the show is at, also while an earlier point is on screen. */
const headOf = (s: DawStore) =>
  (s.historyPreviewLive ?? s.project)?.history.head_id;

export function useProgramSession(hostPath: string): void {
  useEffect(() => {
    const { selection, setProgramSession } = useDawStore.getState();
    setProgramSession({
      ...emptyProgramSession(hostPath),
      // This code loads after the timeline draws, so a shot may be pressed already.
      timelineShotId: selection?.kind === "shot" ? selection.id : null,
    });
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
        const head = headOf(s);
        if (head && head !== headOf(p) && s.projectPath === p.projectPath) {
          followLivePin(p.playheadSec, head);
        } else if (s.project !== p.project && s.projectPath === p.projectPath) {
          syncLivePinPendingRipple(p.playheadSec);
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
