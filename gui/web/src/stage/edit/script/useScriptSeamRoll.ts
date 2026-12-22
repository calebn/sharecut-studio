import { useMemo } from "react";
import {
  commitSeamRoll,
  seamRollInterval,
  seamRollLimits,
} from "../../../commands/seamRoll";
import { canApplyPass12 } from "../../../shareMode";
import { useDawStore } from "../../../state/dawStore";

/**
 * Rolling a cut's seam from its pill in the Script. A pill has edges to drag
 * when its clips abut, the rule the timeline draws a seam by, and the viewer
 * may edit. The edges stay while another seam save is in flight, so that
 * Alt+Arrow is still the pill's key; `limits` refuses the roll then. The
 * roll's token is read when the drag lets go, and a failed save is said in the
 * Script's status line.
 *
 * The result is new only when `project`, the edit right or `say` changes, and
 * each new one re-renders every pill, so `say` must be stable.
 */
export function useScriptSeamRoll(say: (message: string) => void) {
  const project = useDawStore((s) => s.project);
  const mayRoll = useDawStore((s) =>
    canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities),
  );
  return useMemo(
    () => ({
      canRoll: (id: string) =>
        mayRoll && project !== null && seamRollInterval(project, id) !== null,
      limits: seamRollLimits,
      commit: (id: string, deltaMs: number) => {
        void commitSeamRoll(id, deltaMs, say);
      },
    }),
    [project, mayRoll, say],
  );
}
