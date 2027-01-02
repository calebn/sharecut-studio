import { memo, useCallback, useEffect, useMemo, useState } from "react";
import type { ClipBleedSnapshot } from "../edit/clipBleedSession";
import { TRIM_MODE } from "../edit/clipEdgeSave";
import type {
  ClipMovePointerInfo,
  ClipSelectMods,
  MoveGhost,
} from "../edit/clipMove";
import {
  fileCountFromDataTransfer,
  laneDropLabel,
  mediaFilesFromDrop,
  trackHasMedia,
} from "../ingest/dropLabels";
import { ingestFiles } from "../ingest/ingestFiles";
import { canIngestMedia } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { Lane } from "../system/Lane";
import { useTrackMuteState } from "../tracks/useTrackMuteState";
import type {
  AppliedEditRecord,
  AutomationEnvelope,
  ClipRow,
  PendingEditView,
  Selection,
  TrackView,
} from "../types/project";
import type { ProsodyOverlayTrack } from "../types/prosody";
import { trackOutputGainDb } from "../utils/audio";
import type { RollPreview } from "../utils/clipEdgePreview";
import { clipSpeakerLabel } from "../utils/clipLabels";
import { EMPTY_ARR, EMPTY_OBJ, EMPTY_SET } from "../utils/empty";
import { originTrackId } from "../utils/timebase";
import { trimNeighborBounds } from "../utils/trimLimits";
import { clipMediaRef } from "../waveform/mediaRef";
import { useLaneWaveformStatus } from "../waveform/statusStore";
import { AppliedEditOverlay } from "./AppliedEditOverlay";
import { AppliedMuteLayer } from "./AppliedMuteLayer";
import { BleedAttenuationOverlay } from "./BleedAttenuationOverlay";
import { ClipBlock } from "./ClipBlock";
import { ClipLaneEnvProvider, useClipLaneEnvBuilder } from "./clipLaneEnv";
import { useHitRouter } from "./hitRouterContext";
import { HIT_SURFACE_PROPS } from "./hitTargets";
import { JoinEditor } from "./JoinEditor";
import { joinPairs, movingClipIdsKey, patchJoinsWithRoll } from "./joinPairs";
import { LaneEnvelope } from "./LaneEnvelope";
import { LaneRippleLayer } from "./LaneRippleLayer";
import { laneColor, laneColorIndex } from "./laneColors";
import { buildTrackMetaMap, laneProps } from "./laneProps";
import { lodClipPlan, visibleJoinPairs } from "./lodLaneItems";
import { PendingEditOverlay } from "./PendingEditOverlay";
import { ProsodyOverlay } from "./ProsodyOverlay";
import {
  PendingLaneEnvProvider,
  useTrackPendingLayout,
} from "./pendingLaneEnv";
import { PENDING_EDGE_HINT } from "./pendingOverlayLabel";
import { RangeEdgeTabs } from "./RangeEdgeTabs";
import { SeamLayer } from "./SeamLayer";
import { timelineTestIds } from "./selectors";
import {
  useLaneViewportWindow,
  VIRTUALIZE_MIN_CLIPS,
} from "./useLaneViewportWindow";
import type { RangeGesture } from "./useRangeGesture";
import {
  LaneWaveformEnvProvider,
  useLaneWaveformEnvBuilder,
} from "./waveformLaneEnv";
import { LaneWaveformStatusBridges } from "./waveformLaneStatus";
import "./ItemFocus.css";

const NOOP = () => undefined;
const WAVEFORM_ENV_OPTIONS = { bridgedStatus: true } as const;

/**
 * How long, after a ripple trim's preview ends, its lane's clips glide to
 * where the saved trim puts them: the commit's round trip plus the slide.
 */
const RIPPLE_SETTLE_MS = 1000;

interface TrackLaneProps {
  onRangeGesture?: RangeGesture;
  track: TrackView;
  trackIndex: number;
  /**
   * Sorted by `timeline_start`, as every backend clip list returns them:
   * ClipBlock's `nextClip` and the seam marks take `clips[i ± 1]`
   * as a clip's neighbours.
   */
  clips: readonly ClipRow[];
  width: number;
  laneHeight: number;
  zoomPxPerSec: number;
  projectPath: string;
  selection: Selection;
  showLevels: boolean;
  envelopes: readonly AutomationEnvelope[];
  appliedRecords: readonly AppliedEditRecord[];
  pendingEdits: readonly PendingEditView[];
  onSeek: (clientX: number, target: HTMLElement) => void;
  /** Lane callbacks take the track id first, so the timeline passes one
   *  stable function to every lane. */
  onSelectClip: (
    trackId: string,
    clipId: string,
    mods?: ClipSelectMods,
  ) => void;
  bleedInspection?: ClipBleedSnapshot;
  onSelectBleed?: (trackId: string, clipId: string, key: string) => void;
  onSelectPending: (trackId: string, id: string) => void;
  onSelectSeam: (trackId: string, id: string) => void;
  onSelectAppliedMute?: (trackId: string, id: string) => void;
  canMoveClips?: boolean;
  tabStop?: boolean;
  onLaneFocus?: (trackId: string) => void;
  selectedClipIds?: readonly string[];
  previewStartById?: Readonly<Record<string, number>>;
  hideClipIds?: ReadonlySet<string>;
  moveGhosts?: readonly MoveGhost[];
  onClipMovePreview?: (clipId: string, info: ClipMovePointerInfo) => boolean;
  onClipMoveCommit?: (clipId: string, info: ClipMovePointerInfo) => void;
  onClipMoveCancel?: (clipId: string) => void;
  onClipBodyStart?: (clipId: string) => boolean;
  onClipBodyEnd?: (clipId: string) => void;
  /** Prosody overlay row for this lane when the layer is on (#719). */
  prosody?: ProsodyOverlayTrack | null;
}

export function TrackLaneView({
  track,
  trackIndex,
  clips,
  width,
  laneHeight,
  zoomPxPerSec,
  projectPath,
  selection,
  showLevels,
  envelopes,
  appliedRecords,
  pendingEdits,
  onSeek,
  onSelectClip,
  bleedInspection = null,
  onSelectBleed,
  onSelectPending,
  onSelectSeam,
  onSelectAppliedMute = NOOP,
  canMoveClips = false,
  tabStop = true,
  onLaneFocus,
  selectedClipIds = EMPTY_ARR,
  previewStartById = EMPTY_OBJ,
  hideClipIds,
  moveGhosts = EMPTY_ARR,
  onClipMovePreview,
  onClipMoveCommit,
  onClipMoveCancel,
  onClipBodyStart,
  onClipBodyEnd,
  onRangeGesture,
  prosody = null,
}: TrackLaneProps) {
  const router = useHitRouter();
  const {
    tracks,
    auditionMode,
    guestMode,
    shareCapabilities,
    setIngestDropTrackId,
    setPointerTrackId,
  } = useDaw((s) => ({
    tracks: s.project?.tracks ?? EMPTY_ARR,
    auditionMode: s.auditionMode,
    guestMode: s.guestMode,
    shareCapabilities: s.shareCapabilities,
    setIngestDropTrackId: s.setIngestDropTrackId,
    setPointerTrackId: s.setPointerTrackId,
  }));
  const hasLaneRipple = useDawStore((s) =>
    s.rippleTrim
      ? (s.project?.tracks ?? EMPTY_ARR).some(
          (t) =>
            t.id === track.id &&
            (t.role === "dialogue" || t.id === s.rippleTrim?.trackId),
        )
      : false,
  );
  const activeRippleClipId = useDawStore((s) =>
    s.rippleTrim?.trackId === track.id ? s.rippleTrim.clipId : null,
  );
  const joinDraftClipId = useDawStore((s) => s.joinDraft?.id ?? null);
  const viewWindow = useLaneViewportWindow(
    clips.length > VIRTUALIZE_MIN_CLIPS,
    width,
  );
  const denseAppliedWindow = useLaneViewportWindow(
    clips.length <= VIRTUALIZE_MIN_CLIPS &&
      appliedRecords.length > VIRTUALIZE_MIN_CLIPS,
    width,
  );
  const appliedWindow = viewWindow ?? denseAppliedWindow;
  const muteState = useTrackMuteState(track.id, track.muted);
  const [dropOver, setDropOver] = useState(false);
  const [dragFileCount, setDragFileCount] = useState(1);
  const [localRollPreview, setLocalRollPreview] = useState<RollPreview | null>(
    null,
  );
  const storeRollPreview = useDawStore((s) =>
    s.rollPreview?.trackId === track.id ? s.rollPreview : null,
  );
  const activeStoreRoll = useMemo(() => {
    if (!storeRollPreview) return null;
    const leftClip = clips.find((c) => c.id === storeRollPreview.leftClipId);
    if (
      !leftClip ||
      Math.abs(leftClip.source_end - storeRollPreview.fromLeftEndSec) > 1e-9
    ) {
      return null;
    }
    return storeRollPreview;
  }, [storeRollPreview, clips]);
  const rollPreview = localRollPreview ?? activeStoreRoll;
  const [focusedClipId, setFocusedClipId] = useState<string | null>(null);
  const [focusedEditId, setFocusedEditId] = useState<string | null>(null);
  // A trim that ends lets the later clips slide to where it put them.
  const [settling, setSettling] = useState(false);
  const [wasRippling, setWasRippling] = useState(false);
  if (wasRippling !== hasLaneRipple) {
    setWasRippling(hasLaneRipple);
    if (!hasLaneRipple && useDawStore.getState().rippleSettle) {
      setSettling(true);
    }
  }
  useEffect(() => {
    if (!settling) return;
    const done = setTimeout(() => setSettling(false), RIPPLE_SETTLE_MS);
    return () => clearTimeout(done);
  }, [settling]);
  const canDrop = canIngestMedia(projectPath, guestMode, shareCapabilities);
  const replacing = trackHasMedia({
    mediaPath: track.media_path,
    clipCount: clips.length,
  });

  // FX mode draws the lane's fresh stem; otherwise each clip's own media.
  const waveKind = auditionMode === "fx" ? "stem" : "raw";
  const mediaRefs = useMemo(
    () => clips.map((clip) => clipMediaRef(clip, track, waveKind)),
    [clips, track, waveKind],
  );
  const uniqueMediaRefs = useMemo(() => {
    if (moveGhosts.length === 0) return [...new Set(mediaRefs)].sort();
    const refs = new Set(mediaRefs);
    for (const g of moveGhosts) refs.add(clipMediaRef(g.clip, track, "raw"));
    return [...refs].sort();
  }, [mediaRefs, moveGhosts, track]);
  const refsKey = useMemo(() => uniqueMediaRefs.join("\n"), [uniqueMediaRefs]);
  const waveformStatus = useLaneWaveformStatus(projectPath, refsKey);

  const trackId = track.id;
  const selectClip = useCallback(
    (clipId: string, mods?: ClipSelectMods) =>
      onSelectClip(trackId, clipId, mods),
    [onSelectClip, trackId],
  );
  const selectSeam = useCallback(
    (seamId: string) => onSelectSeam(trackId, seamId),
    [onSelectSeam, trackId],
  );
  const selectPending = useCallback(
    (id: string) => onSelectPending(trackId, id),
    [onSelectPending, trackId],
  );
  const selectAppliedMute = useCallback(
    (id: string) => onSelectAppliedMute(trackId, id),
    [onSelectAppliedMute, trackId],
  );
  const movingIdsKey = movingClipIdsKey(hideClipIds, previewStartById);
  const movingClipIds = useMemo<ReadonlySet<string>>(
    () =>
      movingIdsKey === ""
        ? EMPTY_SET
        : new Set<string>(JSON.parse(movingIdsKey) as string[]),
    [movingIdsKey],
  );
  const isMoving = useCallback(
    (id: string) => movingClipIds.has(id),
    [movingClipIds],
  );
  const joins = useMemo(
    () => joinPairs(clips, null, isMoving),
    [clips, isMoving],
  );
  const rollLeftId = rollPreview?.leftClipId ?? null;
  const rollRightId = rollPreview?.rightClipId ?? null;
  const selectedClipId = selection?.kind === "clip" ? selection.id : null;
  const selectedClipIdSet = useMemo<ReadonlySet<string>>(
    () => (selectedClipIds.length === 0 ? EMPTY_SET : new Set(selectedClipIds)),
    [selectedClipIds],
  );
  const tracksById = useMemo(
    () => new Map(tracks.map((t) => [t.id, t])),
    [tracks],
  );
  const trackMetaById = useMemo(() => buildTrackMetaMap(tracks), [tracks]);
  const trackClipColor = laneColor(track.role, trackIndex);
  const trackGainDb = trackOutputGainDb(track);
  const trimBoundsByClip = useMemo(
    () => clips.map((_, idx) => trimNeighborBounds(clips, idx, TRIM_MODE)),
    [clips],
  );
  const waveformEnv = useLaneWaveformEnvBuilder(
    laneHeight,
    WAVEFORM_ENV_OPTIONS,
  );
  const clipEnv = useClipLaneEnvBuilder(clips, zoomPxPerSec);
  const retainClipIds = useMemo(() => {
    const ids = new Set<string>(selectedClipIds);
    if (selectedClipId !== null) ids.add(selectedClipId);
    for (const id of movingClipIds) ids.add(id);
    if (rollLeftId !== null) ids.add(rollLeftId);
    if (rollRightId !== null) ids.add(rollRightId);
    if (bleedInspection?.occurrence.trackId === track.id) {
      ids.add(bleedInspection.occurrence.clipId);
    }
    if (focusedClipId) ids.add(focusedClipId);
    if (activeRippleClipId) ids.add(activeRippleClipId);
    return ids;
  }, [
    selectedClipIds,
    selectedClipId,
    movingClipIds,
    rollLeftId,
    rollRightId,
    bleedInspection,
    track.id,
    focusedClipId,
    activeRippleClipId,
  ]);
  const lodPlan = useMemo(
    () =>
      lodClipPlan({
        clips,
        zoomPxPerSec,
        window: viewWindow,
        retainIds: retainClipIds,
      }),
    [clips, zoomPxPerSec, viewWindow, retainClipIds],
  );
  const rollWindowRef = useMemo(
    () =>
      rollLeftId !== null && rollRightId !== null
        ? { leftClipId: rollLeftId, rightClipId: rollRightId }
        : null,
    [rollLeftId, rollRightId],
  );
  const visibleBaseJoins = useMemo(
    () =>
      visibleJoinPairs({
        joins,
        zoomPxPerSec,
        window: viewWindow,
        retainClipIds,
        activeJoinRightClipId: joinDraftClipId,
        rollPreview: rollWindowRef,
      }),
    [
      joins,
      zoomPxPerSec,
      viewWindow,
      retainClipIds,
      joinDraftClipId,
      rollWindowRef,
    ],
  );
  const visibleJoins = useMemo(
    () => patchJoinsWithRoll(visibleBaseJoins, rollPreview),
    [visibleBaseJoins, rollPreview],
  );

  const {
    pendingEnv,
    entries,
    coalescedPendingRuns,
    pendingHitAreas,
    selectedEditId,
  } = useTrackPendingLayout({
    projectPath,
    trackId: track.id,
    clips,
    clipIndices: lodPlan.clipIndices,
    pendingEdits,
    selection,
    zoomPxPerSec,
    width,
    focusedId: focusedClipId ?? focusedEditId,
  });

  const clearDrop = () => {
    setDropOver(false);
    setIngestDropTrackId(null);
  };

  return (
    <div
      className={`lane-row${dropOver ? " lane-drop-target" : ""}`}
      style={{ width }}
      data-testid={timelineTestIds.lane}
      data-track-id={track.id}
      data-waveform-status={waveformStatus}
      onFocusCapture={() => onLaneFocus?.(track.id)}
      onPointerEnter={(e) => {
        if (e.pointerType === "touch") {
          return;
        }
        setPointerTrackId(track.id);
      }}
      onPointerLeave={() => setPointerTrackId(null)}
      onDragOver={
        canDrop
          ? (e) => {
              e.preventDefault();
              e.dataTransfer.dropEffect = "copy";
              const n = e.dataTransfer.files?.length || dragFileCount;
              const fromItems = fileCountFromDataTransfer(e.dataTransfer);
              setDragFileCount(Math.max(1, fromItems || n));
              setDropOver(true);
              setIngestDropTrackId(track.id);
            }
          : undefined
      }
      onDragLeave={canDrop ? () => clearDrop() : undefined}
      onDrop={
        canDrop
          ? (e) => {
              e.preventDefault();
              clearDrop();
              const files = mediaFilesFromDrop(e.dataTransfer.files);
              if (files.length) {
                void ingestFiles(files, { kind: "track", id: track.id });
              }
            }
          : undefined
      }
    >
      {dropOver ? (
        <div className="lane-drop-label" aria-hidden>
          {laneDropLabel({
            trackLabel: track.label || track.id,
            replacing,
            fileCount: dragFileCount,
          })}
        </div>
      ) : null}
      <Lane
        {...laneProps({
          track,
          trackIndex,
          muteState,
          height: laneHeight,
          width,
          zoomPxPerSec,
          loading: waveformStatus === "generating",
        })}
      >
        {waveformStatus === "generating" || waveformStatus === "unavailable" ? (
          <div className="lane-waveform-status" role="status">
            {waveformStatus === "generating"
              ? "Generating waveform…"
              : "Waveform unavailable"}
          </div>
        ) : null}
        {/*
          Position-based seek underlay; keyboard scrub uses TimelineRuler (role=slider).
          A div (not button) so Lighthouse target-size ignores this full-lane hit area.
        */}
        <div
          className="lane-seek"
          role="presentation"
          {...HIT_SURFACE_PROPS}
          onClick={(e) => {
            if (router?.claimsClick(e.nativeEvent)) return;
            onSeek(e.clientX, e.currentTarget);
          }}
        />
        <div
          className={`lane-inner${settling ? " is-settling" : ""}`}
          style={{ width }}
          onFocusCapture={(e) => {
            const idFrom = (name: string) =>
              (e.target as Element | null)
                ?.closest(`[${name}]`)
                ?.getAttribute(name) ?? null;
            setFocusedClipId(idFrom("data-clip-id"));
            setFocusedEditId(idFrom("data-pending-id"));
          }}
          onBlurCapture={(e) => {
            // Leaving the browser window blurs the item but keeps it active.
            if (document.activeElement === e.target) return;
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
              setFocusedClipId(null);
              setFocusedEditId(null);
            }
          }}
        >
          {selection?.kind === "range" &&
          selection.target.track_ids.includes(track.id)
            ? selection.target.intervals.map((r, index, intervals) => (
                <div
                  // By place, not by start: a tab drag moves the start, and a
                  // new key would remount the tab and drop its pointer capture.
                  // biome-ignore lint/suspicious/noArrayIndexKey: see above
                  key={index}
                  className="audition-overlay range-overlay"
                  data-range-start={r.start}
                  data-range-end={r.end}
                  style={{
                    left: r.start * zoomPxPerSec,
                    width: (r.end - r.start) * zoomPxPerSec,
                  }}
                  aria-hidden
                >
                  {intervals.length === 1 ? (
                    <RangeEdgeTabs
                      start={r.start}
                      end={r.end}
                      zoomPxPerSec={zoomPxPerSec}
                    />
                  ) : null}
                </div>
              ))
            : null}
          <LaneWaveformStatusBridges
            env={waveformEnv}
            projectPath={projectPath}
            refs={uniqueMediaRefs}
          />
          <LaneWaveformEnvProvider value={waveformEnv}>
            <ClipLaneEnvProvider value={clipEnv}>
              <PendingLaneEnvProvider value={pendingEnv}>
                {entries.some((entry) => entry.kind === "pending") ? (
                  <span id={pendingEnv.edgeHintId} className="sr-only">
                    {PENDING_EDGE_HINT}
                  </span>
                ) : null}
                {entries.map((entry) => {
                  if (entry.kind === "pending") {
                    const edit = entry.edits[0]!;
                    return (
                      <PendingEditOverlay
                        key={`pending-${entry.id}`}
                        edits={entry.edits}
                        hitArea={pendingHitAreas.get(
                          `${edit.id}-${entry.span}`,
                        )}
                        onlySpan={entry.span}
                        trackId={track.id}
                        zoomPxPerSec={zoomPxPerSec}
                        selected={selectedEditId === edit.id}
                        timelineWidthPx={width}
                        tabStop={tabStop}
                        onSelect={selectPending}
                      />
                    );
                  }
                  const i = entry.index;
                  const clip = clips[i]!;
                  const next = clips[i + 1];
                  const trimBounds = trimBoundsByClip[i]!;
                  const originId = originTrackId(clip);
                  const identityTrack =
                    (clip.origin_track_id != null
                      ? tracksById.get(clip.origin_track_id)
                      : undefined) ??
                    tracksById.get(clip.track_id) ??
                    track;
                  const identityMeta = trackMetaById.get(identityTrack.id) ?? {
                    label: identityTrack.label,
                    speaker: clipSpeakerLabel({
                      trackSpeaker: identityTrack.speaker,
                      trackLabel: identityTrack.label,
                      role: identityTrack.role,
                    }),
                  };
                  return (
                    <ClipBlock
                      key={clip.id}
                      clip={clip}
                      trackId={originId}
                      role={track.role}
                      trackLabel={identityMeta.label}
                      trackSpeaker={identityMeta.speaker}
                      zoomPxPerSec={zoomPxPerSec}
                      color={trackClipColor}
                      selected={
                        selectedClipIdSet.has(clip.id) ||
                        selectedClipId === clip.id
                      }
                      mediaRef={mediaRefs[i]!}
                      nextClip={next ?? null}
                      neighborSourceLo={trimBounds.neighborLo}
                      neighborSourceHi={trimBounds.neighborHi}
                      rollPreview={
                        rollPreview &&
                        (rollPreview.leftClipId === clip.id ||
                          rollPreview.rightClipId === clip.id)
                          ? rollPreview
                          : null
                      }
                      onSelect={selectClip}
                      onSelectClip={selectClip}
                      canMove={canMoveClips}
                      tabStop={tabStop}
                      gainDb={trackGainDb}
                      previewTimelineStart={previewStartById[clip.id] ?? null}
                      previewHidden={hideClipIds?.has(clip.id) ?? false}
                      moving={isMoving(clip.id)}
                      onRangeGesture={onRangeGesture}
                      onMovePreview={onClipMovePreview}
                      onMoveCommit={onClipMoveCommit}
                      onMoveCancel={onClipMoveCancel}
                      onBodyStart={onClipBodyStart}
                      onBodyEnd={onClipBodyEnd}
                    />
                  );
                })}
              </PendingLaneEnvProvider>
            </ClipLaneEnvProvider>
          </LaneWaveformEnvProvider>
          {coalescedPendingRuns.map((run) => (
            <div
              key={run.key}
              className={`pending-overlay pending-lod-run ${run.variant}`}
              aria-hidden="true"
              style={{
                left: run.startSec * zoomPxPerSec,
                width: Math.max(1, (run.endSec - run.startSec) * zoomPxPerSec),
              }}
            />
          ))}
          {lodPlan.coalescedRuns.map((run) => (
            <div
              key={run.key}
              className="clip-block clip-lod-run"
              aria-hidden="true"
              style={{
                left: run.startSec * zoomPxPerSec,
                width: Math.max(1, (run.endSec - run.startSec) * zoomPxPerSec),
                backgroundColor: laneColor(track.role, trackIndex),
              }}
            />
          ))}
          {bleedInspection?.read.state === "ready" &&
          bleedInspection.occurrence.trackId === track.id &&
          !rollPreview &&
          !hasLaneRipple &&
          onSelectBleed &&
          clips.some(
            (clip) =>
              clip.id === bleedInspection.occurrence.clipId &&
              !isMoving(clip.id),
          ) ? (
            <BleedAttenuationOverlay
              regions={bleedInspection.read.inspection.regions
                .filter(
                  (region) =>
                    region.trackId === track.id &&
                    region.occurrenceId === bleedInspection.occurrence.clipId,
                )
                .map((region) => ({
                  region,
                  leftPx: region.timelineSpan.start * zoomPxPerSec,
                  widthPx:
                    (region.timelineSpan.end - region.timelineSpan.start) *
                    zoomPxPerSec,
                }))}
              selectedKey={bleedInspection.selectedKey}
              onSelect={(key) =>
                onSelectBleed(track.id, bleedInspection.occurrence.clipId, key)
              }
            />
          ) : null}
          {/* Over the clips, the dragged one included: the span this lane
              loses and where its later clips go (#1135). */}
          <LaneRippleLayer
            track={track}
            clips={clips}
            zoomPxPerSec={zoomPxPerSec}
          />
          {/* A live roll reshapes both sides, so the seam reads the rolled rows
              ClipBlock draws. */}
          {visibleJoins.map(({ id, left, right }) => (
            <JoinEditor
              key={id}
              left={left}
              right={right}
              zoomPxPerSec={zoomPxPerSec}
              leftRef={clipMediaRef(left, track, "raw")}
              rightRef={clipMediaRef(right, track, "raw")}
              role={track.role}
              gainDb={trackOutputGainDb(track)}
            />
          ))}
          <SeamLayer
            trackId={track.id}
            zoomPxPerSec={zoomPxPerSec}
            rollPreview={rollPreview}
            onRollPreview={setLocalRollPreview}
            isMoving={isMoving}
            onSelectSeam={selectSeam}
            viewWindow={viewWindow}
            retainClipIds={retainClipIds}
          />
          {/* Move ghosts draw raw media on purpose. A stem is per lane and on
              the timeline clock, so the destination lane's stem read at the
              ghost's new timeline_start would show unrelated audio. After the
              drop both lanes' stems are stale and clipMediaRef falls back to
              raw, so raw previews the post-drop waveform (docs/waveform.md). */}
          <LaneWaveformEnvProvider value={waveformEnv}>
            <ClipLaneEnvProvider value={clipEnv}>
              {moveGhosts.map((ghost) => (
                <ClipBlock
                  key={`ghost-${ghost.clip.id}`}
                  clip={ghost.clip}
                  trackId={ghost.originTrackId}
                  role={track.role}
                  zoomPxPerSec={zoomPxPerSec}
                  color={laneColor(track.role, ghost.trackIndex)}
                  gainDb={trackGainDb}
                  selected={selectedClipIdSet.has(ghost.clip.id)}
                  mediaRef={clipMediaRef(ghost.clip, track, "raw")}
                  nextClip={null}
                  neighborSourceLo={0}
                  neighborSourceHi={Number.POSITIVE_INFINITY}
                  rollPreview={null}
                  onSelect={NOOP}
                  interactive={false}
                  moving
                />
              ))}
            </ClipLaneEnvProvider>
          </LaneWaveformEnvProvider>
          {showLevels && (
            <LaneEnvelope
              trackId={track.id}
              trackName={track.label || track.id}
              colorIndex={laneColorIndex(track.role, trackIndex)}
              envelopes={envelopes}
              clips={clips}
              zoomPxPerSec={zoomPxPerSec}
              width={width}
            />
          )}
          <AppliedEditOverlay
            records={appliedRecords}
            clips={clips}
            trackId={track.id}
            zoomPxPerSec={zoomPxPerSec}
            viewWindow={appliedWindow}
          />
          <AppliedMuteLayer
            records={appliedRecords}
            clips={clips}
            trackId={track.id}
            zoomPxPerSec={zoomPxPerSec}
            selectedId={
              selection?.kind === "appliedMute" &&
              selection.trackId === track.id
                ? selection.id
                : null
            }
            onSelect={selectAppliedMute}
            viewWindow={viewWindow}
          />
          {prosody ? (
            <ProsodyOverlay
              track={prosody}
              zoomPxPerSec={zoomPxPerSec}
              width={width}
            />
          ) : null}
        </div>
      </Lane>
    </div>
  );
}

/** Re-renders only when its own props change: a playhead or scroll tick
 *  never reaches the lanes. */
export const TrackLane = memo(TrackLaneView);
