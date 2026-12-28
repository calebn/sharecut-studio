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
import { clipLabels } from "../utils/clipLabels";
import {
  clipTimingDelta,
  piecesSourceToTimelineNearest,
  type VirtualPiece,
} from "../utils/clipTiming";
import { rippleDetail } from "../utils/ripplePreview";
import type { ClipBlockGeometry } from "./clipBlockGeometry";
import { fittedClipLabel } from "./clipLabelFit";
import { FadeCurves } from "./FadeCurves";
import { HIT_SURFACE_PROPS, hitTargetProps } from "./hitTargets";
import { LANE_ITEM_HINT, returnFocusOnEscape } from "./itemFocus";
import { RippleArrow } from "./RippleArrow";
import { timelineTestIds } from "./selectors";
import { TrimHint } from "./TrimHint";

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

const TRIM_TIP = capabilityTooltip("daw.edit.trimClipEdge");
const FADE_TIP = capabilityTooltip("daw.edit.setClipFade");
const MOVE_TIP = capabilityTooltip("daw.edit.moveClips");

const HANDLE_KEYS =
  "Arrow keys adjust; Shift takes larger steps; Escape cancels a change in progress, then returns to the clip.";

const NO_TICKS: readonly number[] = [];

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

export function ClipBlockView({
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
  onHandlePointerDown,
  onHandlePointerMove,
  onHandlePointerUp,
  onHandlePointerCancel,
  onHandleFocus,
  onHandleBlur,
  onHandleKeyDown,
  onHandleKeyUp,
  bumpedHandle = null,
}: ClipBlockViewProps) {
  const {
    sourceStart,
    sourceEnd,
    spanSec,
    pieces,
    left,
    width,
    committedWidth,
    fadeInMs,
    fadeOutMs,
    fadeInPx,
    fadeOutPx,
    ghostExtraPx,
    fadeDragEdge,
    trimDragging,
    landing,
    gap,
    rippleSec,
  } = geometry;

  const blockRef = useRef<HTMLDivElement>(null);
  const timelineStart = left / zoomPxPerSec;
  // Saved times for the hit targets: the chooser names a target by them.
  const savedStart = clip.timeline_start;
  const savedEnd =
    savedStart + (clip.source_end - clip.source_start) + clipTimingDelta(clip);
  const labels = clipLabels({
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
  const label = fittedClipLabel(
    clipLabel(labels.speaker, labels.duration, width),
    labels.speaker,
    width,
    clip.join_left_clip_id != null ||
      (nextClip != null && isJoin(clip, nextClip)),
  );
  const handleKeyDown =
    (handle: ClipHandle) => (e: ReactKeyboardEvent<HTMLButtonElement>) => {
      const drafting = fadeDragEdge != null || trimDragging;
      onHandleKeyDown?.(handle, e);
      if (!drafting) returnFocusOnEscape(e);
    };
  const title =
    canMove && interactive ? `${labels.select} · ${MOVE_TIP}` : labels.select;
  // Render ignores the fades at a cut join: this clip's fade-in when its
  // incoming join is a cut, its fade-out when the next clip's join is.
  const cutIn = isCutJoin(clip);
  const cutOut = nextClip != null && isCutJoin(nextClip);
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
  const hasVisibleFadeCurves =
    (!cutIn && fadeInPx > 0) || (!cutOut && fadeOutPx > 0);

  return (
    <div
      ref={blockRef}
      data-testid={
        interactive ? timelineTestIds.clip : timelineTestIds.moveGhost
      }
      data-clip-id={clip.id}
      className={`clip-block${selected ? " selected" : ""}${isCrossfadeJoin(clip) ? " join-crossfade" : ""}${fadeDragEdge ? " fade-dragging" : ""}${trimDragging ? " trim-dragging" : ""}${moving ? " clip-moving" : ""}${previewHidden ? " clip-move-hidden" : ""}${!interactive ? " clip-move-ghost" : ""}`}
      style={
        {
          left,
          width,
          backgroundColor: color,
          "--clip-width": `${width}px`,
        } as CSSProperties
      }
      aria-hidden={!interactive}
    >
      {interactive ? (
        <button
          type="button"
          className={`clip-hit${canMove ? " clip-hit-moveable" : ""}`}
          {...SPACE_PLAYS}
          aria-label={labels.select}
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
          onPointerMove={hitHandlers?.onPointerMove}
          onPointerUp={hitHandlers?.onPointerUp}
          onPointerCancel={hitHandlers?.onPointerCancel}
          onLostPointerCapture={hitHandlers?.onLostPointerCapture}
          onBlur={hitHandlers?.onBlur}
          onClick={hitHandlers?.onClick}
          onDoubleClick={hitHandlers?.onDoubleClick}
          {...tip(title, describedBy(LANE_ITEM_HINT))}
        />
      ) : null}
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
      {hasVisibleFadeCurves ? (
        <FadeCurves
          widthPx={width}
          inPx={cutIn ? 0 : fadeInPx}
          outPx={cutOut ? 0 : fadeOutPx}
        />
      ) : null}
      {showFadeIn ? (
        <button
          type="button"
          className={`fade-corner in${clip.fade_in_ms === 0 ? " zero" : ""}`}
          {...hitTargetProps(
            "fade-in",
            clip.id,
            savedStart + playedFadesMs(clip).inMs / 1000,
            {
              selected: selected || fadeDragEdge === "in",
            },
          )}
          style={{ left: fadeInPx }}
          tabIndex={-1}
          aria-label={`Fade in, ${fadeInMs} ms`}
          onPointerDown={(e) => onHandlePointerDown?.("fade-in", e)}
          onFocus={(e) => onHandleFocus?.("fade-in", e)}
          onBlur={() => onHandleBlur?.("fade-in")}
          onKeyDown={handleKeyDown("fade-in")}
          onKeyUp={(e) => onHandleKeyUp?.("fade-in", e)}
          data-bump={bumpedHandle === "fade-in" ? "" : undefined}
          onPointerCancel={onHandlePointerCancel}
          onLostPointerCapture={onHandlePointerCancel}
          onPointerMove={onHandlePointerMove}
          onPointerUp={onHandlePointerUp}
          {...tip(
            FADE_TIP,
            describedBy(
              `${FADE_TIP}. ${HANDLE_KEYS} The Inspector also sets the length.`,
            ),
          )}
        />
      ) : null}
      {showFadeOut ? (
        <button
          type="button"
          className={`fade-corner out${clip.fade_out_ms === 0 ? " zero" : ""}`}
          {...hitTargetProps(
            "fade-out",
            clip.id,
            savedEnd - playedFadesMs(clip).outMs / 1000,
            {
              selected: selected || fadeDragEdge === "out",
            },
          )}
          style={{ right: fadeOutPx }}
          tabIndex={-1}
          aria-label={`Fade out, ${fadeOutMs} ms`}
          onPointerDown={(e) => onHandlePointerDown?.("fade-out", e)}
          onFocus={(e) => onHandleFocus?.("fade-out", e)}
          onBlur={() => onHandleBlur?.("fade-out")}
          onKeyDown={handleKeyDown("fade-out")}
          onKeyUp={(e) => onHandleKeyUp?.("fade-out", e)}
          data-bump={bumpedHandle === "fade-out" ? "" : undefined}
          onPointerCancel={onHandlePointerCancel}
          onLostPointerCapture={onHandlePointerCancel}
          onPointerMove={onHandlePointerMove}
          onPointerUp={onHandlePointerUp}
          {...tip(
            FADE_TIP,
            describedBy(
              `${FADE_TIP}. ${HANDLE_KEYS} The Inspector also sets the length.`,
            ),
          )}
        />
      ) : null}
      {fadeDragEdge ? (
        <span
          className={`fade-readout ${fadeDragEdge}`}
          style={
            fadeDragEdge === "in" ? { left: fadeInPx } : { right: fadeOutPx }
          }
          aria-hidden="true"
        >
          {fadeDragEdge === "in" ? fadeInMs : fadeOutMs} ms
        </span>
      ) : null}
      {showTrimHandles ? (
        <>
          <button
            type="button"
            className="trim-handle in"
            {...hitTargetProps("trim-in", clip.id, savedStart, { selected })}
            tabIndex={-1}
            aria-label="Trim start"
            onPointerDown={(e) => onHandlePointerDown?.("trim-in", e)}
            onFocus={(e) => onHandleFocus?.("trim-in", e)}
            onBlur={() => onHandleBlur?.("trim-in")}
            onKeyDown={handleKeyDown("trim-in")}
            onKeyUp={(e) => onHandleKeyUp?.("trim-in", e)}
            data-bump={bumpedHandle === "trim-in" ? "" : undefined}
            onPointerCancel={onHandlePointerCancel}
            onLostPointerCapture={onHandlePointerCancel}
            onPointerMove={onHandlePointerMove}
            onPointerUp={onHandlePointerUp}
            {...tip(
              `${TRIM_TIP} · start`,
              describedBy(
                `${TRIM_TIP}, ripple: later clips move. ${HANDLE_KEYS}`,
              ),
            )}
          />
          {selected && !moving && trimHint?.shown ? (
            <TrimHint anchor={blockRef} hint={trimHint} />
          ) : null}
          <button
            type="button"
            data-testid={timelineTestIds.trimOut}
            className="trim-handle out"
            {...hitTargetProps("trim-out", clip.id, savedEnd, { selected })}
            tabIndex={-1}
            aria-label="Trim end"
            onPointerDown={(e) => onHandlePointerDown?.("trim-out", e)}
            onFocus={(e) => onHandleFocus?.("trim-out", e)}
            onBlur={() => onHandleBlur?.("trim-out")}
            onKeyDown={handleKeyDown("trim-out")}
            onKeyUp={(e) => onHandleKeyUp?.("trim-out", e)}
            data-bump={bumpedHandle === "trim-out" ? "" : undefined}
            onPointerCancel={onHandlePointerCancel}
            onLostPointerCapture={onHandlePointerCancel}
            onPointerMove={onHandlePointerMove}
            onPointerUp={onHandlePointerUp}
            {...tip(
              `${TRIM_TIP} · end`,
              describedBy(
                `${TRIM_TIP}, ripple: later clips move. ${HANDLE_KEYS}`,
              ),
            )}
          />
        </>
      ) : null}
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
      {label && <span className="clip-label">{label}</span>}
    </div>
  );
}
