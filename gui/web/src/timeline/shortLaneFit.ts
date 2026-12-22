import { isFrameFolded } from "../stage/frame/useShortFrame";
import { RULER_HEIGHT } from "../utils/layout";
import { shrunkShortLane } from "./timelineMetrics";

const TOUCH_TARGET_PX = 44;
const HEADER_BORDER_PX = 1;
const TRIMMED_HEADER_PX = TOUCH_TARGET_PX + HEADER_BORDER_PX;
const TRIM_ATTRIBUTE = "data-lanes-trim";

export function clearShortLanes(scroller: HTMLElement | null): void {
  scroller?.closest(".stage-frame")?.removeAttribute(TRIM_ATTRIBUTE);
}

export function fitShortLanes(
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
