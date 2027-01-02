import {
  memo,
  type PointerEventHandler,
  type FocusEvent as ReactFocusEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  useCallback,
  useLayoutEffect,
  useRef,
} from "react";
import { capabilityTooltip } from "../capabilities/capabilityCopy";
import type { CoachHint } from "../system/CoachTip";
import type { ClipRow } from "../types/project";
import { type TipAttrs, tip } from "../ui/tip";
import { describedBy } from "../ui/tipStore";
import type { ClipHandle } from "./ClipBlockView";
import type { FadeEdge } from "./clipBlockGeometry";
import type { PrecisionHandleFactory } from "./clipLaneEnv";
import { hitTargetProps } from "./hitTargets";
import { returnFocusOnEscape } from "./itemFocus";
import { timelineTestIds } from "./selectors";
import { TrimHint } from "./TrimHint";
import { useClipEdgeHandlesWithEnv } from "./useClipEdgeHandles";

const TRIM_TIP = capabilityTooltip("daw.edit.trimClipEdge");
const FADE_TIP = capabilityTooltip("daw.edit.setClipFade");

const HANDLE_KEYS =
  "Arrow keys adjust; Shift takes larger steps; Escape cancels a change in progress, then returns to the clip.";

const tipCache = new Map<string, { root: Element; attrs: TipAttrs }>();

function cachedHandleTip(key: string, text: string, detail: string): TipAttrs {
  const root = document.documentElement;
  const hit = tipCache.get(key);
  if (hit && hit.root === root) {
    const id = hit.attrs["aria-describedby"];
    if (!id || document.getElementById(id)?.isConnected) {
      return hit.attrs;
    }
  }
  const attrs = tip(text, describedBy(detail));
  tipCache.set(key, { root, attrs });
  return attrs;
}

export interface ClipEdgeHandlesProps {
  clipId: string;
  savedStart: number;
  savedEnd: number;
  fadeInOffsetSec: number;
  fadeOutOffsetSec: number;
  selected: boolean;
  showTrimHandles: boolean;
  showFadeIn: boolean;
  showFadeOut: boolean;
  fadeInZero: boolean;
  fadeOutZero: boolean;
  fadeInMs: number;
  fadeOutMs: number;
  fadeInPx: number;
  fadeOutPx: number;
  fadeDragEdge: FadeEdge | null;
  trimDragging: boolean;
  bumpedHandle: ClipHandle | "clip" | null;
  trimHintShown: boolean;
  trimHint?: CoachHint;
  blockRef: RefObject<HTMLDivElement | null>;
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
}

/**
 * Memoized trim and fade handles for `ClipBlockView`. When a clip has zero
 * fades and is idle, none of its props depend on `zoomPxPerSec`, so zooming
 * across handle-visible ranges skips re-rendering all four handle buttons.
 */
export type ActiveEdgeDraftState = {
  bumped: ClipHandle | null;
  altHeld: boolean;
  fadePreview: ReturnType<typeof useClipEdgeHandlesWithEnv>["fadePreview"];
  trimPreview: ReturnType<typeof useClipEdgeHandlesWithEnv>["trimPreview"];
  trimCommitting: boolean;
  active: boolean;
};

export interface ClipEdgeControllerProps {
  clip: ClipRow;
  trackId: string;
  neighborSourceLo: number;
  neighborSourceHi: number;
  zoomPxPerSec: number;
  getTicks: () => number[];
  onSelect: (clipId: string) => void;
  projectPath: string;
  projectEpoch: number;
  registerPrecision?: (
    clipId: string,
    getDriver: PrecisionHandleFactory,
  ) => () => void;
  onActiveStateChange: (next: ActiveEdgeDraftState | null) => void;
}

/**
 * In-lane stateful edge-handle controller mounted only when a clip can display
 * handles or is selected/moving, sparing narrow idle clips all edge-handle
 * hooks without remounting the parent clip block across the 16 px threshold.
 */
export function ClipEdgeHandlesLive({
  controller,
  ...handleProps
}: Omit<
  ClipEdgeHandlesProps,
  | "bumpedHandle"
  | "fadeDragEdge"
  | "trimDragging"
  | "onHandlePointerDown"
  | "onHandlePointerMove"
  | "onHandlePointerUp"
  | "onHandlePointerCancel"
  | "onHandleFocus"
  | "onHandleBlur"
  | "onHandleKeyDown"
  | "onHandleKeyUp"
> & {
  controller: ClipEdgeControllerProps;
  bumpedHandle: ClipHandle | "clip" | null;
  fadeDragEdge: FadeEdge | null;
  trimDragging: boolean;
}) {
  const edgeHandles = useClipEdgeHandlesWithEnv(controller);
  const lastActiveRef = useRef(false);
  const { onActiveStateChange } = controller;
  const { bumped, altHeld, fadePreview, trimPreview, trimCommitting, active } =
    edgeHandles;
  useLayoutEffect(() => {
    const hasState =
      active ||
      bumped != null ||
      altHeld ||
      fadePreview != null ||
      trimPreview != null ||
      trimCommitting;
    if (!hasState && !lastActiveRef.current) return;
    lastActiveRef.current = hasState;
    onActiveStateChange(
      hasState
        ? { bumped, altHeld, fadePreview, trimPreview, trimCommitting, active }
        : null,
    );
  }, [
    active,
    bumped,
    altHeld,
    fadePreview,
    trimPreview,
    trimCommitting,
    onActiveStateChange,
  ]);

  return (
    <ClipEdgeHandles
      {...handleProps}
      bumpedHandle={
        handleProps.bumpedHandle === "clip" ? "clip" : edgeHandles.bumped
      }
      fadeDragEdge={edgeHandles.fadePreview?.edge ?? null}
      trimDragging={edgeHandles.trimPreview !== null}
      onHandlePointerDown={edgeHandles.onPointerDown}
      onHandlePointerMove={edgeHandles.onPointerMove}
      onHandlePointerUp={edgeHandles.onPointerUp}
      onHandlePointerCancel={edgeHandles.onPointerCancel}
      onHandleFocus={edgeHandles.onFocus}
      onHandleBlur={edgeHandles.onBlur}
      onHandleKeyDown={edgeHandles.onKeyDown}
      onHandleKeyUp={edgeHandles.onKeyUp}
    />
  );
}

export const ClipEdgeHandles = memo(function ClipEdgeHandles({
  clipId,
  savedStart,
  savedEnd,
  fadeInOffsetSec,
  fadeOutOffsetSec,
  selected,
  showTrimHandles,
  showFadeIn,
  showFadeOut,
  fadeInZero,
  fadeOutZero,
  fadeInMs,
  fadeOutMs,
  fadeInPx,
  fadeOutPx,
  fadeDragEdge,
  trimDragging,
  bumpedHandle,
  trimHintShown,
  trimHint,
  blockRef,
  onHandlePointerDown,
  onHandlePointerMove,
  onHandlePointerUp,
  onHandlePointerCancel,
  onHandleFocus,
  onHandleBlur,
  onHandleKeyDown,
  onHandleKeyUp,
}: ClipEdgeHandlesProps) {
  const handleKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLButtonElement>) => {
      const handle = e.currentTarget.dataset.clipHandle as ClipHandle;
      const drafting = fadeDragEdge != null || trimDragging;
      onHandleKeyDown?.(handle, e);
      if (!drafting) returnFocusOnEscape(e);
    },
    [fadeDragEdge, trimDragging, onHandleKeyDown],
  );
  const handlePointerDown = useCallback(
    (e: ReactPointerEvent<HTMLButtonElement>) => {
      onHandlePointerDown?.(
        e.currentTarget.dataset.clipHandle as ClipHandle,
        e,
      );
    },
    [onHandlePointerDown],
  );
  const handleFocus = useCallback(
    (e: ReactFocusEvent<HTMLButtonElement>) => {
      onHandleFocus?.(e.currentTarget.dataset.clipHandle as ClipHandle, e);
    },
    [onHandleFocus],
  );
  const handleBlur = useCallback(
    (e: ReactFocusEvent<HTMLButtonElement>) => {
      onHandleBlur?.(e.currentTarget.dataset.clipHandle as ClipHandle);
    },
    [onHandleBlur],
  );
  const handleKeyUp = useCallback(
    (e: ReactKeyboardEvent<HTMLButtonElement>) => {
      onHandleKeyUp?.(e.currentTarget.dataset.clipHandle as ClipHandle, e);
    },
    [onHandleKeyUp],
  );

  const fadeTip = cachedHandleTip(
    "fade",
    FADE_TIP,
    `${FADE_TIP}. ${HANDLE_KEYS} The Inspector also sets the length.`,
  );
  const trimInTip = cachedHandleTip(
    "trim-in",
    `${TRIM_TIP} · start`,
    `${TRIM_TIP}, ripple: later clips move. ${HANDLE_KEYS}`,
  );
  const trimOutTip = cachedHandleTip(
    "trim-out",
    `${TRIM_TIP} · end`,
    `${TRIM_TIP}, ripple: later clips move. ${HANDLE_KEYS}`,
  );

  return (
    <>
      {showFadeIn ? (
        <button
          type="button"
          data-clip-handle="fade-in"
          className={`fade-corner in${fadeInZero ? " zero" : ""}`}
          {...hitTargetProps("fade-in", clipId, savedStart + fadeInOffsetSec, {
            selected: selected || fadeDragEdge === "in",
          })}
          style={{ left: fadeInPx }}
          tabIndex={-1}
          aria-label={`Fade in, ${fadeInMs} ms`}
          onPointerDown={handlePointerDown}
          onFocus={handleFocus}
          onBlur={handleBlur}
          onKeyDown={handleKeyDown}
          onKeyUp={handleKeyUp}
          data-bump={bumpedHandle === "fade-in" ? "" : undefined}
          onPointerCancel={onHandlePointerCancel}
          onLostPointerCapture={onHandlePointerCancel}
          onPointerMove={onHandlePointerMove}
          onPointerUp={onHandlePointerUp}
          {...fadeTip}
        />
      ) : null}
      {showFadeOut ? (
        <button
          type="button"
          data-clip-handle="fade-out"
          className={`fade-corner out${fadeOutZero ? " zero" : ""}`}
          {...hitTargetProps("fade-out", clipId, savedEnd - fadeOutOffsetSec, {
            selected: selected || fadeDragEdge === "out",
          })}
          style={{ right: fadeOutPx }}
          tabIndex={-1}
          aria-label={`Fade out, ${fadeOutMs} ms`}
          onPointerDown={handlePointerDown}
          onFocus={handleFocus}
          onBlur={handleBlur}
          onKeyDown={handleKeyDown}
          onKeyUp={handleKeyUp}
          data-bump={bumpedHandle === "fade-out" ? "" : undefined}
          onPointerCancel={onHandlePointerCancel}
          onLostPointerCapture={onHandlePointerCancel}
          onPointerMove={onHandlePointerMove}
          onPointerUp={onHandlePointerUp}
          {...fadeTip}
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
            data-clip-handle="trim-in"
            className="trim-handle in"
            {...hitTargetProps("trim-in", clipId, savedStart, { selected })}
            tabIndex={-1}
            aria-label="Trim start"
            onPointerDown={handlePointerDown}
            onFocus={handleFocus}
            onBlur={handleBlur}
            onKeyDown={handleKeyDown}
            onKeyUp={handleKeyUp}
            data-bump={bumpedHandle === "trim-in" ? "" : undefined}
            onPointerCancel={onHandlePointerCancel}
            onLostPointerCapture={onHandlePointerCancel}
            onPointerMove={onHandlePointerMove}
            onPointerUp={onHandlePointerUp}
            {...trimInTip}
          />
          {trimHintShown && trimHint ? (
            <TrimHint anchor={blockRef} hint={trimHint} />
          ) : null}
          <button
            type="button"
            data-clip-handle="trim-out"
            data-testid={timelineTestIds.trimOut}
            className="trim-handle out"
            {...hitTargetProps("trim-out", clipId, savedEnd, { selected })}
            tabIndex={-1}
            aria-label="Trim end"
            onPointerDown={handlePointerDown}
            onFocus={handleFocus}
            onBlur={handleBlur}
            onKeyDown={handleKeyDown}
            onKeyUp={handleKeyUp}
            data-bump={bumpedHandle === "trim-out" ? "" : undefined}
            onPointerCancel={onHandlePointerCancel}
            onLostPointerCapture={onHandlePointerCancel}
            onPointerMove={onHandlePointerMove}
            onPointerUp={onHandlePointerUp}
            {...trimOutTip}
          />
        </>
      ) : null}
    </>
  );
});
