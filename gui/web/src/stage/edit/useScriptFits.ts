import { useState } from "react";
import { timelineTestIds } from "../../timeline/selectors";
import { shortTouchFloorPx } from "../../timeline/timelineMetrics";
import { rootFontPx } from "../../ui/rootFont";
import { tokenHeightPx } from "../../ui/tokenHeight";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { isFrameFolded } from "../frame/useShortFrame";

const LANE = `[data-testid="${timelineTestIds.lane}"]`;

/**
 * How a folded stacked workspace draws the Script. "full" keeps its floor, and
 * the lanes give way to it. Below that floor under the lanes' CSS floor, it is
 * "clipped" when every lane is whole under that floor, so the lanes keep their
 * room; "hidden" when less than its toolbar would be left, or when the room it
 * would keep is what cuts a track (large text raises the lanes past the floor).
 */
export type ScriptRoom = "full" | "clipped" | "hidden";

export function scriptRoom(workspace: HTMLElement): ScriptRoom | null {
  if (!isFrameFolded()) return "full";
  const column = workspace.querySelector(".edit-timeline-col");
  const scroller = column?.querySelector(".timeline-scroll");
  const lanes = column ? [...column.querySelectorAll(LANE)].slice(0, 2) : [];
  const first = lanes[0]?.getBoundingClientRect();
  if (!column || !scroller || !first?.height) return null;
  const room = workspace.clientHeight;
  const floor = tokenHeightPx(workspace, "--stage-stacked-lanes-min");
  if (
    room - floor >=
    tokenHeightPx(workspace, "--stage-stacked-script-folded-min")
  ) {
    return "full";
  }
  if (room <= floor) return "hidden";
  const lanesTop =
    first.top - column.getBoundingClientRect().top + scroller.scrollTop;
  const lane = Math.min(first.height, shortTouchFloorPx(rootFontPx()));
  const whole = lanesTop + lanes.length * lane;
  if (whole <= floor) {
    const toolbar = tokenHeightPx(workspace, "--touch-fixed");
    return room - floor >= toolbar ? "clipped" : "hidden";
  }
  return whole <= room ? "hidden" : "full";
}

export function useScriptFits(
  workspace: HTMLElement | null,
  stacked: boolean,
): ScriptRoom {
  const [drawn, setDrawn] = useState<ScriptRoom>("full");
  useResizeObserver(
    () =>
      workspace
        ? [workspace, ...Array.from(workspace.querySelectorAll(LANE))]
        : null,
    () => {
      if (!workspace) return;
      // A software keyboard shrinks the frame: never hide the field being typed in.
      if (workspace.querySelector(".edit-script:focus-within")) return;
      const next = scriptRoom(workspace);
      if (next !== null) setDrawn(next);
    },
    stacked,
  );
  return stacked ? drawn : "full";
}
