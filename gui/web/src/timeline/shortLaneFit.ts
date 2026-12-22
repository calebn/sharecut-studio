import { isFrameFolded } from "../stage/frame/useShortFrame";
import type { LaneHeightMode } from "../utils/laneHeightPref";
import { FIT_GUTTER, RULER_HEIGHT } from "../utils/layout";
import {
  type LaneFit,
  resolveLaneHeight,
  shrunkShortLane,
} from "./timelineMetrics";

const TOUCH_TARGET_PX = 44;
const HEADER_BORDER_PX = 1;
const TRIMMED_HEADER_PX = TOUCH_TARGET_PX + HEADER_BORDER_PX;
const TRIM_ATTRIBUTE = "data-lanes-trim";

export function clearShortLanes(scroller: HTMLElement | null): void {
  scroller?.closest(".stage-frame")?.removeAttribute(TRIM_ATTRIBUTE);
}

function fitShortLanes(
  scroller: HTMLElement | null,
  input: {
    trackCount: number;
    markerLaneHeightPx: number;
    floorPx: number;
  },
): number | null {
  if (!scroller) return null;
  const frame = scroller.closest(".stage-frame");
  const header = frame?.querySelector(".stage-frame-header");
  const trimmed = Number(frame?.getAttribute(TRIM_ATTRIBUTE) ?? 0);
  const headerPx = (header?.getBoundingClientRect().height ?? 0) + trimmed;
  const headerWrapped = headerPx >= 2 * TRIMMED_HEADER_PX;
  const headerSparePx =
    isFrameFolded() && !headerWrapped
      ? Math.max(0, headerPx - TRIMMED_HEADER_PX)
      : 0;
  const shrunk = shrunkShortLane({
    spacePx:
      scroller.clientHeight - trimmed - RULER_HEIGHT - input.markerLaneHeightPx,
    headerSparePx,
    trackCount: input.trackCount,
    floorPx: input.floorPx,
  });
  if (!shrunk?.headerTrimPx) clearShortLanes(scroller);
  else frame?.setAttribute(TRIM_ATTRIBUTE, String(shrunk.headerTrimPx));
  return shrunk?.lanePx ?? null;
}

/**
 * The lane height the mounted timeline draws: a short touch screen's shrunk
 * lane when that shows every track whole, else {@link resolveLaneHeight}.
 */
export function fitDrawnLaneHeight(
  scroller: HTMLElement | null,
  inputs: {
    mode: LaneHeightMode;
    fixedPx: number;
    fit: LaneFit;
    trackCount: number;
    markerLaneHeightPx: number;
  },
  stageHeightPx: number,
): number {
  let shrunk: number | null = null;
  if (inputs.fit.kind === "touchShort") {
    shrunk = fitShortLanes(scroller, {
      trackCount: inputs.trackCount,
      markerLaneHeightPx: inputs.markerLaneHeightPx,
      floorPx: inputs.fit.floorPx,
    });
  } else {
    clearShortLanes(scroller);
  }
  return (
    shrunk ??
    resolveLaneHeight({
      mode: inputs.mode,
      fixedPx: inputs.fixedPx,
      availablePx:
        stageHeightPx - RULER_HEIGHT - inputs.markerLaneHeightPx - FIT_GUTTER,
      trackCount: inputs.trackCount,
      fit: inputs.fit,
    })
  );
}
