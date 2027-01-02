import {
  memo,
  type PointerEventHandler,
  type FocusEvent as ReactFocusEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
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

type HandleTipsBundle = {
  root: Element;
  fade: TipAttrs;
  trimIn: TipAttrs;
  trimOut: TipAttrs;
};

let cachedTips: HandleTipsBundle | null = null;

function handleTips(): HandleTipsBundle {
  const root = document.documentElement;
  if (cachedTips && cachedTips.root === root) {
    const id = cachedTips.fade["aria-describedby"];
    if (!id || document.getElementById(id)?.isConnected) {
      return cachedTips;
    }
  }
  cachedTips = {
    root,
    fade: tip(
      FADE_TIP,
      describedBy(
        `${FADE_TIP}. ${HANDLE_KEYS} The Inspector also sets the length.`,
      ),
    ),
    trimIn: tip(
      `${TRIM_TIP} · start`,
      describedBy(`${TRIM_TIP}, ripple: later clips move. ${HANDLE_KEYS}`),
    ),
    trimOut: tip(
      `${TRIM_TIP} · end`,
      describedBy(`${TRIM_TIP}, ripple: later clips move. ${HANDLE_KEYS}`),
    ),
  };
  return cachedTips;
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
  ) => boolean | void;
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

type EdgeDispatchSource = {
  fadeDragEdge: FadeEdge | null;
  trimDragging: boolean;
  onHandlePointerDown?: ClipEdgeHandlesProps["onHandlePointerDown"];
  onHandlePointerMove?: ClipEdgeHandlesProps["onHandlePointerMove"];
  onHandlePointerUp?: ClipEdgeHandlesProps["onHandlePointerUp"];
  onHandlePointerCancel?: ClipEdgeHandlesProps["onHandlePointerCancel"];
  onHandleFocus?: ClipEdgeHandlesProps["onHandleFocus"];
  onHandleBlur?: ClipEdgeHandlesProps["onHandleBlur"];
  onHandleKeyDown?: ClipEdgeHandlesProps["onHandleKeyDown"];
  onHandleKeyUp?: ClipEdgeHandlesProps["onHandleKeyUp"];
};

function useClipEdgeDispatch(source: EdgeDispatchSource) {
  const latestRef = useRef(source);
  latestRef.current = source;
  const activePointersRef = useRef(new Map<number, () => void>());
  const [dispatch] = useState(() => ({
    onKeyDown: (e: ReactKeyboardEvent<HTMLButtonElement>) => {
      const l = latestRef.current;
      const handle = e.currentTarget.dataset.clipHandle as ClipHandle;
      const drafting = l.fadeDragEdge != null || l.trimDragging;
      l.onHandleKeyDown?.(handle, e);
      if (!drafting) returnFocusOnEscape(e);
    },
    onPointerDown: (e: ReactPointerEvent<HTMLButtonElement>) => {
      const target = e.currentTarget;
      const handle = target.dataset.clipHandle as ClipHandle;
      const pid = e.pointerId;
      activePointersRef.current.get(pid)?.();
      const started = latestRef.current.onHandlePointerDown?.(handle, e);
      if (started === false) return;
      const onMove = (ev: globalThis.PointerEvent) =>
        latestRef.current.onHandlePointerMove?.(
          ev as unknown as ReactPointerEvent<HTMLButtonElement>,
        );
      const stop = () => {
        target.removeEventListener("pointermove", onMove);
        target.removeEventListener("pointerup", onUp);
        target.removeEventListener("pointercancel", onCancel);
        target.removeEventListener("lostpointercapture", onCancel);
        if (activePointersRef.current.get(pid) === stop) {
          activePointersRef.current.delete(pid);
        }
      };
      const onUp = (ev: globalThis.PointerEvent) => {
        latestRef.current.onHandlePointerUp?.(
          ev as unknown as ReactPointerEvent<HTMLButtonElement>,
        );
        if (ev.pointerId === pid) stop();
      };
      const onCancel = (ev: globalThis.PointerEvent) => {
        latestRef.current.onHandlePointerCancel?.(
          ev as unknown as ReactPointerEvent<HTMLButtonElement>,
        );
        if (ev.pointerId === pid) stop();
      };
      activePointersRef.current.set(pid, stop);
      target.addEventListener("pointermove", onMove);
      target.addEventListener("pointerup", onUp);
      target.addEventListener("pointercancel", onCancel);
      target.addEventListener("lostpointercapture", onCancel);
    },
    onFocus: (e: ReactFocusEvent<HTMLButtonElement>) => {
      latestRef.current.onHandleFocus?.(
        e.currentTarget.dataset.clipHandle as ClipHandle,
        e,
      );
    },
    onBlur: (e: ReactFocusEvent<HTMLButtonElement>) => {
      latestRef.current.onHandleBlur?.(
        e.currentTarget.dataset.clipHandle as ClipHandle,
      );
    },
    onKeyUp: (e: ReactKeyboardEvent<HTMLButtonElement>) => {
      latestRef.current.onHandleKeyUp?.(
        e.currentTarget.dataset.clipHandle as ClipHandle,
        e,
      );
    },
  }));
  useEffect(
    () => () => {
      for (const stop of activePointersRef.current.values()) stop();
      activePointersRef.current.clear();
    },
    [],
  );
  return dispatch;
}

type RenderHandlesProps = Omit<
  ClipEdgeHandlesProps,
  | "onHandlePointerDown"
  | "onHandlePointerMove"
  | "onHandlePointerUp"
  | "onHandlePointerCancel"
  | "onHandleFocus"
  | "onHandleBlur"
  | "onHandleKeyDown"
  | "onHandleKeyUp"
>;

function renderFadeHandles(
  props: RenderHandlesProps,
  dispatch: ReturnType<typeof useClipEdgeDispatch>,
  fadeTip: ReturnType<typeof handleTips>["fade"],
) {
  const {
    clipId,
    savedStart,
    savedEnd,
    fadeInOffsetSec,
    fadeOutOffsetSec,
    selected,
    showFadeIn,
    showFadeOut,
    fadeInZero,
    fadeOutZero,
    fadeInMs,
    fadeOutMs,
    fadeInPx,
    fadeOutPx,
    fadeDragEdge,
    bumpedHandle,
  } = props;
  const {
    onKeyDown: handleKeyDown,
    onPointerDown: handlePointerDown,
    onFocus: handleFocus,
    onBlur: handleBlur,
    onKeyUp: handleKeyUp,
  } = dispatch;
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
    </>
  );
}

function renderTrimHandles(
  props: RenderHandlesProps,
  dispatch: ReturnType<typeof useClipEdgeDispatch>,
  trimInTip: ReturnType<typeof handleTips>["trimIn"],
  trimOutTip: ReturnType<typeof handleTips>["trimOut"],
) {
  if (!props.showTrimHandles) return null;
  const {
    clipId,
    savedStart,
    savedEnd,
    selected,
    bumpedHandle,
    trimHintShown,
    trimHint,
    blockRef,
  } = props;
  const {
    onKeyDown: handleKeyDown,
    onPointerDown: handlePointerDown,
    onFocus: handleFocus,
    onBlur: handleBlur,
    onKeyUp: handleKeyUp,
  } = dispatch;
  return (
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
        {...trimOutTip}
      />
    </>
  );
}

function renderClipEdgeHandlesView(
  props: RenderHandlesProps,
  dispatch: ReturnType<typeof useClipEdgeDispatch>,
) {
  const {
    fade: fadeTip,
    trimIn: trimInTip,
    trimOut: trimOutTip,
  } = handleTips();
  return (
    <>
      {renderFadeHandles(props, dispatch, fadeTip)}
      {renderTrimHandles(props, dispatch, trimInTip, trimOutTip)}
    </>
  );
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

  const fadeDragEdge = edgeHandles.fadePreview?.edge ?? null;
  const dispatch = useClipEdgeDispatch({
    fadeDragEdge,
    trimDragging: edgeHandles.trimPreview !== null,
    onHandlePointerDown: edgeHandles.onPointerDown,
    onHandlePointerMove: edgeHandles.onPointerMove,
    onHandlePointerUp: edgeHandles.onPointerUp,
    onHandlePointerCancel: edgeHandles.onPointerCancel,
    onHandleFocus: edgeHandles.onFocus,
    onHandleBlur: edgeHandles.onBlur,
    onHandleKeyDown: edgeHandles.onKeyDown,
    onHandleKeyUp: edgeHandles.onKeyUp,
  });

  return renderClipEdgeHandlesView(
    {
      ...handleProps,
      bumpedHandle:
        handleProps.bumpedHandle === "clip" ? "clip" : edgeHandles.bumped,
      fadeDragEdge,
      trimDragging: edgeHandles.trimPreview !== null,
    },
    dispatch,
  );
}

export const ClipEdgeHandles = memo(function ClipEdgeHandles(
  props: ClipEdgeHandlesProps,
) {
  const dispatch = useClipEdgeDispatch(props);
  return renderClipEdgeHandlesView(props, dispatch);
});
