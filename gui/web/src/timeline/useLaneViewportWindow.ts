import { useCallback, useMemo } from "react";
import { useDawStore } from "../state/dawStore";

export type LaneViewportWindow = Readonly<{ leftPx: number; rightPx: number }>;

export const VIRTUALIZE_MIN_CLIPS = 64;
export const MIN_CHUNK_PX = 256;
export const MIN_OVERSCAN_PX = 512;

/**
 * Quantized horizontal viewport window in canvas px for long timeline lanes.
 * Selects a primitive string key from the store so scroll ticks inside the
 * same chunk never re-render `TrackLane` or `SeamLayer`, and memoizes the
 * parsed `{ leftPx, rightPx }` object so downstream prop identity stays
 * stable across unrelated store updates.
 */
export function useLaneViewportWindow(
  enabled: boolean,
  laneWidthPx: number,
): LaneViewportWindow | null {
  const key = useDawStore(
    useCallback(
      (s: { scrollLeft: number; timelineViewportWidth: number }) => {
        const view = s.timelineViewportWidth;
        if (!enabled || view <= 0) {
          return "";
        }
        const overscan = Math.max(MIN_OVERSCAN_PX, view);
        if (laneWidthPx <= view + 2 * overscan) {
          return "";
        }
        const chunkPx = Math.max(MIN_CHUNK_PX, Math.round(view / 2));
        const maxScroll = Math.max(0, laneWidthPx - view);
        const clamped = Math.min(Math.max(0, s.scrollLeft), maxScroll);
        const chunk = Math.floor(clamped / chunkPx);
        const left = Math.max(0, chunk * chunkPx - overscan);
        const right = Math.min(
          laneWidthPx,
          (chunk + 1) * chunkPx + view + overscan,
        );
        return `${left}:${right}`;
      },
      [enabled, laneWidthPx],
    ),
  );

  return useMemo<LaneViewportWindow | null>(() => {
    if (!key) {
      return null;
    }
    const sep = key.indexOf(":");
    if (sep === -1) {
      return null;
    }
    return {
      leftPx: Number(key.slice(0, sep)),
      rightPx: Number(key.slice(sep + 1)),
    };
  }, [key]);
}
