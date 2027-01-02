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

function useHeaderElResolver(scrollRef: RefObject<HTMLDivElement | null>) {
  const headerRef = useRef<{
    scroll: HTMLElement | null;
    lockChildren: number;
    header: HTMLElement | null;
  }>({ scroll: null, lockChildren: -1, header: null });
  return useCallback(() => {
    const el = scrollRef.current;
    if (!el) return null;
    const lockChildren = el.firstElementChild?.childElementCount ?? 0;
    const cached = headerRef.current;
    if (
      cached.scroll === el &&
      cached.lockChildren === lockChildren &&
      (cached.header === null || cached.header.isConnected)
    ) {
      return cached.header;
    }
    const header = timelineHeaderEl(el);
    headerRef.current = { scroll: el, lockChildren, header };
    return header;
  }, [scrollRef]);
}

function useTimelineMarkerSummary(
  project: TimelineProject | null,
  selection: Selection | null,
  scrollRef: RefObject<HTMLDivElement | null>,
  fixedPlayhead: boolean,
  pointerKind: PointerKind,
) {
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
  return {
    chapters,
    socialClips,
    comments,
    clipFlags,
    selectedMarkerIds,
    markerRowHeightPx,
    shotLaneHeightPx,
    liveMarkerLaneHeightPx:
      shotLaneHeightPx + markerLaneHeight(liveRows, remPx),
    laneFit,
  };
}

function useTimelineFitMeasurement(opts: {
  areaRef: RefObject<HTMLDivElement | null>;
  scrollRef: RefObject<HTMLDivElement | null>;
  project: TimelineProject | null;
  userZoomed: boolean;
  followingClientId: string | null;
  fitToWindow: (px: number) => void;
  setTimelineViewportWidth: (px: number) => void;
  setColumns: React.Dispatch<
    React.SetStateAction<{ headerOffsetPx: number; timeViewportPx: number }>
  >;
  stageHeightRef: React.MutableRefObject<number>;
  fitInputsRef: React.MutableRefObject<{
    trackCount: number;
    markerLaneHeightPx: number;
    mode: LaneHeightMode;
    fixedPx: number;
    fit: LaneFit;
  }>;
  refitLanes: () => void;
  measure: () => void;
}) {
  const {
    areaRef,
    scrollRef,
    project,
    userZoomed,
    followingClientId,
    fitToWindow,
    setTimelineViewportWidth,
    setColumns,
    stageHeightRef,
    fitInputsRef,
    refitLanes,
    measure,
  } = opts;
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
  const resolveHeaderEl = useHeaderElResolver(scrollRef);
  useShortLaneRefit(scrollRef, refitLanes);
  useResizeObserver([scrollRef, resolveHeaderEl], measure, project != null);
  return runMeasure;
}

function useLaneFitState(opts: {
  scrollRef: RefObject<HTMLDivElement | null>;
  trackCount: number;
  liveMarkerLaneHeightPx: number;
  shotLaneHeightPx: number;
  laneHeightMode: LaneHeightMode;
  laneHeightPx: number;
  laneFit: LaneFit;
  moving: boolean;
}) {
  const {
    scrollRef,
    trackCount,
    liveMarkerLaneHeightPx,
    shotLaneHeightPx,
    laneHeightMode,
    laneHeightPx,
    laneFit,
    moving,
  } = opts;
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
    const next = fitDrawnLaneHeight(
      scrollRef.current,
      fitInputsRef.current,
      stageHeightRef.current,
    );
    useDawStore.getState().setDrawnLaneHeightPx(next);
    if (next !== fittedLaneHeightRef.current) {
      fittedLaneHeightRef.current = next;
      setFittedLaneHeight(next);
    }
  }, [scrollRef]);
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
  return { layout, holdLayout, stageHeightRef, fitInputsRef, refitLanes };
}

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
  const [columns, setColumns] = useState({
    headerOffsetPx: 0,
    timeViewportPx: 0,
  });
  const {
    chapters,
    socialClips,
    comments,
    clipFlags,
    selectedMarkerIds,
    markerRowHeightPx,
    shotLaneHeightPx,
    liveMarkerLaneHeightPx,
    laneFit,
  } = useTimelineMarkerSummary(
    project,
    selection,
    scrollRef,
    fixedPlayhead,
    pointerKind,
  );
  const { layout, holdLayout, stageHeightRef, fitInputsRef, refitLanes } =
    useLaneFitState({
      scrollRef,
      trackCount: project?.tracks.length ?? 0,
      liveMarkerLaneHeightPx,
      shotLaneHeightPx,
      laneHeightMode,
      laneHeightPx,
      laneFit,
      moving,
    });
  const runMeasure = useTimelineFitMeasurement({
    areaRef,
    scrollRef,
    project,
    userZoomed,
    followingClientId,
    fitToWindow,
    setTimelineViewportWidth,
    setColumns,
    stageHeightRef,
    fitInputsRef,
    refitLanes,
    measure,
  });
  useLayoutEffect(
    () => () => {
      clearShortLanes(scrollRef.current);
      const s = useDawStore.getState();
      s.resetTimelineViewportWidth();
      s.setDrawnLaneHeightPx(null);
    },
    [scrollRef],
  );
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
