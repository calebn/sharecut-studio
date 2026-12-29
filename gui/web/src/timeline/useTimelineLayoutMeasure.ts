import {
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { shallow } from "zustand/shallow";
import { useShortTouchScreen } from "../hooks/useShortTouchScreen";
import { useDawStore } from "../state/dawStore";
import { useRem } from "../system/useRem";
import type { PointerKind } from "../types/pointerKind";
import type { ProjectView, Selection } from "../types/project";
import { useResizeObserver } from "../ui/useResizeObserver";
import { EMPTY_ARR } from "../utils/empty";
import type { LaneHeightMode } from "../utils/laneHeightPref";
import { LANE_HEIGHT, markerRowHeight } from "../utils/layout";
import {
  measureTimelineColumns,
  timelineHeaderEl,
} from "../utils/timelineViewport";
import { clippingFlags } from "./clippingFlags";
import { chapterMarkerId } from "./laneMarkers";
import {
  clearShortLanes,
  fitDrawnLaneHeight,
  useShortLaneRefit,
} from "./shortLaneFit";
import {
  type LaneFit,
  markerLaneHeight,
  markerRows,
  shortTouchFit,
  useGestureStable,
} from "./timelineMetrics";
import { useShotLaneHeight } from "./useShotLaneHeight";

export type TimelineProject = Pick<
  ProjectView,
  | "tracks"
  | "clips"
  | "timeline_duration_sec"
  | "comments"
  | "envelopes"
  | "applied_edits"
  | "pending_edits"
  | "chapters"
  | "social_clips"
  | "render_status"
>;

type UseTimelineLayoutMeasureInputs = {
  areaRef: RefObject<HTMLDivElement | null>;
  scrollRef: RefObject<HTMLDivElement | null>;
  project: TimelineProject | null;
  selection: Selection | null;
  fixedPlayhead: boolean;
  pointerKind: PointerKind;
  laneHeightMode: LaneHeightMode;
  laneHeightPx: number;
  userZoomed: boolean;
  followingClientId: string | null;
  setTimelineViewportWidth: (px: number) => void;
  moving: boolean;
  measure: () => void;
};

/**
 * Marker row derivation, responsive lane-height fitting, stage column
 * measurements, and auto-fit-to-window measurement orchestration.
 */
export function useTimelineLayoutMeasure({
  areaRef,
  scrollRef,
  project,
  selection,
  fixedPlayhead,
  pointerKind,
  laneHeightMode,
  laneHeightPx,
  userZoomed,
  followingClientId,
  setTimelineViewportWidth,
  moving,
  measure,
}: UseTimelineLayoutMeasureInputs) {
  const fitToWindow = useDawStore((s) => s.fitToWindow);
  // One measurement of the scroller drives the fit, the lead pads, the fixed
  // line, the center math and the stage edges, so they cannot disagree.
  const [columns, setColumns] = useState({
    headerOffsetPx: 0,
    timeViewportPx: 0,
  });

  // Fit-to-window lanes: few tracks grow to fill the stage. The stage height
  // lives in a ref; state changes only when the whole-px lane height does, so
  // a vertical resize (e.g. the tabs splitter) does not re-render every clip.
  const projectClipTracks = project?.clips.tracks;
  const projectTracks = project?.tracks;
  const chapters = project?.chapters ?? EMPTY_ARR;
  const socialClips = project?.social_clips ?? EMPTY_ARR;
  const comments = project?.comments ?? EMPTY_ARR;
  const clipFlags = useMemo(
    () =>
      projectClipTracks && projectTracks
        ? clippingFlags(projectClipTracks, projectTracks)
        : EMPTY_ARR,
    [projectClipTracks, projectTracks],
  );
  const selectedMarkerId =
    selection?.kind === "chapter"
      ? chapterMarkerId({ time: selection.time, title: selection.id })
      : selection?.kind === "social" || selection?.kind === "comment"
        ? selection.id
        : null;
  const selectedMarkerIds = useMemo(
    () => (selectedMarkerId ? [selectedMarkerId] : EMPTY_ARR),
    [selectedMarkerId],
  );
  const liveRows = useMemo(
    () =>
      markerRows({
        chapters,
        socialClips,
        comments,
        clippingFlags: clipFlags,
      }),
    [chapters, socialClips, comments, clipFlags],
  );
  const remPx = useRem(scrollRef);
  const shortTouchScreen = useShortTouchScreen();
  const touchLanes = fixedPlayhead || pointerKind === "coarse";
  const shortRemPx = shortTouchScreen ? remPx : null;
  const laneFit = useMemo<LaneFit>(
    () =>
      shortRemPx != null
        ? shortTouchFit(shortRemPx)
        : { kind: touchLanes ? "touch" : "pointer" },
    [shortRemPx, touchLanes],
  );
  const markerRowHeightPx = markerRowHeight(remPx);
  const shotLaneHeightPx = useShotLaneHeight(remPx, shortTouchScreen);
  // Everything between the ruler and the tracks: camera shots, then markers.
  const liveMarkerLaneHeightPx =
    shotLaneHeightPx + markerLaneHeight(liveRows, remPx);
  const trackCount = project?.tracks.length ?? 0;
  const [fittedLaneHeight, setFittedLaneHeight] = useState(LANE_HEIGHT);
  const fittedLaneHeightRef = useRef(LANE_HEIGHT);
  const stageHeightRef = useRef(0);
  const fitInputsRef = useRef({
    trackCount,
    markerLaneHeightPx: liveMarkerLaneHeightPx,
    mode: laneHeightMode,
    fixedPx: laneHeightPx,
    fit: laneFit,
  });
  const refitLanes = useCallback(() => {
    const inputs = fitInputsRef.current;
    const next = fitDrawnLaneHeight(
      scrollRef.current,
      inputs,
      stageHeightRef.current,
    );
    useDawStore.getState().setDrawnLaneHeightPx(next);
    if (next !== fittedLaneHeightRef.current) {
      fittedLaneHeightRef.current = next;
      setFittedLaneHeight(next);
    }
  }, [scrollRef]);

  // Tracks, marker rows, or the height mode/preference changed without a
  // resize: re-resolve from the last measured stage. Declared before the
  // observer so its inputs are current.
  useLayoutEffect(() => {
    fitInputsRef.current = {
      trackCount,
      markerLaneHeightPx: liveMarkerLaneHeightPx,
      mode: laneHeightMode,
      fixedPx: laneHeightPx,
      fit: laneFit,
    };
    refitLanes();
  }, [
    trackCount,
    liveMarkerLaneHeightPx,
    laneHeightMode,
    laneHeightPx,
    laneFit,
    refitLanes,
  ]);

  // Lane geometry as drawn: held still while a move / trim / fade / envelope
  // drag is active (children hold via useHoldTimelineMetrics, or the envelope
  // drag's pointerdown via useTimelineGestureHold).
  const liveLayout = useMemo(
    () => ({
      laneHeight: fittedLaneHeight,
      markerLaneHeightPx: liveMarkerLaneHeightPx,
      shotLaneHeightPx,
    }),
    [fittedLaneHeight, liveMarkerLaneHeightPx, shotLaneHeightPx],
  );
  const { value: layout, hold: holdLayout } = useGestureStable(liveLayout);
  useEffect(() => (moving ? holdLayout() : undefined), [moving, holdLayout]);

  // The last fit (time viewport, session length). An effect re-run for any
  // other project change (comments, render status…) must not refit, which
  // would abort waveform work and rewrite a fixed playhead's scroll.
  const fittedRef = useRef<{ widthPx: number; sessionSec: number } | null>(
    null,
  );
  const runMeasure = () => {
    const el = scrollRef.current;
    if (!el || !project) {
      return;
    }
    const sessionSec = project.timeline_duration_sec;
    const { scrollbarInlinePx, scrollbarBlockPx, ...next } =
      measureTimelineColumns(el);
    setColumns((prev) => (shallow(prev, next) ? prev : next));
    // Only the stage edges read the scrollbar insets: write them straight
    // to the area, so a scrollbar coming or going moves the edges in this
    // frame without re-rendering the timeline.
    const areaStyle = areaRef.current?.style;
    areaStyle?.setProperty(
      "--timeline-scrollbar-inline",
      `${scrollbarInlinePx}px`,
    );
    areaStyle?.setProperty(
      "--timeline-scrollbar-block",
      `${scrollbarBlockPx}px`,
    );
    const timeWidth = next.timeViewportPx;
    setTimelineViewportWidth(timeWidth);
    stageHeightRef.current = el.clientHeight;
    // Fixed mode ignores the stage height; the layout effect above
    // re-resolves when the mode or fixed px changes.
    const { mode, fit } = fitInputsRef.current;
    if (mode === "fit" || fit.kind === "touchShort") {
      refitLanes();
    }
    if (useDawStore.getState().followingClientId) {
      return;
    }
    // A hidden timeline still has the store fit the estimated width: refit once shown.
    if (timeWidth <= 0) fittedRef.current = null;
    const fitted = fittedRef.current;
    if (
      !userZoomed &&
      timeWidth > 0 &&
      (fitted?.widthPx !== timeWidth || fitted.sessionSec !== sessionSec)
    ) {
      fittedRef.current = { widthPx: timeWidth, sessionSec };
      fitToWindow(timeWidth);
    }
  };

  // First measure in a layout effect so the first frame is already fitted;
  // re-measure when the fit inputs change without a resize.
  useLayoutEffect(() => {
    measure();
  }, [
    measure,
    project,
    userZoomed,
    fitToWindow,
    followingClientId,
    refitLanes,
    setTimelineViewportWidth,
  ]);
  useShortLaneRefit(scrollRef, refitLanes);
  useResizeObserver(
    [scrollRef, () => timelineHeaderEl(scrollRef.current)],
    measure,
    project != null,
  );

  // Unmounting (shell switch, project close) drops the measured width and
  // drawn lane height, so the next timeline's first render uses the shell
  // estimate and a height step falls back to the saved fixed px.
  useLayoutEffect(
    () => () => {
      clearShortLanes(scrollRef.current);
      const s = useDawStore.getState();
      s.resetTimelineViewportWidth();
      s.setDrawnLaneHeightPx(null);
    },
    [scrollRef],
  );

  // Stable context value: a new object would re-render the headers column and
  // every metrics reader too.
  const metrics = useMemo(
    () => ({
      laneHeight: layout.laneHeight,
      markerLaneHeight: layout.markerLaneHeightPx,
    }),
    [layout.laneHeight, layout.markerLaneHeightPx],
  );

  return {
    columns,
    chapters,
    socialClips,
    comments,
    clipFlags,
    selectedMarkerIds,
    markerRowHeightPx,
    layout,
    holdLayout,
    metrics,
    runMeasure,
  };
}
