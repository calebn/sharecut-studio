import {
  type CSSProperties,
  type ReactNode,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import type { ClipBleedSnapshot } from "../edit/clipBleedSession";
import {
  type ClipMovePointerInfo,
  type ClipSelectMods,
  IDLE_LANE_PREVIEW,
  type LaneMovePreview,
} from "../edit/clipMove";
import { presenceColorVar } from "../presence/colors";
import type { PointerKind } from "../types/pointerKind";
import type {
  AppliedEditRecord,
  AutomationEnvelope,
  PendingEditView,
  Selection,
} from "../types/project";
import type { ProsodyOverlay, ProsodyOverlayTrack } from "../types/prosody";
import type { SessionRegion } from "../types/session";
import { bladeTrackIds, dialogueTrackIds } from "../utils/bladeTracks";
import { EMPTY_ARR, EMPTY_CLIPS } from "../utils/empty";
import { COMPACT_LANE_HEIGHT, RULER_HEIGHT } from "../utils/layout";
import { noteZoomPointerClientX } from "../utils/zoomPointer";
import type { RasterBackendState } from "../waveform/rasterClient";
import { WaveformStatusSync } from "../waveform/WaveformStatusSync";
import { AuditionOverlay } from "./AuditionOverlay";
import { CommentPlaybackBubble } from "./CommentPlaybackBubble";
import { CommentSelectionOverlay } from "./CommentSelectionOverlay";
import { FixedPlayheadNeedle } from "./FixedPlayheadNeedle";
import { HitRouterProvider } from "./hitRouterContext";
import {
  sliceSelectionByTrack,
  type TrackSelectionSlice,
} from "./laneSelection";
import { LiveMarkerLane } from "./MarkerLaneHost";
import { PictureLanes } from "./PictureLanes";
import { Playhead } from "./Playhead";
import { ProsodyStatusAnnouncer } from "./ProsodyStatusAnnouncer";
import { PrecisionLayer } from "./precision/PrecisionLayer";
import { RecordingOverlay, RecordingScrollExtent } from "./RecordingOverlay";
import {
  selectChapterOnTimeline,
  selectClippingOnTimeline,
  selectCommentOnTimeline,
  selectSocialOnTimeline,
} from "./selectOnTimeline";
import {
  FollowPlayheadChip,
  SplitGuide,
  TimelineFollowPill,
} from "./TimelineLeaves";
import { TimelinePhysicalOverlays } from "./TimelinePhysicalOverlays";
import { TimelinePresence } from "./TimelinePresence";
import { TimelineRuler } from "./TimelineRuler";
import { TimelineSkeleton } from "./TimelineSkeleton";
import { TrackLane } from "./TrackLane";
import {
  TimelineGestureProvider,
  TimelineMetricsProvider,
} from "./timelineMetrics";
import {
  FixedPlayheadRecenter,
  type ScrollBinding,
  TimelineScrollSync,
  type useFixedPlayheadScroll,
} from "./useFixedPlayheadScroll";
import type { useRangeGesture } from "./useRangeGesture";
import type { useSplitAtPointer } from "./useSplitAtPointer";
import { TimelineFollow } from "./useTimelineFollow";
import type { useTimelineHitRouting } from "./useTimelineHitRouting";
import type {
  TimelineProject,
  useTimelineLayoutMeasure,
} from "./useTimelineLayoutMeasure";
import type { TouchPressProps } from "./useTouchPress";

type ScrollLeavesProps = {
  scrollBinding: ScrollBinding;
  sessionSec: number;
};

function TimelineScrollLeaves({
  scrollBinding,
  sessionSec,
}: ScrollLeavesProps) {
  return (
    <>
      <TimelineScrollSync binding={scrollBinding} />
      <FixedPlayheadRecenter binding={scrollBinding} />
      <TimelineFollow binding={scrollBinding} sessionSec={sessionSec} />
    </>
  );
}

export type TimelineLoadingShellProps = {
  areaRef: RefObject<HTMLDivElement | null>;
  scrollRef: RefObject<HTMLDivElement | null>;
  fixedPlayhead: boolean;
  headerSlot?: ReactNode;
  scrollBinding: ScrollBinding;
  sessionSec: number;
};

/** Loading skeleton shell while no project is loaded on the timeline. */
export function TimelineLoadingShell({
  areaRef,
  scrollRef,
  fixedPlayhead,
  headerSlot,
  scrollBinding,
  sessionSec,
}: TimelineLoadingShellProps) {
  return (
    <div
      ref={areaRef}
      className={`timeline-area${fixedPlayhead ? " timeline-area--fixed-playhead" : ""}${headerSlot ? "" : " timeline-area--headers-outside"}`}
      role="group"
      aria-busy="true"
      aria-label="Loading timeline"
    >
      <div className="timeline-scroll" ref={scrollRef}>
        <div
          className={
            headerSlot
              ? "timeline-lock-inner timeline-lock-inner--headers"
              : "timeline-lock-inner"
          }
        >
          {headerSlot}
          <div className="timeline-time" style={{ minInlineSize: "100%" }}>
            <TimelineSkeleton />
          </div>
        </div>
      </div>
      <TimelineScrollLeaves
        scrollBinding={scrollBinding}
        sessionSec={sessionSec}
      />
    </div>
  );
}

export type TimelineStageHandlers = {
  seekFromRuler: (sec: number) => void;
  fitFromRuler: () => void;
  onSeek: (clientX: number, target: HTMLElement) => void;
  onClipBodyStart: (clipId: string) => boolean;
  onClipBodyEnd: (clipId: string) => void;
  onClipMovePreview: (clipId: string, info: ClipMovePointerInfo) => boolean;
  onClipMoveCommit: (clipId: string, info: ClipMovePointerInfo) => void;
  onClipMoveCancel: (clipId: string) => void;
  onSelectBleed: (trackId: string, clipId: string, key: string) => void;
  onSelectClip: (
    trackId: string,
    clipId: string,
    mods?: ClipSelectMods,
  ) => void;
  onSelectPending: (trackId: string, id: string) => void;
  onSelectSeam: (trackId: string, id: string) => void;
  onSelectAppliedMute: (trackId: string, id: string) => void;
};

export type TimelineStageContentProps = {
  project: TimelineProject;
  projectPath: string;
  fixedPlayhead: boolean;
  headerSlot?: ReactNode;
  areaRef: RefObject<HTMLDivElement | null>;
  scrollRef: RefObject<HTMLDivElement | null>;
  lanesRef: RefObject<HTMLDivElement | null>;
  hitRouting: ReturnType<typeof useTimelineHitRouting>;
  touchPress: TouchPressProps;
  layoutMeasure: ReturnType<typeof useTimelineLayoutMeasure>;
  scroll: ReturnType<typeof useFixedPlayheadScroll>;
  zoomPxPerSec: number;
  sessionSec: number;
  followingClientId: string | null;
  followColorIndex: number | undefined;
  isPlaying: boolean;
  pointerKind: PointerKind;
  waveformBackend: RasterBackendState;
  showLevels: boolean;
  showProsody: boolean;
  prosodyLatest: ProsodyOverlay | null;
  prosodyByTrack: ReadonlyMap<string, ProsodyOverlayTrack>;
  selection: Selection | null;
  laneSelection: Selection | null;
  rangeArmed: boolean;
  moving: boolean;
  sessionRegion: SessionRegion | null;
  lastAgentQuery: string | null;
  selectedTrackIds: readonly string[];
  selectedClipIds: readonly string[];
  activeLaneId: string | null;
  onLaneFocus: (laneId: string) => void;
  envelopeSlices: Readonly<Record<string, readonly AutomationEnvelope[]>>;
  appliedRecordSlices: Readonly<Record<string, readonly AppliedEditRecord[]>>;
  pendingEditSlices: Readonly<Record<string, readonly PendingEditView[]>>;
  lanePreviewsByTrack: Readonly<Record<string, LaneMovePreview>>;
  canMoveClips: boolean;
  bleedInspection: ClipBleedSnapshot | null;
  split: ReturnType<typeof useSplitAtPointer>;
  rangeGesture: ReturnType<typeof useRangeGesture>;
  handlers: TimelineStageHandlers;
};

/** Loaded timeline arrangement DOM tree, geometry CSS vars, and overlays. */
export function TimelineStageContent({
  project,
  projectPath,
  fixedPlayhead,
  headerSlot,
  areaRef,
  scrollRef,
  lanesRef,
  hitRouting,
  touchPress,
  layoutMeasure,
  scroll,
  zoomPxPerSec,
  sessionSec,
  followingClientId,
  followColorIndex,
  isPlaying,
  pointerKind,
  waveformBackend,
  showLevels,
  showProsody,
  prosodyLatest,
  prosodyByTrack,
  selection,
  laneSelection,
  rangeArmed,
  moving,
  sessionRegion,
  lastAgentQuery,
  selectedTrackIds,
  selectedClipIds,
  activeLaneId,
  onLaneFocus,
  envelopeSlices,
  appliedRecordSlices,
  pendingEditSlices,
  lanePreviewsByTrack,
  canMoveClips,
  bleedInspection,
  split,
  rangeGesture,
  handlers,
}: TimelineStageContentProps) {
  const {
    hitRootRef,
    hitRouter,
    chooser,
    create,
    detent,
    choiceHint,
    preHoldRing,
  } = hitRouting;
  const {
    columns: { headerOffsetPx, timeViewportPx },
    chapters,
    socialClips,
    comments,
    clipFlags,
    selectedMarkerIds,
    markerRowHeightPx,
    layout: { shotLaneHeightPx },
    holdLayout,
    metrics,
  } = layoutMeasure;
  const {
    leadPx,
    endLeadPx,
    canvas: { widthPx: width },
  } = scroll;
  const { laneHeight, markerLaneHeight: markerLaneHeightPx } = metrics;
  const laneStackHeight =
    markerLaneHeightPx + project.tracks.length * laneHeight;

  const onTimelinePointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    noteZoomPointerClientX(e.clientX);
  };

  const trackIds = useMemo(
    () => project.tracks.map((track) => track.id),
    [project.tracks],
  );
  const committedSelectionSlices = useRef<
    Readonly<Record<string, TrackSelectionSlice>>
  >({});
  const selectionSlices = useMemo(
    () =>
      sliceSelectionByTrack(
        trackIds,
        project.clips.tracks,
        laneSelection,
        selectedClipIds,
        committedSelectionSlices.current,
        lanePreviewsByTrack,
        pendingEditSlices,
      ),
    [
      trackIds,
      project.clips.tracks,
      laneSelection,
      selectedClipIds,
      lanePreviewsByTrack,
      pendingEditSlices,
    ],
  );
  useLayoutEffect(() => {
    committedSelectionSlices.current = selectionSlices;
  }, [selectionSlices]);
  const dialogueIds = useMemo(
    () => dialogueTrackIds(project.tracks),
    [project.tracks],
  );
  const cutTrackIds = useMemo(
    () =>
      selectedTrackIds.length > 0
        ? bladeTrackIds(selectedTrackIds, dialogueIds)
        : dialogueIds,
    [selectedTrackIds, dialogueIds],
  );

  const lockClass = headerSlot
    ? "timeline-lock-inner timeline-lock-inner--headers"
    : "timeline-lock-inner";
  const selectedCommentId = selection?.kind === "comment" ? selection.id : null;

  return (
    <TimelineMetricsProvider value={metrics}>
      <TimelineGestureProvider value={holdLayout}>
        <HitRouterProvider value={hitRouter}>
          <div
            ref={areaRef}
            className={`timeline-area${fixedPlayhead ? " timeline-area--fixed-playhead" : ""}`}
            data-following={followingClientId ? "" : undefined}
            data-playing={isPlaying}
            data-pointer-kind={pointerKind}
            data-waveform-backend={waveformBackend}
            data-lane-density={
              laneHeight < COMPACT_LANE_HEIGHT ? "compact" : undefined
            }
            style={
              {
                // Timeline px geometry from utils/layout.ts; timeline.css reads it.
                "--ruler-height": `${RULER_HEIGHT}px`,
                "--marker-row-height": `${markerRowHeightPx}px`,
                "--lane-height": `${laneHeight}px`,
                "--marker-lane-height": `${markerLaneHeightPx}px`,
                // The stage edges start past the header column (this changes
                // only when the header resizes). measure() writes the scrollbar
                // insets directly.
                "--timeline-header-offset": `${headerOffsetPx}px`,
                // Only fixed-playhead CSS reads these; keep them off other
                // views so a resize there restyles nothing.
                ...(fixedPlayhead
                  ? {
                      "--timeline-lead": `${leadPx}px`,
                      "--timeline-lead-end": `${endLeadPx}px`,
                    }
                  : {}),
                ...(followingClientId
                  ? {
                      "--presence-color": presenceColorVar(followColorIndex),
                    }
                  : {}),
              } as CSSProperties
            }
          >
            <WaveformStatusSync />
            {showProsody ? (
              <ProsodyStatusAnnouncer overlay={prosodyLatest} />
            ) : null}
            {fixedPlayhead ? (
              <FixedPlayheadNeedle
                headerOffsetPx={headerOffsetPx}
                timeViewportPx={timeViewportPx}
              >
                <FollowPlayheadChip />
              </FixedPlayheadNeedle>
            ) : null}
            <div
              className="timeline-scroll"
              ref={scrollRef}
              tabIndex={fixedPlayhead ? undefined : -1}
              onScroll={scroll.onScroll}
              onPointerMove={onTimelinePointerMove}
            >
              <div className={lockClass}>
                {headerSlot}
                <div className="timeline-time" style={{ width }}>
                  <RecordingOverlay
                    zoomPxPerSec={zoomPxPerSec}
                    trailingPadPx={endLeadPx}
                  />
                  <TimelineRuler
                    canvasWidthPx={width}
                    viewportPx={timeViewportPx}
                    sessionSec={sessionSec}
                    zoomPxPerSec={zoomPxPerSec}
                    fixedPlayhead={fixedPlayhead}
                    onSeek={handlers.seekFromRuler}
                    onFit={handlers.fitFromRuler}
                  />
                  <PictureLanes
                    heightPx={shotLaneHeightPx}
                    width={width}
                    pxPerSec={zoomPxPerSec}
                    endSec={sessionSec}
                  />
                  <div
                    ref={hitRootRef}
                    className="timeline-hit-root"
                    data-touch-press=""
                    style={{ position: "relative", width }}
                    {...touchPress}
                  >
                    <LiveMarkerLane
                      chapters={chapters}
                      socialClips={socialClips}
                      comments={comments}
                      selected={selectedMarkerIds}
                      zoomPxPerSec={zoomPxPerSec}
                      width={width}
                      duration={sessionSec}
                      onSelectChapter={selectChapterOnTimeline}
                      onSelectSocial={selectSocialOnTimeline}
                      onSelectComment={selectCommentOnTimeline}
                      clippingFlags={clipFlags}
                      onSelectClipping={selectClippingOnTimeline}
                    />
                    <div
                      ref={lanesRef}
                      onPointerDownCapture={(e) => {
                        split.onPointerDownCapture(e);
                        rangeGesture.captureDown(e);
                      }}
                      onPointerMoveCapture={rangeGesture.captureMove}
                      onPointerUpCapture={rangeGesture.captureUp}
                      onPointerCancelCapture={rangeGesture.captureCancel}
                      onLostPointerCaptureCapture={
                        rangeGesture.captureLostCapture
                      }
                      onClickCapture={(e) => {
                        if (!split.onClickCapture(e))
                          rangeGesture.captureClick(e);
                      }}
                      data-range-armed={rangeArmed || undefined}
                      className={moving ? "timeline-clip-moving" : undefined}
                      style={{ position: "relative" }}
                      onPointerMove={split.onPointerMove}
                      onPointerLeave={split.onPointerLeave}
                    >
                      {sessionRegion && (
                        <AuditionOverlay
                          className="range-overlay"
                          startSec={sessionRegion.start_sec}
                          endSec={sessionRegion.end_sec}
                          zoomPxPerSec={zoomPxPerSec}
                          height={laneStackHeight - markerLaneHeightPx}
                          label={
                            lastAgentQuery
                              ? `Agent range · ${lastAgentQuery}`
                              : "Agent range"
                          }
                        />
                      )}
                      {selection?.kind === "comment" &&
                        (() => {
                          const selectedComment = comments.find(
                            (c) => c.id === selection.id,
                          );
                          return selectedComment ? (
                            <CommentSelectionOverlay
                              comment={selectedComment}
                              zoomPxPerSec={zoomPxPerSec}
                              height={laneStackHeight - markerLaneHeightPx}
                            />
                          ) : null;
                        })()}
                      {!fixedPlayhead ? (
                        <Playhead
                          height={laneStackHeight - markerLaneHeightPx}
                        />
                      ) : null}
                      <CommentPlaybackBubble
                        comments={comments}
                        zoomPxPerSec={zoomPxPerSec}
                        selectedCommentId={selectedCommentId}
                        visible={isPlaying}
                        onSelect={selectCommentOnTimeline}
                      />
                      <SplitGuide
                        tracks={project.tracks}
                        cutTrackIds={cutTrackIds}
                        zoomPxPerSec={zoomPxPerSec}
                      />
                      {project.tracks.map((track, idx) => {
                        const laneClips =
                          project.clips.tracks[track.id] ?? EMPTY_CLIPS;
                        const lanePreview =
                          lanePreviewsByTrack[track.id] ?? IDLE_LANE_PREVIEW;
                        const trackSelection = selectionSlices[track.id]!;
                        return (
                          <TrackLane
                            key={track.id}
                            track={track}
                            trackIndex={idx}
                            clips={laneClips}
                            width={width}
                            laneHeight={laneHeight}
                            zoomPxPerSec={zoomPxPerSec}
                            projectPath={projectPath}
                            selection={trackSelection.selection}
                            showLevels={showLevels}
                            envelopes={envelopeSlices[track.id] ?? EMPTY_ARR}
                            appliedRecords={
                              appliedRecordSlices[track.id] ?? EMPTY_ARR
                            }
                            pendingEdits={
                              pendingEditSlices[track.id] ?? EMPTY_ARR
                            }
                            onRangeGesture={rangeGesture.gesture}
                            onSeek={handlers.onSeek}
                            canMoveClips={canMoveClips}
                            tabStop={track.id === activeLaneId}
                            onLaneFocus={onLaneFocus}
                            selectedClipIds={trackSelection.selectedClipIds}
                            previewStartById={lanePreview.previewStartById}
                            hideClipIds={lanePreview.hideIds}
                            moveGhosts={lanePreview.ghosts}
                            onClipMovePreview={handlers.onClipMovePreview}
                            onClipMoveCommit={handlers.onClipMoveCommit}
                            onClipMoveCancel={handlers.onClipMoveCancel}
                            onClipBodyStart={handlers.onClipBodyStart}
                            onClipBodyEnd={handlers.onClipBodyEnd}
                            bleedInspection={
                              bleedInspection?.occurrence.trackId === track.id
                                ? bleedInspection
                                : null
                            }
                            onSelectBleed={handlers.onSelectBleed}
                            onSelectClip={handlers.onSelectClip}
                            onSelectPending={handlers.onSelectPending}
                            onSelectSeam={handlers.onSelectSeam}
                            onSelectAppliedMute={handlers.onSelectAppliedMute}
                            prosody={prosodyByTrack.get(track.id) ?? null}
                          />
                        );
                      })}
                    </div>
                  </div>
                  <TimelinePresence
                    canvasWidthPx={width}
                    viewportPx={timeViewportPx}
                    zoomPxPerSec={zoomPxPerSec}
                    laneHeight={laneHeight}
                    markerLaneHeightPx={markerLaneHeightPx}
                    followingClientId={followingClientId}
                  />
                </div>
                <RecordingScrollExtent
                  zoomPxPerSec={zoomPxPerSec}
                  timelineWidthPx={width}
                />
              </div>
            </div>
            <TimelineScrollLeaves
              scrollBinding={scroll.binding}
              sessionSec={sessionSec}
            />
            {/* After the scroller on purpose: at the lane floor's z, tree order
              paints the edges over it, and clips and markers stay above. */}
            <TimelinePhysicalOverlays
              scrollerRef={scrollRef}
              lanesRef={lanesRef}
              chooser={chooser}
              create={create}
              detent={detent}
              router={hitRouter}
              phone={fixedPlayhead}
            />
            {preHoldRing}
            {choiceHint}
            <PrecisionLayer />
            {fixedPlayhead ? null : (
              <TimelineFollowPill
                timeViewportPx={timeViewportPx}
                scrollRef={scrollRef}
              />
            )}
            <div className="timeline-edge timeline-edge--start" aria-hidden />
            <div className="timeline-edge timeline-edge--end" aria-hidden />
          </div>
        </HitRouterProvider>
      </TimelineGestureProvider>
    </TimelineMetricsProvider>
  );
}
