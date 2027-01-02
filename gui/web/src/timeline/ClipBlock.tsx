import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ClipMovePointerInfo, ClipSelectMods } from "../edit/clipMove";
import { useSnapTicks, useSplitGuideOnClip } from "../hooks/useSnapTicks";
import { hasShareCapability, isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useCoachTip } from "../system/useCoachTip";
import type { ClipRow } from "../types/project";
import { type RollPreview } from "../utils/clipEdgePreview";
import { clipTimeScale } from "../utils/clipTiming";
import { EMPTY_ARR } from "../utils/empty";
import { rippleTrimOf } from "../utils/ripplePreview";
import { toastCopy } from "../utils/toastCatalog";
import { useStableCallback } from "../utils/useStableCallback";
import {
  clipDrawsPieces,
  clipMediaStartSec,
  clipWaveformGainDb,
} from "../waveform/mediaRef";
import { type MediaRef, refKind } from "../waveform/types";
import { ClipBlockView, MIN_UNSELECTED_HANDLE_WIDTH_PX } from "./ClipBlockView";
import {
  type ActiveEdgeDraftState,
  type ClipEdgeControllerProps,
} from "./ClipEdgeHandles";
import { type ClipBlockGeometry, clipBlockGeometry } from "./clipBlockGeometry";
import {
  type BodyDrag,
  buildClipHitHandlers,
  type LatestBodyProps,
} from "./clipBodyHandlers";
import {
  ClipActiveEdgeEffects,
  ClipSnapTickBridge,
  ClipTrimCoachBridge,
} from "./clipLaneBridges";
import {
  type ClipLaneEnv,
  EMPTY_TICKS,
  HIDDEN_TRIM_HINT,
  useClipFocusMask,
  useClipLaneEnv,
  useSelectedClipTrimCoach,
} from "./clipLaneEnv";
import { useHitRouter } from "./hitRouterContext";
import { HIT_KINDS } from "./inputContract";
import { PieceWaveforms } from "./PieceWaveforms";
import { snapActive } from "./snapOverlay";
import { useClipEdgeHandles } from "./useClipEdgeHandles";
import type { RangeGesture } from "./useRangeGesture";
import { WaveformLayer } from "./WaveformLayer";

export interface ClipBlockProps {
  onRangeGesture?: RangeGesture;
  clip: ClipRow;
  trackId: string;
  role: string;
  /** Track name; shown on the clip label only where the header rail is too
   *  narrow to name the lane (phone). */
  trackLabel?: string;
  /** Speaker identity from the clip's origin track, for labels and names. */
  trackSpeaker?: string;
  zoomPxPerSec: number;
  color: string;
  selected: boolean;
  /** Media the clip draws (`waveform/mediaRef.clipMediaRef`). */
  mediaRef: MediaRef;
  /** Next clip on this track (roll clamp); null if last. */
  nextClip: ClipRow | null;
  /** Source clamp: previous clip source_end (or 0). */
  neighborSourceLo: number;
  /** Source clamp: next clip source_start (or media end / Infinity). */
  neighborSourceHi: number;
  /**
   * Lane-owned roll preview so both abutting clips stay flush while dragging.
   * Only the two clips of the join get it; the rest get null.
   */
  rollPreview: RollPreview | null;
  /** Select-only (e.g. fade drag start). Callbacks take the clip id first,
   *  so a lane passes one stable function to every clip. */
  onSelect: (clipId: string) => void;
  /** Body click with Shift/Mod modifiers. */
  onSelectClip?: (clipId: string, mods: ClipSelectMods) => void;
  /** Host or share `edit` — not the host-only handle check. */
  canMove?: boolean;
  /** Track output gain (dB), for post-fader waveforms. */
  gainDb?: number;
  /** Live body-drag timeline_start; null uses the committed clip. */
  previewTimelineStart?: number | null;
  previewHidden?: boolean;
  moving?: boolean;
  /** Ghost on a dest lane — paint only, no hit/handles. */
  interactive?: boolean;
  tabStop?: boolean;
  /** True when the show's start holds the clips back. */
  onMovePreview?: (clipId: string, info: ClipMovePointerInfo) => boolean;
  onMoveCommit?: (clipId: string, info: ClipMovePointerInfo) => void;
  onMoveCancel?: (clipId: string) => void;
  onBodyStart?: (clipId: string) => boolean;
  onBodyEnd?: (clipId: string) => void;
}

type ClipEdgeHandlesResult = Pick<
  ReturnType<typeof useClipEdgeHandles>,
  | "bumped"
  | "altHeld"
  | "fadePreview"
  | "trimPreview"
  | "trimCommitting"
  | "active"
> &
  Partial<
    Pick<
      ReturnType<typeof useClipEdgeHandles>,
      | "onPointerDown"
      | "onPointerMove"
      | "onPointerUp"
      | "onPointerCancel"
      | "onFocus"
      | "onBlur"
      | "onKeyDown"
      | "onKeyUp"
    >
  >;

const IDLE_EDGE_HANDLES: ActiveEdgeDraftState = {
  bumped: null,
  altHeld: false,
  fadePreview: null,
  trimPreview: null,
  trimCommitting: false,
  active: false,
};

function ClipBodyDragGuard({
  bodyRef,
  zoomNow,
  zoomPxPerSec,
  useSharedZoom,
  ticks,
  ticksRef,
  bodyProps,
  latestBodyProps,
  canMove,
  cancelBodyDrag,
}: {
  bodyRef: React.MutableRefObject<BodyDrag | null>;
  zoomNow: React.MutableRefObject<{ zoomPxPerSec: number }>;
  zoomPxPerSec: number;
  useSharedZoom: boolean;
  ticks: number[];
  ticksRef: React.MutableRefObject<number[]>;
  bodyProps: LatestBodyProps;
  latestBodyProps: React.MutableRefObject<LatestBodyProps>;
  canMove: boolean;
  cancelBodyDrag: () => void;
}) {
  useLayoutEffect(() => () => cancelBodyDrag(), [cancelBodyDrag]);
  useLayoutEffect(() => {
    if (!useSharedZoom) zoomNow.current = { zoomPxPerSec };
    ticksRef.current = ticks;
    latestBodyProps.current = bodyProps;
    const drag = bodyRef.current;
    if (!drag) return;
    const state = useDawStore.getState();
    const { clip } = bodyProps;
    if (
      state.projectPath !== drag.projectPath ||
      state.projectEpoch !== drag.projectEpoch ||
      clip.id !== drag.clip.id ||
      clip.track_id !== drag.clip.track_id ||
      clip.source_start !== drag.clip.source_start ||
      clip.source_end !== drag.clip.source_end ||
      clip.timeline_start !== drag.clip.timeline_start ||
      (!canMove && !drag.rangeCandidate)
    )
      cancelBodyDrag();
  });
  return null;
}

function useClipBlockBodyAndView({
  props,
  editable,
  snapEnabled,
  splitting,
  ticks,
  ticksRef,
  sharedZoomNow,
  edgeHandles,
  edgeController,
  geometry,
  onShowTrimCoach,
  trimHint,
  bridges = null,
}: {
  props: ClipBlockProps;
  editable: boolean;
  snapEnabled: boolean;
  splitting: boolean;
  ticks: number[];
  ticksRef: React.MutableRefObject<number[]>;
  sharedZoomNow?: React.MutableRefObject<{ zoomPxPerSec: number }>;
  edgeHandles: ClipEdgeHandlesResult;
  edgeController?: ClipEdgeControllerProps | null;
  geometry: ClipBlockGeometry;
  onShowTrimCoach: () => void;
  trimHint: {
    text: string;
    shown: boolean;
    onDismiss: () => void;
    onRelease?: () => void;
  };
  bridges?: React.ReactNode;
}) {
  const {
    clip,
    role,
    trackLabel,
    trackSpeaker,
    zoomPxPerSec,
    color,
    selected,
    mediaRef,
    nextClip,
    onSelect,
    onSelectClip,
    canMove = false,
    gainDb = 0,
    previewHidden = false,
    moving = false,
    interactive = true,
    tabStop = true,
    onMovePreview,
    onMoveCommit,
    onMoveCancel,
    onBodyStart,
    onBodyEnd,
    onRangeGesture,
  } = props;
  const bodyRef = useRef<BodyDrag | null>(null);
  const localZoomNow = useRef({ zoomPxPerSec });
  const zoomNow = sharedZoomNow ?? localZoomNow;
  const bodyMovedRef = useRef(false);
  const pointerHandledRef = useRef(false);
  const bodyAtLimit = useRef(false);
  const [bodyBumped, setBodyBumped] = useState(false);
  const [bodyActive, setBodyActive] = useState(false);
  const markBodyLimit = useCallback((limited: boolean) => {
    if (limited === bodyAtLimit.current) return;
    bodyAtLimit.current = limited;
    setBodyBumped(limited);
    if (limited)
      useDawStore
        .getState()
        .announceStatus(
          toastCopy("timeline.targetAtLimit", HIT_KINDS.clip.label),
        );
  }, []);
  const wrappedOnBodyStart = useCallback(
    (id: string) => {
      if (onBodyStart?.(id) === false) return false;
      setBodyActive(true);
      return true;
    },
    [onBodyStart],
  );
  const wrappedOnBodyEnd = useCallback(
    (id: string) => {
      setBodyActive(false);
      onBodyEnd?.(id);
    },
    [onBodyEnd],
  );
  const bodyProps = useMemo<LatestBodyProps>(
    () => ({
      clip,
      selected,
      canMove,
      interactive,
      editable,
      onSelect,
      onSelectClip,
      onShowTrimCoach,
      onMovePreview,
      onMoveCommit,
      onMoveCancel,
      onBodyStart: wrappedOnBodyStart,
      onBodyEnd: wrappedOnBodyEnd,
      onRangeGesture,
      edgeActive: edgeHandles.active,
    }),
    [
      clip,
      selected,
      canMove,
      interactive,
      editable,
      onSelect,
      onSelectClip,
      onShowTrimCoach,
      onMovePreview,
      onMoveCommit,
      onMoveCancel,
      wrappedOnBodyStart,
      wrappedOnBodyEnd,
      onRangeGesture,
      edgeHandles.active,
    ],
  );
  const latestBodyProps = useRef<LatestBodyProps>(bodyProps);
  const router = useHitRouter();
  const cancelBodyDrag = useStableCallback(() => {
    const drag = bodyRef.current;
    if (!drag) return;
    bodyRef.current = null;
    setBodyActive(false);
    markBodyLimit(false);
    drag.stopListening();
    if (drag.target.hasPointerCapture?.(drag.pointerId))
      drag.target.releasePointerCapture(drag.pointerId);
    router?.disarm(drag.target);
    const p = latestBodyProps.current;
    if (drag.rangeCandidate) {
      if (drag.started)
        p.onRangeGesture?.(
          "cancel",
          { clientX: drag.originX, clientY: drag.originY },
          drag,
        );
    } else p.onMoveCancel?.(drag.clip.id);
    p.onBodyEnd?.(drag.clip.id);
  });

  const { fadePreview, trimPreview, trimCommitting } = edgeHandles;
  const ripple = useMemo(
    () =>
      trimPreview ? rippleTrimOf(clip, trimPreview, trimPreview.mode) : null,
    [clip, trimPreview],
  );
  const { sourceStart, rollActive } = geometry;
  const needsEdgeEffects =
    fadePreview != null || trimPreview != null || rollActive || ripple != null;

  const waveKind = refKind(mediaRef);
  const waveClipGainDb = clipWaveformGainDb(clip, mediaRef);

  const hitHandlers = useMemo(
    () =>
      buildClipHitHandlers({
        bodyRef,
        zoomNow,
        bodyMovedRef,
        pointerHandledRef,
        ticks,
        ticksRef,
        bodyProps,
        latestBodyProps,
        cancelBodyDrag,
        markBodyLimit,
      }),
    [bodyProps, cancelBodyDrag, markBodyLimit, ticks, ticksRef, zoomNow],
  );

  const trimSnapping =
    trimPreview != null && snapActive(snapEnabled, edgeHandles.altHeld);
  const drawTicks = trimSnapping || splitting;

  return (
    <>
      {bridges}
      {bodyActive || !sharedZoomNow ? (
        <ClipBodyDragGuard
          bodyRef={bodyRef}
          zoomNow={zoomNow}
          zoomPxPerSec={zoomPxPerSec}
          useSharedZoom={sharedZoomNow != null}
          ticks={ticks}
          ticksRef={ticksRef}
          bodyProps={bodyProps}
          latestBodyProps={latestBodyProps}
          canMove={canMove}
          cancelBodyDrag={cancelBodyDrag}
        />
      ) : null}
      {needsEdgeEffects ? (
        <ClipActiveEdgeEffects
          holdingMetrics={
            fadePreview != null || trimPreview != null || rollActive
          }
          ripple={ripple}
          trimCommitting={trimCommitting}
        />
      ) : null}
      <ClipBlockView
        clip={clip}
        role={role}
        trackLabel={trackLabel}
        trackSpeaker={trackSpeaker}
        zoomPxPerSec={zoomPxPerSec}
        color={color}
        selected={selected}
        geometry={geometry}
        nextClip={nextClip}
        showHandles={editable && interactive}
        trimHint={trimHint}
        canMove={canMove}
        moving={moving}
        previewHidden={previewHidden}
        interactive={interactive}
        tabStop={tabStop}
        snapTicks={drawTicks ? ticks : EMPTY_ARR}
        waveform={
          clipDrawsPieces(clip, mediaRef) ? (
            <PieceWaveforms
              pieces={geometry.pieces}
              leftCss={geometry.left}
              zoom={zoomPxPerSec}
              mediaRef={mediaRef}
              kind={waveKind}
              colorVar={color}
              role={role}
              gainDb={gainDb}
              clipGainDb={waveClipGainDb}
            />
          ) : (
            <WaveformLayer
              mediaRef={mediaRef}
              kind={waveKind}
              mediaStartSec={clipMediaStartSec(clip, sourceStart, mediaRef)}
              clipLeftCss={geometry.left}
              clipWidthCss={geometry.width}
              zoom={zoomPxPerSec}
              colorVar={color}
              role={role}
              gainDb={gainDb}
              clipGainDb={waveClipGainDb}
            />
          )
        }
        ghostWaveform={
          geometry.ghostExtraPx > 0 ? (
            <WaveformLayer
              mediaRef={mediaRef}
              kind={waveKind}
              mediaStartSec={clipMediaStartSec(
                clip,
                geometry.ghostSourceStart,
                mediaRef,
              )}
              clipLeftCss={geometry.left + geometry.committedWidth}
              clipWidthCss={geometry.ghostExtraPx}
              zoom={
                mediaRef.startsWith("stem:")
                  ? zoomPxPerSec
                  : zoomPxPerSec * clipTimeScale(clip)
              }
              colorVar={color}
              role={role}
              gainDb={gainDb}
              clipGainDb={waveClipGainDb}
            />
          ) : null
        }
        hitHandlers={interactive ? hitHandlers : undefined}
        edgeController={edgeController}
        onHandlePointerDown={edgeHandles.onPointerDown}
        onHandlePointerMove={edgeHandles.onPointerMove}
        onHandlePointerUp={edgeHandles.onPointerUp}
        onHandlePointerCancel={edgeHandles.onPointerCancel}
        onHandleFocus={edgeHandles.onFocus}
        onHandleBlur={edgeHandles.onBlur}
        onHandleKeyDown={edgeHandles.onKeyDown}
        onHandleKeyUp={edgeHandles.onKeyUp}
        bumpedHandle={bodyBumped ? "clip" : edgeHandles.bumped}
      />
    </>
  );
}

type SelectedTrimHintState = {
  trimHint: {
    text: string;
    shown: boolean;
    onDismiss: () => void;
    onRelease?: () => void;
  };
  activeOwner: symbol | null;
};

function SelectedTrimCoachObserver({
  env,
  clipId,
  moving,
  onChange,
}: {
  env: ClipLaneEnv;
  clipId: string;
  moving: boolean;
  onChange: (next: SelectedTrimHintState | null) => void;
}) {
  const { trimHint, activeOwner } = useSelectedClipTrimCoach(
    env,
    clipId,
    moving,
  );
  useLayoutEffect(() => {
    onChange(trimHint.shown || activeOwner ? { trimHint, activeOwner } : null);
    return () => onChange(null);
  }, [trimHint, activeOwner, onChange]);
  return null;
}

function ClipBlockInLaneCore({
  env,
  ...props
}: ClipBlockProps & {
  env: ClipLaneEnv;
}) {
  const {
    clip,
    trackId,
    neighborSourceLo,
    neighborSourceHi,
    zoomPxPerSec,
    rollPreview,
    onSelect,
    previewTimelineStart = null,
    moving = false,
    interactive = true,
  } = props;
  const onShowTrimCoach = useCallback(
    () => env.showTrimCoachFor(clip.id),
    [env, clip.id],
  );
  const [selectedTrim, setSelectedTrim] =
    useState<SelectedTrimHintState | null>(null);
  const trimHint =
    props.selected && selectedTrim ? selectedTrim.trimHint : HIDDEN_TRIM_HINT;
  const activeOwner = props.selected
    ? (selectedTrim?.activeOwner ?? null)
    : null;
  const ticksRef = useRef<number[]>(EMPTY_TICKS);
  const [activeTicks, setActiveTicks] = useState<number[]>(EMPTY_TICKS);
  const getTicks = useCallback(() => ticksRef.current, []);
  const [activeEdgeState, setActiveEdgeState] =
    useState<ActiveEdgeDraftState | null>(null);
  const edgeHandles = activeEdgeState ?? IDLE_EDGE_HANDLES;
  const handlesNeeded =
    activeEdgeState !== null ||
    (env.editable &&
      interactive &&
      (props.selected ||
        moving ||
        (clip.timeline_end - clip.timeline_start) * zoomPxPerSec >=
          MIN_UNSELECTED_HANDLE_WIDTH_PX ||
        clip.fade_in_ms > 0 ||
        clip.fade_out_ms > 0));
  const edgeController = useMemo<ClipEdgeControllerProps | null>(
    () =>
      handlesNeeded
        ? {
            clip,
            trackId,
            neighborSourceLo,
            neighborSourceHi,
            zoomPxPerSec,
            getTicks,
            onSelect,
            projectPath: env.projectPath,
            projectEpoch: env.projectEpoch,
            registerPrecision: env.registerPrecision,
            onActiveStateChange: setActiveEdgeState,
          }
        : null,
    [
      handlesNeeded,
      clip,
      trackId,
      neighborSourceLo,
      neighborSourceHi,
      zoomPxPerSec,
      getTicks,
      onSelect,
      env.projectPath,
      env.projectEpoch,
      env.registerPrecision,
    ],
  );
  const geometry = clipBlockGeometry({
    clip,
    zoomPxPerSec,
    rollPreview,
    trimPreview: edgeHandles.trimPreview,
    fadePreview: edgeHandles.fadePreview,
    previewTimelineStart,
  });
  const focusMask = useClipFocusMask(env, clip.id);
  const splitting = (focusMask & 1) !== 0;
  const snapFocus = (focusMask & 2) !== 0;
  const needsSnapTicks =
    interactive &&
    env.canSnap &&
    (snapFocus || edgeHandles.trimPreview != null);
  const ticks = needsSnapTicks ? activeTicks : EMPTY_TICKS;

  const bridges =
    props.selected || needsSnapTicks || activeOwner ? (
      <>
        {props.selected ? (
          <SelectedTrimCoachObserver
            env={env}
            clipId={clip.id}
            moving={moving}
            onChange={setSelectedTrim}
          />
        ) : null}
        {needsSnapTicks ? (
          <ClipSnapTickBridge
            clip={clip}
            trackId={trackId}
            sourceStart={geometry.sourceStart}
            sourceEnd={geometry.sourceEnd}
            trimFocusSourceSec={
              edgeHandles.trimPreview == null
                ? null
                : edgeHandles.trimPreview.edge === "in"
                  ? edgeHandles.trimPreview.sourceStart
                  : edgeHandles.trimPreview.sourceEnd
            }
            enabled={interactive}
            onTicks={setActiveTicks}
          />
        ) : null}
        {activeOwner ? <ClipTrimCoachBridge owner={activeOwner} /> : null}
      </>
    ) : null;

  return useClipBlockBodyAndView({
    props,
    editable: env.editable,
    snapEnabled: env.snapEnabled,
    splitting,
    ticks,
    ticksRef,
    sharedZoomNow: env.zoomNow,
    edgeHandles,
    edgeController,
    geometry,
    onShowTrimCoach,
    trimHint,
    bridges,
  });
}

function ClipBlockStandalone(props: ClipBlockProps) {
  const {
    clip,
    trackId,
    neighborSourceLo,
    neighborSourceHi,
    zoomPxPerSec,
    rollPreview,
    onSelect,
    previewTimelineStart = null,
    moving = false,
    interactive = true,
  } = props;
  const editable = useDawStore(
    (s) =>
      !isShareProjectKey(s.projectPath) ||
      hasShareCapability(s.shareCapabilities, "edit"),
  );
  const trimCoach = useCoachTip("trim");
  const { release: releaseTrimCoach } = trimCoach;
  useEffect(() => {
    if (moving) releaseTrimCoach();
  }, [moving, releaseTrimCoach]);

  const ticksRef = useRef<number[]>(EMPTY_TICKS);
  const getTicks = useCallback(() => ticksRef.current, []);
  const edgeHandles = useClipEdgeHandles({
    clip,
    trackId,
    neighborSourceLo,
    neighborSourceHi,
    zoomPxPerSec,
    getTicks,
    onSelect,
  });
  const geometry = clipBlockGeometry({
    clip,
    zoomPxPerSec,
    rollPreview,
    trimPreview: edgeHandles.trimPreview,
    fadePreview: edgeHandles.fadePreview,
    previewTimelineStart,
  });
  const ticks = useSnapTicks({
    clip,
    trackId,
    sourceStart: geometry.sourceStart,
    sourceEnd: geometry.sourceEnd,
    trimFocusSourceSec:
      edgeHandles.trimPreview == null
        ? null
        : edgeHandles.trimPreview.edge === "in"
          ? edgeHandles.trimPreview.sourceStart
          : edgeHandles.trimPreview.sourceEnd,
    enabled: interactive,
  });
  const splitting = useSplitGuideOnClip(clip);
  const snapEnabled = useDawStore((st) => st.snapEnabled);

  return useClipBlockBodyAndView({
    props,
    editable,
    snapEnabled,
    splitting,
    ticks,
    ticksRef,
    edgeHandles,
    geometry,
    onShowTrimCoach: trimCoach.show,
    trimHint: {
      text: trimCoach.text,
      shown: trimCoach.shown,
      onDismiss: trimCoach.dismiss,
      onRelease: trimCoach.release,
    },
  });
}

export function ClipBlockLive(props: ClipBlockProps) {
  const laneEnv = useClipLaneEnv();
  return laneEnv ? (
    <ClipBlockInLaneCore {...props} env={laneEnv} />
  ) : (
    <ClipBlockStandalone {...props} />
  );
}

/** Re-renders only when its own props change (see `TrackLane`). */
export const ClipBlock = memo(ClipBlockLive);
