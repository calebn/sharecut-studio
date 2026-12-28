import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type {
  ChapterMarker,
  SocialClipView,
  TimelineComment,
} from "../types/project";
import {
  clampLaneHeightPx,
  type LaneHeightMode,
} from "../utils/laneHeightPref";
import {
  COMPACT_LANE_HEIGHT,
  LANE_HEIGHT,
  MARKER_LANE_HEIGHT,
  MAX_FIT_LANE_HEIGHT,
  markerRowHeight,
  SHRUNK_LANE_MIN_PX,
} from "../utils/layout";
import type { ClippingFlag } from "./clippingFlags";

export type TimelineMetrics = {
  laneHeight: number;
  markerLaneHeight: number;
};

const TimelineMetricsContext = createContext<TimelineMetrics>({
  laneHeight: LANE_HEIGHT,
  markerLaneHeight: MARKER_LANE_HEIGHT,
});

export const TimelineMetricsProvider = TimelineMetricsContext.Provider;

/** Lane and marker-lane heights for the timeline being rendered. */
export function useTimelineMetrics(): TimelineMetrics {
  return useContext(TimelineMetricsContext);
}

/** Starts a hold on the lane geometry; call the result to release it. */
export type HoldTimelineMetrics = () => () => void;

const TimelineGestureContext = createContext<HoldTimelineMetrics | null>(null);

export const TimelineGestureProvider = TimelineGestureContext.Provider;

/**
 * The provider's hold, for a gesture that must freeze the geometry inside its
 * own event handler (an envelope drag) rather than one effect later; null
 * outside a `TimelineGestureProvider`.
 */
export function useTimelineGestureHold(): HoldTimelineMetrics | null {
  return useContext(TimelineGestureContext);
}

/**
 * Hold the lane geometry still while `active` (a clip move, trim, fade, roll
 * or envelope drag). Lane and marker heights follow live data, so without
 * this a collaborator's update (a first comment adds a marker row, a new
 * track re-fits the lanes) could move lanes under the pointer mid-drag.
 */
export function useHoldTimelineMetrics(active: boolean): void {
  const hold = useTimelineGestureHold();
  useEffect(() => {
    if (!active || !hold) {
      return;
    }
    return hold();
  }, [active, hold]);
}

/**
 * `live`, or the value it had when the first hold began, until every hold is
 * released; then the latest live value applies.
 */
export function useGestureStable<T>(live: T): {
  value: T;
  hold: HoldTimelineMetrics;
} {
  const [frozen, setFrozen] = useState<{ value: T } | null>(null);
  const liveRef = useRef(live);
  const holdsRef = useRef(0);
  useLayoutEffect(() => {
    liveRef.current = live;
  });
  const hold = useCallback(() => {
    holdsRef.current += 1;
    if (holdsRef.current === 1) {
      setFrozen({ value: liveRef.current });
    }
    let released = false;
    return () => {
      if (released) {
        return;
      }
      released = true;
      holdsRef.current -= 1;
      if (holdsRef.current === 0) {
        setFrozen(null);
      }
    };
  }, []);
  return { value: frozen ? frozen.value : live, hold };
}

/**
 * Lane height that fills the stage when every track fits (between
 * {@link LANE_HEIGHT} and {@link MAX_FIT_LANE_HEIGHT}); {@link LANE_HEIGHT}
 * when they don't, so the lanes scroll. Fit is the default mode; a stored
 * fixed height overrides it — see {@link resolveLaneHeight}.
 */
export function fitLaneHeight(available: number, trackCount: number): number {
  if (trackCount <= 0 || !Number.isFinite(available) || available <= 0) {
    return LANE_HEIGHT;
  }
  const each = Math.floor(available / trackCount);
  return Math.max(LANE_HEIGHT, Math.min(MAX_FIT_LANE_HEIGHT, each));
}

/**
 * How lanes size for the input and screen. A mouse or pen gets the plain
 * floor; touch keeps 104 px lanes so the track details and clip-light targets
 * stay apart; a short touch screen (a phone held sideways, #1077) uses the
 * compact lane, `floorPx` ({@link shortTouchFit}), so three or more fit.
 * The compact lane ignores the stage height, so a sheet that opens or closes
 * never resizes the lanes under a finger; only {@link shrunkShortLane} does.
 */
export type LaneFit =
  | { kind: "pointer" }
  | { kind: "touch" }
  | { kind: "touchShort"; floorPx: number; minPx: number };

/** The 2.75rem identity chip plus its 0.5rem meter row, in rem. */
const SHORT_TOUCH_FLOOR_REM = 3.25;

/**
 * Shortest touch lane on a short screen: the 72 px compact lane, or taller
 * when large text grows the identity chip past it.
 */
export function shortTouchFloorPx(rootFontPx: number): number {
  return Math.max(LANE_HEIGHT, Math.ceil(rootFontPx * SHORT_TOUCH_FLOOR_REM));
}

/** The short touch {@link LaneFit}: its floor, and the least a lane shrinks to. */
export function shortTouchFit(
  rootFontPx: number,
): Extract<LaneFit, { kind: "touchShort" }> {
  return {
    kind: "touchShort",
    floorPx: shortTouchFloorPx(rootFontPx),
    minPx: Math.max(
      SHRUNK_LANE_MIN_PX,
      Math.ceil(rootFontPx * SHORT_TOUCH_FLOOR_REM),
    ),
  };
}

/** Lanes that take the Script's room, `minPx` at the least, when only that shows every track whole. */
export function shrunkShortLane(input: {
  spacePx: number;
  scriptPx: number;
  headerSparePx: number;
  trackCount: number;
  floorPx: number;
  minPx: number;
}): { lanePx: number; headerTrimPx: number } | null {
  const { spacePx, scriptPx, headerSparePx, trackCount, floorPx, minPx } =
    input;
  // One track keeps the plain floor: the Script is not given up for it.
  if (trackCount < 2) return null;
  const floorLanesPx = floorPx * trackCount;
  if (minPx >= floorPx) {
    return floorLanesPx <= spacePx && floorLanesPx > spacePx - scriptPx
      ? { lanePx: floorPx, headerTrimPx: 0 }
      : null;
  }
  if (floorLanesPx <= spacePx) return null;
  for (const headerTrimPx of [0, headerSparePx]) {
    const each = Math.floor((spacePx + headerTrimPx) / trackCount);
    if (each >= minPx) {
      return { lanePx: Math.min(each, floorPx), headerTrimPx };
    }
  }
  return null;
}

/**
 * Lane height for the current mode (#529): the saved fixed height, or the
 * fitted height when "Fit tracks to window height" is on, bounded by
 * {@link LaneFit}.
 */
export function resolveLaneHeight(input: {
  mode: LaneHeightMode;
  fixedPx: number;
  availablePx: number;
  trackCount: number;
  fit: LaneFit;
}): number {
  const preferred =
    input.mode === "fit"
      ? fitLaneHeight(input.availablePx, input.trackCount)
      : clampLaneHeightPx(input.fixedPx);
  switch (input.fit.kind) {
    case "pointer":
      return preferred;
    case "touch":
      return Math.max(COMPACT_LANE_HEIGHT, preferred);
    case "touchShort":
      // Fit mode still fills the stage; a fixed height drops to the
      // compact lane.
      return input.mode === "fit"
        ? Math.max(input.fit.floorPx, preferred)
        : input.fit.floorPx;
  }
}

export type MarkerRows = {
  chapters: boolean;
  social: boolean;
  comments: boolean;
  clipping: boolean;
};

/** Marker rows that have content to show; empty rows collapse. */
export function markerRows(input: {
  chapters: readonly ChapterMarker[];
  socialClips: readonly SocialClipView[];
  comments: readonly TimelineComment[];
  clippingFlags?: readonly ClippingFlag[];
}): MarkerRows {
  return {
    chapters: input.chapters.length > 0,
    social: input.socialClips.length > 0,
    comments: input.comments.length > 0,
    clipping: (input.clippingFlags?.length ?? 0) > 0,
  };
}

export function markerLaneHeight(
  rows: MarkerRows,
  rootFontPx?: number,
): number {
  const rowHeight = markerRowHeight(rootFontPx);
  return rows.clipping ? 2 * rowHeight : rowHeight;
}
