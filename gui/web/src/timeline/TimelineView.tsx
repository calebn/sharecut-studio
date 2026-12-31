import {
  memo,
  type ReactNode,
  useCallback,
  useEffect,
  useInsertionEffect,
  useMemo,
  useRef,
  useSyncExternalStore,
} from "react";
import { runPointerCommand } from "../commands/pointer";
import { clipBleedSession } from "../edit/clipBleedSession";
import type { ClipMovePointerInfo, ClipSelectMods } from "../edit/clipMove";
import { cancelClipPlacement } from "../edit/clipPlacement";
import { resolveTranscriptLaneTarget } from "../edit/rangeSelection";
import { useProsodyOverlayViews } from "../prosody/useProsodyOverlay";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { playheadScrollRegistry } from "../state/playheadScrollRegistry";
import { selectedClipIdsOf, selectedTrackIdsOf } from "../state/selection";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import type { DawState } from "../state/types";
import { pickDaw, useDaw } from "../state/useDaw";
import type { ProsodyOverlayTrack } from "../types/prosody";
import { pendingEditTrackIds } from "../utils/edits";
import { EMPTY_ARR } from "../utils/empty";
import { isPlayheadOffscreen } from "../utils/timelineFollow";
import { clientXToTimelineSec } from "../utils/timelinePointer";
import {
  domToLogicalScrollLeft,
  timelineHeaderEl,
} from "../utils/timelineViewport";
import { useStableCallback } from "../utils/useStableCallback";
import {
  getRasterBackend,
  type RasterBackendState,
  subscribeRasterBackend,
} from "../waveform/rasterClient";
import { selectFollowColorIndex } from "./followTarget";
import {
  appliedRecordTrackIds,
  envelopeTrackIds,
  useByTrack,
} from "./laneOverlaySlices";
import { seekOnTimeline, selectOnTimeline } from "./selectOnTimeline";
import {
  TimelineLoadingShell,
  TimelineStageContent,
} from "./TimelineStageContent";
import { attachTimelineZoomGestures } from "./timelineZoomGestures";
import { useActiveLane } from "./useActiveLane";
import { useFixedPlayheadScroll } from "./useFixedPlayheadScroll";
import { useRangeGesture } from "./useRangeGesture";
import { useSplitAtPointer } from "./useSplitAtPointer";
import { useTimelineClipMove } from "./useTimelineClipMove";
import { revealPlayhead } from "./useTimelineFollow";
import { useTimelineHitRouting } from "./useTimelineHitRouting";
import { useTimelineLayoutMeasure } from "./useTimelineLayoutMeasure";
import { useTouchPress } from "./useTouchPress";

type Props = {
  /** Phone Timeline mode: playhead fixed at viewport center; scrub by scrolling. */
  fixedPlayhead?: boolean;
  /** Desktop/tablet track headers locked into the same scroller as the lanes. */
  headerSlot?: ReactNode;
};

const selectTimelineViewFields = pickDaw(
  "projectPath",
  "zoomPxPerSec",
  "setScrollLeft",
  "selection",
  "rangeArmed",
  "userZoomed",
  "setTimelineFocused",
  "layers",
  "sessionRegion",
  "lastAgentQuery",
  "isPlaying",
  "selectClip",
  "guestMode",
  "shareCapabilities",
  "followingClientId",
  "setTimelineViewportWidth",
  "laneHeightMode",
  "laneHeightPx",
  "pointerKind",
);

const selectTimelineProject = (s: DawState) => {
  const p = s.project;
  if (!p) {
    return null;
  }
  return {
    tracks: p.tracks,
    clips: p.clips,
    timeline_duration_sec: p.timeline_duration_sec,
    comments: p.comments,
    envelopes: p.envelopes,
    applied_edits: p.applied_edits,
    pending_edits: p.pending_edits,
    chapters: p.chapters,
    social_clips: p.social_clips,
    render_status: p.render_status,
  };
};

export function TimelineViewView({ fixedPlayhead = false, headerSlot }: Props) {
  const {
    projectPath,
    zoomPxPerSec,
    setScrollLeft,
    selection,
    rangeArmed,
    userZoomed,
    setTimelineFocused,
    layers,
    sessionRegion,
    lastAgentQuery,
    isPlaying,
    selectClip,
    guestMode,
    shareCapabilities,
    followingClientId,
    setTimelineViewportWidth,
    laneHeightMode,
    laneHeightPx,
    pointerKind,
  } = useDaw(selectTimelineViewFields);
  const selectedTrackIds = selectedTrackIdsOf(selection);
  const selectedClipIds = selectedClipIdsOf(selection);
  const followColorIndex = useDawStore(selectFollowColorIndex);
  const waveformBackend = useSyncExternalStore(
    subscribeRasterBackend,
    getRasterBackend,
    (): RasterBackendState => "none",
  );
  const project = useDaw(selectTimelineProject);
  const scriptProject = useDawStore((state) =>
    state.selection?.kind === "transcriptRange" ? state.project : null,
  );
  // Use the same word-to-clip mapping as range actions without changing the Script selection.
  const laneSelection = useMemo(() => {
    if (selection?.kind !== "transcriptRange" || !scriptProject)
      return selection;
    const target = resolveTranscriptLaneTarget(scriptProject, selection);
    return target ? { kind: "range" as const, target } : selection;
  }, [scriptProject, selection]);
  const bleedInspection = useSyncExternalStore(
    clipBleedSession.subscribe,
    clipBleedSession.getSnapshot,
    clipBleedSession.getSnapshot,
  );
  // `aligned` draws lane geometry; `latest` feeds the status summary so it does not blank and
  // re-announce after every clip edit.
  const { aligned: prosody, latest: prosodyLatest } = useProsodyOverlayViews(
    layers.showProsody,
  );
  const prosodyByTrack = useMemo(
    () =>
      new Map<string, ProsodyOverlayTrack>(
        (prosody?.tracks ?? []).map((t) => [t.track_id, t]),
      ),
    [prosody],
  );
  const areaRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const lanesRef = useRef<HTMLDivElement>(null);
  const hitRouting = useTimelineHitRouting();
  const touchPress = useTouchPress(hitRouting.hitRouter);
  const applyZoomAtRef = useRef<(nextZoom: number, clientX: number) => void>(
    () => undefined,
  );

  const clipMove = useTimelineClipMove({
    projectTracks: project?.tracks,
    projectClipTracks: project?.clips.tracks,
    zoomPxPerSec,
  });

  const runMeasureRef = useRef<() => void>(() => undefined);
  const measure = useStableCallback(() => runMeasureRef.current());
  const layoutMeasure = useTimelineLayoutMeasure({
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
    moving: clipMove.moving,
    measure,
  });
  useInsertionEffect(() => {
    runMeasureRef.current = layoutMeasure.runMeasure;
  });
  const { timeViewportPx, headerOffsetPx } = layoutMeasure.columns;

  const scroll = useFixedPlayheadScroll({
    scrollRef,
    fixedPlayhead,
    timeViewportPx,
    sessionSec: project?.timeline_duration_sec ?? 0,
    zoomPxPerSec,
    followingClientId,
  });
  const {
    leadPx,
    canvas: { widthPx: width, durationSec: canvasSec },
    writeScroll,
  } = scroll;

  useEffect(() => {
    timelineViewportRegistry.setTimelineElement(scrollRef.current);
    timelineViewportRegistry.setLanesElement(lanesRef.current);
    return () => {
      timelineViewportRegistry.setTimelineElement(null);
      timelineViewportRegistry.setLanesElement(null);
    };
  }, [project]);

  useEffect(
    () =>
      playheadScrollRegistry.register("timeline", (mode) => {
        const el = scrollRef.current;
        if (!el || fixedPlayhead) {
          return false;
        }
        if (mode === "if-offscreen") {
          const { playheadSec, zoomPxPerSec, scrollLeft } =
            useDawStore.getState();
          if (
            !isPlayheadOffscreen({
              playheadSec,
              zoomPxPerSec,
              viewportPx: timeViewportPx,
              scrollPx: scrollLeft,
            })
          ) {
            return false;
          }
        }
        return revealPlayhead({ writeScroll, leadPx }, el, {
          viewportPx: timeViewportPx,
          canvasWidthPx: width,
        });
      }),
    [fixedPlayhead, timeViewportPx, width, leadPx, writeScroll],
  );

  const hasProject = Boolean(project);
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) {
      return;
    }
    return attachTimelineZoomGestures(
      el,
      {
        getZoom: () => useDawStore.getState().zoomPxPerSec,
        applyZoomAt: (nextZoom, clientX) => {
          applyZoomAtRef.current(nextZoom, clientX);
        },
        onZoomClaimed: () => setTimelineFocused(true),
      },
      // The whole scroller claims zoom, fixed-playhead lead pads included,
      // except the track headers (mute/solo, reorder).
      { exclude: () => timelineHeaderEl(el) },
    );
  }, [hasProject, setTimelineFocused]);

  useEffect(() => {
    const el = scrollRef.current;
    // Run when sessionRegion changes — not on zoom ticks (pointer anchor).
    if (!el || !sessionRegion || fixedPlayhead) {
      return;
    }
    const z = useDawStore.getState().zoomPxPerSec;
    const left = sessionRegion.start_sec * z;
    const right = sessionRegion.end_sec * z;
    const viewLeft = domToLogicalScrollLeft(el.scrollLeft, leadPx);
    const viewWidth = timeViewportPx;
    const viewRight = viewLeft + viewWidth;
    if (left < viewLeft || right > viewRight) {
      const target = Math.max(0, left - Math.max(40, viewWidth * 0.15));
      writeScroll(el, target, leadPx);
      setScrollLeft(target);
    }
  }, [
    sessionRegion,
    setScrollLeft,
    fixedPlayhead,
    leadPx,
    timeViewportPx,
    writeScroll,
  ]);

  const sessionSec = project?.timeline_duration_sec ?? 0;
  const seekFromRuler = useStableCallback((sec: number) => {
    seekOnTimeline(sec);
    selectOnTimeline(null);
  });
  // fitToWindow sets the scroll; the sync effect writes it.
  const fitFromRuler = useStableCallback(() => runPointerCommand("view.fit"));

  // Lane callbacks: one stable function each, taking the track id first, so
  // memoized lanes and clips see equal props. Hot fields (playhead, scroll)
  // are read at call time.
  const split = useSplitAtPointer(
    lanesRef,
    zoomPxPerSec,
    canvasSec,
    headerOffsetPx,
  );
  const rangeGesture = useRangeGesture(
    lanesRef,
    zoomPxPerSec,
    canvasSec,
    clipMove.isBodyFree,
  );
  const onClipBodyStart = useStableCallback((clipId: string) =>
    clipMove.startBody(clipId, rangeGesture.hasActiveGesture()),
  );
  const onClipBodyEnd = useStableCallback((clipId: string) =>
    clipMove.endBody(clipId),
  );
  const onSeek = useStableCallback((clientX: number, target: HTMLElement) => {
    const sec = clientXToTimelineSec(
      clientX,
      target,
      useDawStore.getState().scrollLeft,
      zoomPxPerSec,
      canvasSec,
    );
    seekOnTimeline(sec);
    selectOnTimeline(null);
  });
  const onSelectClip = useStableCallback(
    (trackId: string, clipId: string, mods?: ClipSelectMods) => {
      if (mods) {
        selectClip(clipId, trackId, mods, { shownOn: ["timeline"] });
        return;
      }
      selectOnTimeline({ kind: "clip", id: clipId, trackId });
    },
  );
  const onSelectBleed = useCallback(
    (trackId: string, clipId: string, key: string) => {
      const current = clipBleedSession.getSnapshot();
      if (
        current?.read.state !== "ready" ||
        current.occurrence.trackId !== trackId ||
        current.occurrence.clipId !== clipId
      )
        return;
      cancelClipPlacement();
      if (!clipBleedSession.select(key)) return;
      selectOnTimeline({
        kind: "bleedAttenuation",
        id: clipId,
        trackId,
        regionKey: key,
      });
    },
    [],
  );
  const onSelectPending = useStableCallback((trackId: string, id: string) =>
    selectOnTimeline({ kind: "pending", id, trackId }),
  );
  const onSelectSeam = useStableCallback((trackId: string, id: string) =>
    selectOnTimeline({ kind: "seam", id, trackId }),
  );
  const onSelectAppliedMute = useStableCallback((trackId: string, id: string) =>
    selectOnTimeline({ kind: "appliedMute", id, trackId }),
  );
  const onClipMovePreview = useStableCallback(
    (clipId: string, info: ClipMovePointerInfo) =>
      clipMove.previewMove(clipId, info),
  );
  const onClipMoveCommit = useStableCallback(
    (clipId: string, info: ClipMovePointerInfo) =>
      clipMove.commitMove(clipId, info),
  );
  const onClipMoveCancel = useStableCallback((clipId: string) =>
    clipMove.cancelMove(clipId),
  );

  // Per-track slices: a lane's own array keeps its identity across renders
  // when nothing on that track changed, so TrackLane's memo bails out for
  // untouched lanes even when another lane's envelope/edit list changed.
  const envelopeSlices = useByTrack(
    project?.envelopes ?? EMPTY_ARR,
    envelopeTrackIds,
  );
  useInsertionEffect(() => {
    if (project) applyZoomAtRef.current = scroll.applyZoomAt;
  }, [project, scroll.applyZoomAt]);
  const pendingEditSlices = useByTrack(
    project?.pending_edits ?? EMPTY_ARR,
    pendingEditTrackIds,
  );
  const { activeLaneId, onLaneFocus } = useActiveLane(
    project?.tracks,
    project?.clips.tracks,
    pendingEditSlices,
    selectedTrackIds,
  );
  const appliedRecordSlices = useByTrack(
    project?.applied_edits.records ?? EMPTY_ARR,
    appliedRecordTrackIds,
  );

  const handlers = useMemo(
    () => ({
      seekFromRuler,
      fitFromRuler,
      onSeek,
      onClipBodyStart,
      onClipBodyEnd,
      onClipMovePreview,
      onClipMoveCommit,
      onClipMoveCancel,
      onSelectBleed,
      onSelectClip,
      onSelectPending,
      onSelectSeam,
      onSelectAppliedMute,
    }),
    [
      seekFromRuler,
      fitFromRuler,
      onSeek,
      onClipBodyStart,
      onClipBodyEnd,
      onClipMovePreview,
      onClipMoveCommit,
      onClipMoveCancel,
      onSelectBleed,
      onSelectClip,
      onSelectPending,
      onSelectSeam,
      onSelectAppliedMute,
    ],
  );

  if (!project) {
    return (
      <TimelineLoadingShell
        areaRef={areaRef}
        scrollRef={scrollRef}
        fixedPlayhead={fixedPlayhead}
        headerSlot={headerSlot}
        scrollBinding={scroll.binding}
        sessionSec={sessionSec}
      />
    );
  }

  return (
    <TimelineStageContent
      project={project}
      projectPath={projectPath}
      fixedPlayhead={fixedPlayhead}
      headerSlot={headerSlot}
      areaRef={areaRef}
      scrollRef={scrollRef}
      lanesRef={lanesRef}
      hitRouting={hitRouting}
      touchPress={touchPress}
      layoutMeasure={layoutMeasure}
      scroll={scroll}
      zoomPxPerSec={zoomPxPerSec}
      sessionSec={sessionSec}
      followingClientId={followingClientId}
      followColorIndex={followColorIndex}
      isPlaying={isPlaying}
      pointerKind={pointerKind}
      waveformBackend={waveformBackend}
      showLevels={layers.showLevels}
      showProsody={layers.showProsody}
      prosodyLatest={prosodyLatest}
      prosodyByTrack={prosodyByTrack}
      selection={selection}
      laneSelection={laneSelection}
      rangeArmed={rangeArmed}
      moving={clipMove.moving}
      sessionRegion={sessionRegion}
      lastAgentQuery={lastAgentQuery}
      selectedTrackIds={selectedTrackIds}
      selectedClipIds={selectedClipIds}
      activeLaneId={activeLaneId}
      onLaneFocus={onLaneFocus}
      envelopeSlices={envelopeSlices}
      appliedRecordSlices={appliedRecordSlices}
      pendingEditSlices={pendingEditSlices}
      lanePreviewsByTrack={clipMove.lanePreviewsByTrack}
      canMoveClips={canApplyPass12(projectPath, guestMode, shareCapabilities)}
      bleedInspection={bleedInspection}
      split={split}
      rangeGesture={rangeGesture}
      handlers={handlers}
    />
  );
}

/**
 * The arrangement view. Memoized: it selects no per-frame store fields, so a
 * playhead, scroll or presence tick re-renders only its leaves.
 */
export const TimelineView = memo(TimelineViewView);
