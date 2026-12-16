import { memo, useCallback, useMemo, useRef } from "react";
import { useShallow } from "zustand/react/shallow";
import { presenceAnchor, presenceAnchorProps } from "../presence/anchors";
import { useDawStore } from "../state/dawStore";
import { edgeBounds, within } from "../system/dragBounds";
import { RULER_MIN_SELECTION, Ruler, type RulerEdge } from "../system/Ruler";
import { Playhead } from "./Playhead";
import { resolveRulerRange, useRangeEdgeDrag } from "./rangeEdgeDrag";
import { SessionBandLayer } from "./SessionBandLayer";
import { timelineTestIds } from "./selectors";
import { useRulerWindow } from "./useRulerWindow";
import { useSessionBands } from "./useSessionBands";

type TimelineRulerProps = {
  /** The canvas width in px: the ruler never reaches past it. */
  canvasWidthPx: number;
  /** The time viewport in px, the room beside the headers. */
  viewportPx: number;
  /** The episode length: the ruler's ends and its aria max. */
  sessionSec: number;
  zoomPxPerSec: number;
  /** The phone's fixed line is the needle, so none is drawn here. */
  fixedPlayhead: boolean;
  onSeek: (seconds: number) => void;
  onFit: () => void;
};

const ANCHOR = {
  ...presenceAnchorProps(presenceAnchor("ruler")),
  "data-testid": timelineTestIds.ruler,
};

/**
 * The slider's value: the playhead, in quarter seconds while playing so the
 * ruler re-renders four times a second rather than every frame. Rounds to the
 * nearest quarter so the announced time is never more than an eighth off.
 */
function selectRulerValueSec(s: {
  isPlaying: boolean;
  playheadSec: number;
}): number {
  return s.isPlaying ? Math.round(s.playheadSec * 4) / 4 : s.playheadSec;
}

/**
 * The live ruler: the system Ruler over the DAW store. It is a window of the
 * canvas around the time viewport, so a deep zoom draws a few screenfuls of
 * ticks rather than the whole canvas. The needle is the store-driven `Playhead`,
 * which moves by transform, so a playing playhead re-renders nothing here.
 */
export const TimelineRuler = memo(function TimelineRuler({
  canvasWidthPx,
  viewportPx,
  sessionSec,
  zoomPxPerSec,
  fixedPlayhead,
  onSeek,
  onFit,
}: TimelineRulerProps) {
  const playhead = useDawStore(selectRulerValueSec);
  const covered = useDawStore((s) => s.rulerCovered);
  const { project, selection, rangeArmed, rangeDraft } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      selection: s.selection,
      rangeArmed: s.rangeArmed,
      rangeDraft: s.rangeDraft,
    })),
  );
  const { left, width } = useRulerWindow(canvasWidthPx, viewportPx);
  const scrubFrom = useRef(0);
  const scrubStart = useCallback(() => {
    scrubFrom.current = useDawStore.getState().playheadSec;
    return true;
  }, []);
  const scrub = useCallback((seconds: number) => onSeek(seconds), [onSeek]);
  const scrubEnd = useCallback(
    (committed: boolean) => {
      if (!committed) onSeek(scrubFrom.current);
    },
    [onSeek],
  );
  const rulerRange = useMemo(
    () =>
      resolveRulerRange(project, selection, rangeArmed, rangeDraft, sessionSec),
    [project, selection, rangeArmed, rangeDraft, sessionSec],
  );
  const rangeSelection = useMemo(
    () =>
      rulerRange ? { start: rulerRange.start, end: rulerRange.end } : undefined,
    [rulerRange],
  );
  const {
    apply: applyRulerRange,
    start: rangeDragStart,
    drag: rangeDrag,
    end: rangeDragEnd,
  } = useRangeEdgeDrag(sessionSec);
  const rangeNudge = useCallback(
    (edge: RulerEdge, deltaSec: number) => {
      const state = useDawStore.getState();
      if (state.joinMutationInFlight) return;
      const current = resolveRulerRange(
        state.project,
        state.selection,
        state.rangeArmed,
        state.rangeDraft,
        sessionSec,
      );
      if (!current || current.trackIds.length === 0) return;
      const bounds = edgeBounds(
        edge,
        { start: current.start, end: current.end },
        sessionSec,
        RULER_MIN_SELECTION,
      );
      const nextVal = within(bounds, current[edge] + deltaSec);
      const nextStart = edge === "start" ? nextVal : current.start;
      const nextEnd = edge === "end" ? nextVal : current.end;
      applyRulerRange(nextStart, nextEnd, current.trackIds);
    },
    [sessionSec, applyRulerRange],
  );
  const bands = useSessionBands();
  const tints = useMemo(
    () =>
      bands.map((b) => ({
        id: b.sessionId,
        start: b.start,
        end: b.end,
        label: "",
      })),
    [bands],
  );
  return (
    <div
      className="timeline-ruler"
      role="presentation"
      onDoubleClick={(event) => {
        if (!(event.target as Element).closest("button")) onFit();
      }}
    >
      <div className="timeline-ruler-window" style={{ insetInlineStart: left }}>
        <Ruler
          start={left / zoomPxPerSec}
          pxPerSecond={zoomPxPerSec}
          width={width}
          duration={sessionSec}
          playhead={playhead}
          hidePlayhead
          selection={rangeSelection}
          readOnly={!rulerRange || rulerRange.trackIds.length === 0}
          sessions={tints}
          covered={covered}
          anchorProps={ANCHOR}
          onSeek={onSeek}
          onScrubStart={scrubStart}
          onScrub={scrub}
          onScrubEnd={scrubEnd}
          onSelectionDragStart={rangeDragStart}
          onSelectionDrag={rangeDrag}
          onSelectionDragEnd={rangeDragEnd}
          onSelectionNudge={rangeNudge}
        />
        {bands.length > 0 ? (
          <SessionBandLayer
            bands={bands}
            start={left / zoomPxPerSec}
            width={width}
            pxPerSecond={zoomPxPerSec}
          />
        ) : null}
      </div>
      {fixedPlayhead ? null : <Playhead height="100%" />}
    </div>
  );
});
