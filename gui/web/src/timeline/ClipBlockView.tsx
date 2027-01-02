import {
  type ButtonHTMLAttributes,
  type CSSProperties,
  type PointerEventHandler,
  type FocusEvent as ReactFocusEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type PointerEvent as ReactPointerEvent,
  useRef,
} from "react";
import { capabilityTooltip } from "../capabilities/capabilityCopy";
import { playedFadesMs } from "../edit/fadeLimits";
import { isCrossfadeJoin, isCutJoin, isJoin } from "../edit/joinRender";
import { SPACE_PLAYS } from "../keymap/typing";
import type { CoachHint } from "../system/CoachTip";
import type { ClipRow } from "../types/project";
import { RippleMark } from "../ui/RippleMark";
import { tip } from "../ui/tip";
import { describedBy } from "../ui/tipStore";
import { clipSelectLabels } from "../utils/clipLabels";
import {
  clipTimingDelta,
  piecesSourceToTimelineNearest,
  type VirtualPiece,
} from "../utils/clipTiming";
import { rippleDetail } from "../utils/ripplePreview";
import {
  type ClipEdgeControllerProps,
  ClipEdgeHandles,
  ClipEdgeHandlesLive,
} from "./ClipEdgeHandles";
import type { ClipBlockGeometry } from "./clipBlockGeometry";
import { fittedClipLabel } from "./clipLabelFit";
import { FadeCurves } from "./FadeCurves";
import { HIT_SURFACE_PROPS, hitTargetProps } from "./hitTargets";
import { LANE_ITEM_HINT } from "./itemFocus";
import { RippleArrow } from "./RippleArrow";
import { timelineTestIds } from "./selectors";

/** Clip-local overlay spans for source regions, clamped to the visible window. */
function RegionSpans({
  regions,
  className,
  keyPrefix,
  testId,
  pieces,
  sourceStart,
  sourceEnd,
  zoomPxPerSec,
}: {
  regions: readonly { start_s: number; end_s: number }[] | undefined;
  className: string;
  keyPrefix: string;
  testId?: string;
  pieces: readonly VirtualPiece[];
  sourceStart: number;
  sourceEnd: number;
  zoomPxPerSec: number;
}) {
  return (
    <>
      {(regions ?? []).map((region, i) =>
        pieces.map((piece, j) => {
          const start = Math.max(region.start_s, sourceStart, piece.srcA);
          const end = Math.min(region.end_s, sourceEnd, piece.srcB);
          if (!(end > start + 1e-9)) {
            return null;
          }
          return (
            <span
              key={`${keyPrefix}-${region.start_s}-${region.end_s}-${i}-${j}`}
              data-testid={testId}
              className={className}
              style={{
                left:
                  (piece.tlA + (start - piece.srcA) * piece.scale) *
                  zoomPxPerSec,
                width: Math.max(1, (end - start) * piece.scale * zoomPxPerSec),
              }}
              aria-hidden
            />
          );
        }),
      )}
    </>
  );
}

function clipLabel(speaker: string, duration: string, width: number): string {
  if (width < 24) {
    return "";
  }
  if (width < 60) {
    return speaker;
  }
  return `${speaker} · ${duration}`;
}

/**
 * Minimum clip width (px) at which unselected trim and zero-fade handles mount.
 * Matches two `0.5rem` (8 px) trim strips placed side by side.
 */
export const MIN_UNSELECTED_HANDLE_WIDTH_PX = 16;

const MOVE_TIP = capabilityTooltip("daw.edit.moveClips");

const NO_TICKS: readonly number[] = [];

type CachedClipMeta = {
  trackSpeaker: string | undefined;
  trackLabel: string | undefined;
  role: string;
  canMove: boolean;
  labels: ReturnType<typeof clipSelectLabels>;
  hitTip: ReturnType<typeof tip>;
};

const clipMetaCache = new WeakMap<ClipRow, CachedClipMeta>();

function cachedClipMeta(
  clip: ClipRow,
  trackSpeaker: string | undefined,
  trackLabel: string | undefined,
  role: string,
  canMove: boolean,
): CachedClipMeta {
  const hit = clipMetaCache.get(clip);
  const descId = hit?.hitTip["aria-describedby"];
  if (
    hit &&
    (!descId || document.getElementById(descId)?.isConnected) &&
    hit.trackSpeaker === trackSpeaker &&
    hit.trackLabel === trackLabel &&
    hit.role === role &&
    hit.canMove === canMove
  ) {
    return hit;
  }
  const labels = clipSelectLabels({ clip, trackSpeaker, trackLabel, role });
  const title = canMove ? `${labels.select} · ${MOVE_TIP}` : labels.select;
  const built: CachedClipMeta = {
    trackSpeaker,
    trackLabel,
    role,
    canMove,
    labels,
    hitTip: tip(title, describedBy(LANE_ITEM_HINT)),
  };
  clipMetaCache.set(clip, built);
  return built;
}

export type ClipHandle = "fade-in" | "fade-out" | "trim-in" | "trim-out";
export type ClipHitHandlers = Pick<
  ButtonHTMLAttributes<HTMLButtonElement>,
  | "onPointerDown"
  | "onPointerMove"
  | "onPointerUp"
  | "onPointerCancel"
  | "onLostPointerCapture"
  | "onBlur"
  | "onClick"
  | "onDoubleClick"
>;

export interface ClipBlockViewProps {
  clip: ClipRow;
  role: string;
  /** Speaker identity from the clip's origin track; falls back to its label. */
  trackSpeaker?: string;
  /** Track name on the clip label where the header rail is too narrow (phone). */
  trackLabel?: string;
  zoomPxPerSec: number;
  color: string;
  selected: boolean;
  /** `clipBlockGeometry` for the committed clip or the live preview. */
  geometry: ClipBlockGeometry;
  /** Next clip on this track: a cut join into it hides this fade-out. */
  nextClip: ClipRow | null;
  /** Editable project and interactive clip: draw trim and fade handles. */
  showHandles: boolean;
  trimHint?: CoachHint;
  canMove?: boolean;
  moving?: boolean;
  previewHidden?: boolean;
  /** Ghost on a dest lane: paint only, no hit or handles. */
  interactive?: boolean;
  tabStop?: boolean;
  /** Inaudible-cut snap ticks (source seconds). */
  snapTicks?: readonly number[];
  /** Optional handle controller slot rendered inside `.clip-block` (`null` skips handles). */
  edgeController?: ClipEdgeControllerProps | null;
  /** Clip waveform (the live adapter passes WaveformLayer). */
  waveform?: ReactNode;
  /** Trim-ghost waveform, drawn inside the ghost when `geometry.ghostExtraPx > 0`. */
  ghostWaveform?: ReactNode;
  hitHandlers?: ClipHitHandlers;
  onHandlePointerDown?: (
    handle: ClipHandle,
    e: ReactPointerEvent<HTMLButtonElement>,
  ) => void;
  onHandlePointerMove?: PointerEventHandler<HTMLButtonElement>;
  onHandlePointerUp?: PointerEventHandler<HTMLButtonElement>;
  onHandlePointerCancel?: PointerEventHandler<HTMLButtonElement>;
  onHandleFocus?: (
    handle: ClipHandle,
    event: ReactFocusEvent<HTMLButtonElement>,
  ) => void;
  onHandleBlur?: (handle: ClipHandle) => void;
  onHandleKeyDown?: (
    handle: ClipHandle,
    event: ReactKeyboardEvent<HTMLButtonElement>,
  ) => void;
  onHandleKeyUp?: (
    handle: ClipHandle,
    event: ReactKeyboardEvent<HTMLButtonElement>,
  ) => void;
  /**
   * A held arrow key stopped this handle at a soft boundary or limit, or a
   * move pressed the clip (`"clip"`) against the session start.
   */
  bumpedHandle?: ClipHandle | "clip" | null;
}

function resolveClipViewMeta(opts: {
  clip: ClipRow;
  trackSpeaker?: string;
  trackLabel?: string;
  role: string;
  canMove: boolean;
  interactive: boolean;
  width: number;
  sourceStart: number;
  sourceEnd: number;
  timelineStart: number;
  spanSec: number;
  nextClip: ClipRow | null;
}) {
  const {
    clip,
    trackSpeaker,
    trackLabel,
    role,
    canMove,
    interactive,
    width,
    sourceStart,
    sourceEnd,
    timelineStart,
    spanSec,
    nextClip,
  } = opts;
  const wideLabel = width >= 24;
  if (!interactive && !wideLabel) {
    return { selectLabel: undefined, hitTip: undefined, label: "" };
  }
  const isCommittedGeometry =
    sourceStart === clip.source_start &&
    sourceEnd === clip.source_end &&
    timelineStart === clip.timeline_start &&
    Math.abs(spanSec - (clip.timeline_end - clip.timeline_start)) < 1e-9;
  const meta = isCommittedGeometry
    ? cachedClipMeta(clip, trackSpeaker, trackLabel, role, canMove)
    : (() => {
        const labels = clipSelectLabels({
          clip: {
            source_start: sourceStart,
            source_end: sourceEnd,
            timeline_start: timelineStart,
            timeline_end: timelineStart + spanSec,
            timing: clip.timing,
            timing_steps: clip.timing_steps,
          },
          trackSpeaker,
          trackLabel,
          role,
        });
        const title = canMove
          ? `${labels.select} · ${MOVE_TIP}`
          : labels.select;
        return { labels, hitTip: tip(title, describedBy(LANE_ITEM_HINT)) };
      })();
  const label = !wideLabel
    ? ""
    : fittedClipLabel(
        clipLabel(meta.labels.speaker, meta.labels.duration, width),
        meta.labels.speaker,
        width,
        clip.join_left_clip_id != null ||
          (nextClip != null && isJoin(clip, nextClip)),
      );
  return {
    selectLabel: meta.labels.select,
    hitTip: interactive ? meta.hitTip : undefined,
    label,
  };
}

function renderClipHandleLayer(opts: {
  clip: ClipRow;
  geometry: ClipBlockGeometry;
  selected: boolean;
  moving: boolean;
  trimHint?: ClipBlockViewProps["trimHint"];
  showHandles: boolean;
  cutIn: boolean;
  cutOut: boolean;
  savedStart: number;
  savedEnd: number;
  edgeController?: ClipEdgeControllerProps | null;
  bumpedHandle: ClipHandle | "clip" | null;
  blockRef: React.RefObject<HTMLDivElement | null>;
  handleProps: Pick<
    ClipBlockViewProps,
    | "onHandlePointerDown"
    | "onHandlePointerMove"
    | "onHandlePointerUp"
    | "onHandlePointerCancel"
    | "onHandleFocus"
    | "onHandleBlur"
    | "onHandleKeyDown"
    | "onHandleKeyUp"
  >;
}) {
  const {
    clip,
    geometry,
    selected,
    moving,
    trimHint,
    showHandles,
    cutIn,
    cutOut,
    savedStart,
    savedEnd,
    edgeController,
    bumpedHandle,
    blockRef,
    handleProps,
  } = opts;
  const {
    width,
    fadeInMs,
    fadeOutMs,
    fadeInPx,
    fadeOutPx,
    fadeDragEdge,
    trimDragging,
  } = geometry;
  const handlesReady =
    selected ||
    trimDragging ||
    fadeDragEdge != null ||
    bumpedHandle != null ||
    width >= MIN_UNSELECTED_HANDLE_WIDTH_PX;
  const showTrimHandles = showHandles && handlesReady;
  const showFadeIn =
    showHandles && !cutIn && (handlesReady || clip.fade_in_ms > 0);
  const showFadeOut =
    showHandles && !cutOut && (handlesReady || clip.fade_out_ms > 0);
  const playedFades =
    showFadeIn || showFadeOut ? playedFadesMs(clip) : { inMs: 0, outMs: 0 };
  const activeHint =
    selected && !moving && trimHint?.shown ? trimHint : undefined;
  const sharedHandleProps = {
    clipId: clip.id,
    savedStart,
    savedEnd,
    fadeInOffsetSec: playedFades.inMs / 1000,
    fadeOutOffsetSec: playedFades.outMs / 1000,
    selected,
    showTrimHandles,
    showFadeIn,
    showFadeOut,
    fadeInZero: clip.fade_in_ms === 0,
    fadeOutZero: clip.fade_out_ms === 0,
    fadeInMs,
    fadeOutMs,
    fadeInPx,
    fadeOutPx,
    fadeDragEdge,
    trimDragging,
    bumpedHandle,
    trimHintShown: Boolean(activeHint),
    trimHint: activeHint,
    blockRef,
  };
  if (edgeController === null) return null;
  if (edgeController) {
    return (
      <ClipEdgeHandlesLive controller={edgeController} {...sharedHandleProps} />
    );
  }
  if (!showTrimHandles && !showFadeIn && !showFadeOut && fadeDragEdge == null) {
    return null;
  }
  return <ClipEdgeHandles {...sharedHandleProps} {...handleProps} />;
}

function renderClipMoveAndTrimOverlay(
  geometry: ClipBlockGeometry,
  cutIn: boolean,
  cutOut: boolean,
  ghostWaveform?: ReactNode,
) {
  const {
    width,
    committedWidth,
    fadeInPx,
    fadeOutPx,
    ghostExtraPx,
    landing,
    gap,
    rippleSec,
  } = geometry;
  return (
    <>
      {landing ? (
        <>
          {landing.left < 0 ? (
            <span
              className="clip-trimmed-span"
              style={{ left: landing.left, width: -landing.left }}
              aria-hidden="true"
            />
          ) : null}
          <span
            className="clip-landing"
            style={{ left: landing.left, width: landing.width }}
            aria-hidden="true"
          />
          <RippleArrow from={0} to={landing.left} />
        </>
      ) : null}
      {gap ? (
        <span
          className="clip-trimmed-span"
          style={{ left: gap.left, width: gap.width }}
          aria-hidden="true"
        />
      ) : null}
      {rippleSec !== 0 ? (
        <span className="trim-readout" aria-hidden="true">
          <RippleMark detail={rippleDetail(rippleSec)} />
        </span>
      ) : null}
      {ghostExtraPx > 0 ? (
        // The clip's padding box starts 1px in (its border): -1 puts the
        // ghost's border box, and so its layer (1px outside the ghost's
        // dashed border, like the clip's), at timeline x left + committedWidth.
        <span
          data-testid={timelineTestIds.trimGhost}
          className="clip-trim-ghost"
          style={{ width: ghostExtraPx, left: committedWidth - 1 }}
          aria-hidden
        >
          {ghostWaveform}
        </span>
      ) : null}
      {(!cutIn && fadeInPx > 0) || (!cutOut && fadeOutPx > 0) ? (
        <FadeCurves
          widthPx={width}
          inPx={cutIn ? 0 : fadeInPx}
          outPx={cutOut ? 0 : fadeOutPx}
        />
      ) : null}
    </>
  );
}

function renderClipBlockSubLayers(opts: {
  clip: ClipRow;
  geometry: ClipBlockGeometry;
  zoomPxPerSec: number;
  selected: boolean;
  moving: boolean;
  trimHint?: ClipBlockViewProps["trimHint"];
  showHandles: boolean;
  cutIn: boolean;
  cutOut: boolean;
  savedStart: number;
  savedEnd: number;
  snapTicks: readonly number[];
  waveform?: ReactNode;
  ghostWaveform?: ReactNode;
  edgeController?: ClipEdgeControllerProps | null;
  bumpedHandle: ClipHandle | "clip" | null;
  blockRef: React.RefObject<HTMLDivElement | null>;
  handleProps: Pick<
    ClipBlockViewProps,
    | "onHandlePointerDown"
    | "onHandlePointerMove"
    | "onHandlePointerUp"
    | "onHandlePointerCancel"
    | "onHandleFocus"
    | "onHandleBlur"
    | "onHandleKeyDown"
    | "onHandleKeyUp"
  >;
}) {
  const {
    clip,
    geometry,
    zoomPxPerSec,
    cutIn,
    cutOut,
    snapTicks,
    waveform,
    ghostWaveform,
  } = opts;
  const { sourceStart, sourceEnd, pieces } = geometry;
  return (
    <>
      {renderClipMoveAndTrimOverlay(geometry, cutIn, cutOut, ghostWaveform)}
      {renderClipHandleLayer(opts)}
      {waveform}
      {snapTicks.length > 0 ? (
        <span className="clip-waveform-overlays" aria-hidden>
          {snapTicks.map((t) => (
            <span
              key={`s-${t}`}
              data-testid={timelineTestIds.snapTick}
              data-source-sec={t}
              className="clip-waveform-snap"
              style={{
                left: piecesSourceToTimelineNearest(pieces, t) * zoomPxPerSec,
              }}
            />
          ))}
        </span>
      ) : null}
      {clip.mute_regions?.length ? (
        <RegionSpans
          regions={clip.mute_regions}
          className="clip-mute-region"
          keyPrefix="mute"
          testId={timelineTestIds.muteRegion}
          pieces={pieces}
          sourceStart={sourceStart}
          sourceEnd={sourceEnd}
          zoomPxPerSec={zoomPxPerSec}
        />
      ) : null}
      {clip.clipping_regions?.length ? (
        <RegionSpans
          regions={clip.clipping_regions}
          className="clip-clipping-region"
          keyPrefix="clipping"
          pieces={pieces}
          sourceStart={sourceStart}
          sourceEnd={sourceEnd}
          zoomPxPerSec={zoomPxPerSec}
        />
      ) : null}
    </>
  );
}

export function ClipBlockView(props: ClipBlockViewProps) {
  const {
    clip,
    role,
    trackSpeaker,
    trackLabel,
    zoomPxPerSec,
    color,
    selected,
    geometry,
    nextClip,
    showHandles,
    trimHint,
    canMove = false,
    moving = false,
    previewHidden = false,
    interactive = true,
    tabStop = true,
    snapTicks = NO_TICKS,
    waveform,
    ghostWaveform,
    hitHandlers,
    edgeController,
    bumpedHandle = null,
  } = props;
  const {
    sourceStart,
    sourceEnd,
    spanSec,
    left,
    width,
    fadeDragEdge,
    trimDragging,
  } = geometry;
  const blockRef = useRef<HTMLDivElement>(null);
  const timelineStart = geometry.timelineStart ?? left / zoomPxPerSec;
  const savedStart = clip.timeline_start;
  const savedEnd =
    savedStart + (clip.source_end - clip.source_start) + clipTimingDelta(clip);
  const { selectLabel, hitTip, label } = resolveClipViewMeta({
    clip,
    trackSpeaker,
    trackLabel,
    role,
    canMove,
    interactive,
    width,
    sourceStart,
    sourceEnd,
    timelineStart,
    spanSec,
    nextClip,
  });
  const cutIn = isCutJoin(clip);
  const cutOut = nextClip != null && isCutJoin(nextClip);
  const blockStyle = (
    selected
      ? { left, width, backgroundColor: color, "--clip-width": `${width}px` }
      : { left, width, backgroundColor: color }
  ) as CSSProperties;

  return (
    <div
      ref={blockRef}
      data-testid={
        interactive ? timelineTestIds.clip : timelineTestIds.moveGhost
      }
      data-clip-id={clip.id}
      className={`clip-block${selected ? " selected" : ""}${isCrossfadeJoin(clip) ? " join-crossfade" : ""}${fadeDragEdge ? " fade-dragging" : ""}${trimDragging ? " trim-dragging" : ""}${moving ? " clip-moving" : ""}${previewHidden ? " clip-move-hidden" : ""}${!interactive ? " clip-move-ghost" : ""}`}
      style={blockStyle}
      aria-hidden={!interactive}
    >
      {interactive ? (
        <button
          type="button"
          className={`clip-hit${canMove ? " clip-hit-moveable" : ""}`}
          {...SPACE_PLAYS}
          aria-label={selectLabel}
          aria-pressed={selected}
          tabIndex={tabStop ? 0 : -1}
          data-lane-start={clip.timeline_start}
          data-lane-end={savedEnd}
          {...(canMove
            ? hitTargetProps("clip", clip.id, savedStart, {
                selected,
                spanSec: savedEnd - savedStart,
              })
            : HIT_SURFACE_PROPS)}
          data-bump={bumpedHandle === "clip" ? "" : undefined}
          onPointerDown={hitHandlers?.onPointerDown}
          onClick={hitHandlers?.onClick}
          onDoubleClick={hitHandlers?.onDoubleClick}
          {...hitTip}
        />
      ) : null}
      {renderClipBlockSubLayers({
        clip,
        geometry,
        zoomPxPerSec,
        selected,
        moving,
        trimHint,
        showHandles,
        cutIn,
        cutOut,
        savedStart,
        savedEnd,
        snapTicks,
        waveform,
        ghostWaveform,
        edgeController,
        bumpedHandle,
        blockRef,
        handleProps: props,
      })}
      {label && <span className="clip-label">{label}</span>}
    </div>
  );
}
