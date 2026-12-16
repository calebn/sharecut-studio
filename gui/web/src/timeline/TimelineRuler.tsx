import { memo, useCallback, useMemo, useRef } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  clampSpan,
  makeRangeTarget,
  resolveSelectionRange,
} from "../edit/rangeSelection";
import { presenceAnchor, presenceAnchorProps } from "../presence/anchors";
import { useDawStore } from "../state/dawStore";
import { isRangeSelection } from "../state/selection";
import type { RangeDraft } from "../state/types";
import { edgeBounds, within } from "../system/dragBounds";
import { RULER_MIN_SELECTION, Ruler, type RulerEdge } from "../system/Ruler";
import { round3 } from "../system/rulerMath";
import type { ProjectView, Selection } from "../types/project";
import { captureTimelineSelectionRestore } from "./captureTimelineSelectionRestore";
import { Playhead } from "./Playhead";
import { chosenScope } from "./rangeFieldPlan";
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

function resolveRulerRange(
  project: ProjectView | null,
  selection: Selection,
  rangeArmed: boolean,
  rangeDraft: RangeDraft | null,
  sessionSec: number,
): { start: number; end: number; trackIds: readonly string[] } | null {
  if (!project) return null;
  if (selection?.kind === "range") {
    const intervals = selection.target.intervals;
    if (intervals.length !== 1) return null;
    const iv = intervals[0]!;
    return {
      start: iv.start,
      end: iv.end,
      trackIds: chosenScope(project, selection.target.track_ids),
    };
  }
  if (selection?.kind === "transcriptRange") {
    const res = resolveSelectionRange(project, selection);
    if (res.targets.length !== 1) return null;
    const target = res.targets[0]!;
    if (target.intervals.length !== 1) return null;
    const iv = target.intervals[0]!;
    return {
      start: iv.start,
      end: iv.end,
      trackIds: chosenScope(project, target.track_ids),
    };
  }
  if (rangeArmed && rangeDraft != null && !isRangeSelection(selection)) {
    const span = clampSpan(rangeDraft, sessionSec);
    if (!span) return null;
    return {
      start: span.start,
      end: span.end,
      trackIds: chosenScope(project, rangeDraft.trackIds),
    };
  }
  return null;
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
  const rangeDragRestore = useRef<{
    restoreSelection: ReturnType<typeof captureTimelineSelectionRestore>;
    rangeArmed: boolean;
    rangeDraft: RangeDraft | null;
    epoch: number;
    painted: Selection;
    moved: boolean;
    start: number;
    end: number;
    trackIds: readonly string[];
  } | null>(null);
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
  const applyRulerRange = useCallback(
    (nextStart: number, nextEnd: number, trackIds: readonly string[]) => {
      const liveProject = useDawStore.getState().project;
      if (!liveProject || trackIds.length === 0) return false;
      const s = round3(nextStart);
      const e = round3(nextEnd);
      if (e - s < RULER_MIN_SELECTION) return false;
      const target = makeRangeTarget(
        liveProject,
        [{ start: s, end: e }],
        trackIds,
      );
      if (!target) return false;
      useDawStore
        .getState()
        .setSelection({ kind: "range", target }, { shownOn: ["timeline"] });
      return true;
    },
    [],
  );
  const rangeDragStart = useCallback(
    (_edge: RulerEdge) => {
      const state = useDawStore.getState();
      const current = resolveRulerRange(
        state.project,
        state.selection,
        state.rangeArmed,
        state.rangeDraft,
        sessionSec,
      );
      if (
        !current ||
        current.trackIds.length === 0 ||
        state.joinMutationInFlight
      )
        return false;
      rangeDragRestore.current = {
        restoreSelection: captureTimelineSelectionRestore(state),
        rangeArmed: state.rangeArmed,
        rangeDraft: state.rangeDraft,
        epoch: state.projectEpoch,
        painted: state.selection,
        moved: false,
        start: current.start,
        end: current.end,
        trackIds: current.trackIds,
      };
      return true;
    },
    [sessionSec],
  );
  const rangeDrag = useCallback(
    (edge: RulerEdge, drag: { seconds: number }) => {
      const snap = rangeDragRestore.current;
      if (!snap) return;
      const state = useDawStore.getState();
      if (
        state.projectEpoch !== snap.epoch ||
        state.selection !== snap.painted ||
        state.joinMutationInFlight
      ) {
        rangeDragRestore.current = null;
        return;
      }
      const nextStart = edge === "start" ? drag.seconds : snap.start;
      const nextEnd = edge === "end" ? drag.seconds : snap.end;
      if (applyRulerRange(nextStart, nextEnd, snap.trackIds)) {
        snap.moved = true;
        snap.painted = useDawStore.getState().selection;
      }
    },
    [applyRulerRange],
  );
  const rangeDragEnd = useCallback((_edge: RulerEdge, committed: boolean) => {
    const snap = rangeDragRestore.current;
    rangeDragRestore.current = null;
    if (committed || !snap || !snap.moved) return;
    const state = useDawStore.getState();
    if (state.projectEpoch !== snap.epoch || state.selection !== snap.painted) {
      return;
    }
    const previous = snap.restoreSelection(state);
    if (previous === undefined) return;
    state.setSelection(previous, { shownOn: ["timeline"] });
    if (snap.rangeArmed && snap.rangeDraft) state.armRange(snap.rangeDraft);
  }, []);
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
