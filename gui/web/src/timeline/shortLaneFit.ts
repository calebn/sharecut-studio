import { isFrameFolded } from "../stage/frame/useShortFrame";
import { RULER_HEIGHT } from "../utils/layout";
import { shrunkShortLane } from "./timelineMetrics";

/** A folded frame's header row: one 44 px target and its 1 px border. */
const TRIMMED_HEADER_PX = 45;
/** The header px given up, kept on the frame so the next fit can add it back. */
const TRIM_ATTRIBUTE = "data-lanes-trim";

/** Drops the header trim; returns null, no shrunk lane. */
export function clearShortLanes(scroller: HTMLElement | null): null {
  scroller?.closest(".stage-frame")?.removeAttribute(TRIM_ATTRIBUTE);
  return null;
}

/**
 * The shrunk lane height when {@link shrunkShortLane} shows every track whole,
 * writing the header trim it needs; null when the floor stands.
 */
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
  // A header that wrapped to two rows has nothing spare to give.
  const headerSparePx =
    isFrameFolded() && headerPx < 2 * TRIMMED_HEADER_PX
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
