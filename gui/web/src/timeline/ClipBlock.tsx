import {
  type MutableRefObject,
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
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
import { MIN_CLIP_CSS_PX } from "../utils/timelineZoom.generated";
import {
  clipDrawsPieces,
  clipMediaStartSec,
  clipWaveformGainDb,
} from "../waveform/mediaRef";
import { type MediaRef, refKind } from "../waveform/types";
import {
  ClipBlockView,
  type ClipHitHandlers,
  MIN_UNSELECTED_HANDLE_WIDTH_PX,
} from "./ClipBlockView";
import {
  type ActiveEdgeDraftState,
  type ClipEdgeControllerProps,
} from "./ClipEdgeHandles";
import { type ClipBlockGeometry, clipBlockGeometry } from "./clipBlockGeometry";
import {
  ClipBodyDragGuard,
  type ClipBodyState,
  useClipBodyController,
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
import type { HitRouter } from "./hitRoutingTypes";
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

function buildClipWaveforms(opts: {
  clip: ClipRow;
  mediaRef: MediaRef;
  geometry: ClipBlockGeometry;
  zoomPxPerSec: number;
  color: string;
  role: string;
  gainDb: number;
}) {
  const { clip, mediaRef, geometry, zoomPxPerSec, color, role, gainDb } = opts;
  const waveKind = refKind(mediaRef);
  const waveClipGainDb = clipWaveformGainDb(clip, mediaRef);
  const waveform = clipDrawsPieces(clip, mediaRef) ? (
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
  ) : geometry.width >= MIN_CLIP_CSS_PX ? (
    <WaveformLayer
      mediaRef={mediaRef}
      kind={waveKind}
      mediaStartSec={clipMediaStartSec(clip, geometry.sourceStart, mediaRef)}
      clipLeftCss={geometry.left}
      clipWidthCss={geometry.width}
      zoom={zoomPxPerSec}
      colorVar={color}
      role={role}
      gainDb={gainDb}
      clipGainDb={waveClipGainDb}
    />
  ) : null;
  const ghostWaveform =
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
    ) : null;
  return { waveform, ghostWaveform };
}

function edgeHandleViewCallbacks(edgeHandles: ClipEdgeHandlesResult) {
  return {
    onHandlePointerDown: edgeHandles.onPointerDown,
    onHandlePointerMove: edgeHandles.onPointerMove,
    onHandlePointerUp: edgeHandles.onPointerUp,
    onHandlePointerCancel: edgeHandles.onPointerCancel,
    onHandleFocus: edgeHandles.onFocus,
    onHandleBlur: edgeHandles.onBlur,
    onHandleKeyDown: edgeHandles.onKeyDown,
    onHandleKeyUp: edgeHandles.onKeyUp,
  };
}

function renderClipBlockWithDragShell(opts: {
  props: ClipBlockProps;
  editable: boolean;
  snapEnabled: boolean;
  splitting: boolean;
  ticks: number[];
  bodyBumped: boolean;
  bodyActive: boolean;
  zoomNow: MutableRefObject<{ zoomPxPerSec: number }>;
  useSharedZoom: boolean;
  safeStateRef: MutableRefObject<ClipBodyState>;
  hitHandlers: ClipHitHandlers;
  cancelBodyDrag: () => void;
  edgeHandles: ClipEdgeHandlesResult;
  edgeController?: ClipEdgeControllerProps | null;
  geometry: ClipBlockGeometry;
  trimHint: {
    text: string;
    shown: boolean;
    onDismiss: () => void;
    onRelease?: () => void;
  };
  bridges: React.ReactNode;
}) {
  const {
    props,
    editable,
    snapEnabled,
    splitting,
    ticks,
    bodyBumped,
    bodyActive,
    zoomNow,
    useSharedZoom,
    safeStateRef,
    hitHandlers,
    cancelBodyDrag,
    edgeHandles,
    edgeController,
    geometry,
    trimHint,
    bridges,
  } = opts;
  const { clip, mediaRef, zoomPxPerSec, color, role, gainDb = 0 } = props;
  const { fadePreview, trimPreview, trimCommitting } = edgeHandles;
  const ripple = trimPreview
    ? rippleTrimOf(clip, trimPreview, trimPreview.mode)
    : null;
  const needsEdgeEffects =
    fadePreview != null ||
    trimPreview != null ||
    geometry.rollActive ||
    ripple != null;
  const drawTicks =
    (trimPreview != null && snapActive(snapEnabled, edgeHandles.altHeld)) ||
    splitting;
  const { waveform, ghostWaveform } = buildClipWaveforms({
    clip,
    mediaRef,
    geometry,
    zoomPxPerSec,
    color,
    role,
    gainDb,
  });
  const canMove = props.canMove ?? false;
  const interactive = props.interactive ?? true;
  const viewNode = ClipBlockView({
    clip,
    role,
    trackLabel: props.trackLabel,
    trackSpeaker: props.trackSpeaker,
    zoomPxPerSec,
    color,
    selected: props.selected,
    geometry,
    nextClip: props.nextClip,
    showHandles: editable && interactive,
    trimHint,
    canMove,
    moving: props.moving ?? false,
    previewHidden: props.previewHidden ?? false,
    interactive,
    tabStop: props.tabStop ?? true,
    snapTicks: drawTicks ? ticks : EMPTY_ARR,
    waveform,
    ghostWaveform,
    hitHandlers: interactive ? hitHandlers : undefined,
    edgeController,
    ...edgeHandleViewCallbacks(edgeHandles),
    bumpedHandle: bodyBumped ? "clip" : edgeHandles.bumped,
  });
  return (
    <>
      {viewNode}
      {bridges}
      {bodyActive || !useSharedZoom ? (
        <ClipBodyDragGuard
          stateRef={safeStateRef}
          zoomNowRef={zoomNow}
          zoomPxPerSec={zoomPxPerSec}
          useSharedZoom={useSharedZoom}
          ticks={ticks}
          canMove={canMove}
          cancelBodyDrag={cancelBodyDrag}
        />
      ) : null}
      {needsEdgeEffects ? (
        <ClipActiveEdgeEffects
          holdingMetrics={
            fadePreview != null || trimPreview != null || geometry.rollActive
          }
          ripple={ripple}
          trimCommitting={trimCommitting}
        />
      ) : null}
    </>
  );
}

function useClipBlockBodyAndView({
  props,
  editable,
  snapEnabled,
  splitting,
  ticks,
  router,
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
  router: HitRouter | null;
  sharedZoomNow?: MutableRefObject<{ zoomPxPerSec: number }>;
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
    zoomPxPerSec,
    selected,
    onSelect,
    onSelectClip,
    canMove = false,
    interactive = true,
    onMovePreview,
    onMoveCommit,
    onMoveCancel,
    onBodyStart,
    onBodyEnd,
    onRangeGesture,
  } = props;
  const controller = useClipBodyController({
    router,
    zoomPxPerSec,
    sharedZoomNow,
    ticks,
    bodyProps: {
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
      onBodyStart,
      onBodyEnd,
      onRangeGesture,
      edgeActive: edgeHandles.active,
    },
  });
  return renderClipBlockWithDragShell({
    props,
    editable,
    snapEnabled,
    splitting,
    ticks,
    ...controller,
    useSharedZoom: sharedZoomNow != null,
    edgeHandles,
    edgeController,
    geometry,
    trimHint,
    bridges,
  });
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

function renderClipLaneBridges(opts: {
  env: ClipLaneEnv;
  clip: ClipRow;
  trackId: string;
  selected: boolean;
  moving: boolean;
  interactive: boolean;
  needsSnapTicks: boolean;
  activeOwner: symbol | null;
  geometry: ClipBlockGeometry;
  trimPreview: ActiveEdgeDraftState["trimPreview"];
  setSelectedTrim: (next: SelectedTrimHintState | null) => void;
  setActiveTicks: (next: number[]) => void;
}) {
  const {
    env,
    clip,
    trackId,
    selected,
    moving,
    interactive,
    needsSnapTicks,
    activeOwner,
    geometry,
    trimPreview,
    setSelectedTrim,
    setActiveTicks,
  } = opts;
  if (!selected && !needsSnapTicks && !activeOwner) return null;
  return (
    <>
      {selected ? (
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
            trimPreview == null
              ? null
              : trimPreview.edge === "in"
                ? trimPreview.sourceStart
                : trimPreview.sourceEnd
          }
          enabled={interactive}
          onTicks={setActiveTicks}
        />
      ) : null}
      {activeOwner ? <ClipTrimCoachBridge owner={activeOwner} /> : null}
    </>
  );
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
  const fallbackRouter = useHitRouter();
  const router = env.hitRouter !== undefined ? env.hitRouter : fallbackRouter;
  const [selectedTrim, setSelectedTrim] =
    useState<SelectedTrimHintState | null>(null);
  const trimHint =
    props.selected && selectedTrim ? selectedTrim.trimHint : HIDDEN_TRIM_HINT;
  const activeOwner = props.selected
    ? (selectedTrim?.activeOwner ?? null)
    : null;
  const [activeTicks, setActiveTicks] = useState<number[]>(EMPTY_TICKS);
  const [activeEdgeState, setActiveEdgeState] =
    useState<ActiveEdgeDraftState | null>(null);
  const edgeHandles = activeEdgeState ?? IDLE_EDGE_HANDLES;
  const geometry = clipBlockGeometry({
    clip,
    zoomPxPerSec,
    rollPreview,
    trimPreview: edgeHandles.trimPreview,
    fadePreview: edgeHandles.fadePreview,
    previewTimelineStart,
  });
  const handlesNeeded =
    activeEdgeState !== null ||
    (env.editable &&
      interactive &&
      (props.selected ||
        moving ||
        geometry.width >= MIN_UNSELECTED_HANDLE_WIDTH_PX ||
        geometry.trimDragging ||
        clip.fade_in_ms > 0 ||
        clip.fade_out_ms > 0));
  const focusMask = useClipFocusMask(env, clip.id);
  const splitting = (focusMask & 1) !== 0;
  const snapFocus = (focusMask & 2) !== 0;
  const needsSnapTicks =
    interactive &&
    env.canSnap &&
    (snapFocus || edgeHandles.trimPreview != null);
  const ticks = needsSnapTicks ? activeTicks : EMPTY_TICKS;

  const metaRef = useRef({ env, clipId: clip.id, ticks });
  metaRef.current = { env, clipId: clip.id, ticks };
  const [{ onShowTrimCoach, getTicks }] = useState(() => ({
    onShowTrimCoach: () =>
      metaRef.current.env.showTrimCoachFor(metaRef.current.clipId),
    getTicks: () => metaRef.current.ticks,
  }));

  const edgeController: ClipEdgeControllerProps | null = handlesNeeded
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
    : null;

  const bridges = renderClipLaneBridges({
    env,
    clip,
    trackId,
    selected: props.selected,
    moving,
    interactive,
    needsSnapTicks,
    activeOwner,
    geometry,
    trimPreview: edgeHandles.trimPreview,
    setSelectedTrim,
    setActiveTicks,
  });

  return useClipBlockBodyAndView({
    props,
    editable: env.editable,
    snapEnabled: env.snapEnabled,
    splitting,
    ticks,
    router,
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
  const router = useHitRouter();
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
  ticksRef.current = ticks;
  const splitting = useSplitGuideOnClip(clip);
  const snapEnabled = useDawStore((st) => st.snapEnabled);

  return useClipBlockBodyAndView({
    props,
    editable,
    snapEnabled,
    splitting,
    ticks,
    router,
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
