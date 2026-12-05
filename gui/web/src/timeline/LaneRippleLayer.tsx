import { memo } from "react";
import { useDawStore } from "../state/dawStore";
import type { ClipRow, TrackView } from "../types/project";
import { EMPTY_ARR } from "../utils/empty";
import {
  laneRipple,
  rippleMoves,
  rippleTrackIds,
} from "../utils/ripplePreview";
import { RippleArrow } from "./RippleArrow";

/** Extra px past each viewport edge so arrows entering the view never pop in. */
const RIPPLE_VIEWPORT_OVERSCAN_PX = 200;

interface LaneRippleLayerProps {
  track: TrackView;
  clips: readonly ClipRow[];
  zoomPxPerSec: number;
}

/**
 * Isolates live ripple-trim drag overlays (`rippleTrim`) from `TrackLaneView`
 * so pointer moves never re-render every clip and waveform in the lane, and
 * culls off-screen `<RippleArrow>` SVGs to the viewport + overscan (#4461).
 */
function LaneRippleLayerView({
  track,
  clips,
  zoomPxPerSec,
}: LaneRippleLayerProps) {
  const rippleTrim = useDawStore((s) => s.rippleTrim);
  const tracks = useDawStore((s) =>
    s.rippleTrim ? (s.project?.tracks ?? EMPTY_ARR) : EMPTY_ARR,
  );

  if (!rippleTrim) return null;

  const ripple = laneRipple(
    rippleTrim,
    track,
    clips,
    rippleTrackIds(tracks, [rippleTrim.trackId]),
  );
  if (!ripple) return null;

  const moves = rippleMoves(clips, ripple);
  let visibleMoves = moves;
  if (moves.length > 0) {
    const { scrollLeft, timelineViewportWidth } = useDawStore.getState();
    if (timelineViewportWidth > 0) {
      const minX = scrollLeft - RIPPLE_VIEWPORT_OVERSCAN_PX;
      const maxX =
        scrollLeft + timelineViewportWidth + RIPPLE_VIEWPORT_OVERSCAN_PX;
      visibleMoves = moves.filter((move) => {
        const fromPx = move.fromSec * zoomPxPerSec;
        const toPx = move.toSec * zoomPxPerSec;
        return Math.max(fromPx, toPx) >= minX && Math.min(fromPx, toPx) <= maxX;
      });
    }
  }

  return (
    <>
      {ripple.cut ? (
        <span
          className="clip-trimmed-span"
          style={{
            left: ripple.cut.start * zoomPxPerSec,
            width: (ripple.cut.end - ripple.cut.start) * zoomPxPerSec,
          }}
          aria-hidden="true"
        />
      ) : null}
      {visibleMoves.map((move) => (
        <RippleArrow
          key={`ripple-${move.key}`}
          from={move.fromSec * zoomPxPerSec}
          to={move.toSec * zoomPxPerSec}
        />
      ))}
    </>
  );
}

export const LaneRippleLayer = memo(LaneRippleLayerView);
