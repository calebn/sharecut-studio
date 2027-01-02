import {
  type MutableRefObject,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { runPointerCommand } from "../commands/pointer";
import {
  type ClipMovePointerInfo,
  type ClipSelectMods,
  waveformTicksToTimeline,
} from "../edit/clipMove";
import { MOVE_THRESHOLD_PX } from "../hooks/gestureConstants";
import { listenForDragInterrupt } from "../hooks/useInterruptCancel";
import { useDawStore } from "../state/dawStore";
import type { ClipRow } from "../types/project";
import { toastCopy } from "../utils/toastCatalog";
import type { ClipHitHandlers } from "./ClipBlockView";
import type { HitRouter } from "./hitRoutingTypes";
import { HIT_KINDS } from "./inputContract";
import { laneTravel } from "./lanePointer";
import type { RangeGesture } from "./useRangeGesture";
import { isSplitModifier } from "./useSplitAtPointer";

export type BodyDrag = {
  clip: ClipRow;
  projectPath: string;
  projectEpoch: number;
  target: HTMLElement;
  stopListening: () => void;
  rangeCandidate: boolean;
  pointerId: number;
  originX: number;
  /** Seconds the pointer moved over the lanes since the press. */
  travel: ReturnType<typeof laneTravel>;
  originY: number;
  started: boolean;
  mods: ClipSelectMods;
  wasSelected: boolean;
};

export type LatestBodyProps = {
  clip: ClipRow;
  selected: boolean;
  canMove: boolean;
  interactive: boolean;
  editable: boolean;
  onSelect: (clipId: string) => void;
  onSelectClip?: (clipId: string, mods: ClipSelectMods) => void;
  onShowTrimCoach: () => void;
  onMovePreview?: (clipId: string, info: ClipMovePointerInfo) => boolean;
  onMoveCommit?: (clipId: string, info: ClipMovePointerInfo) => void;
  onMoveCancel?: (clipId: string) => void;
  onBodyStart?: (clipId: string) => boolean;
  onBodyEnd?: (clipId: string) => void;
  onRangeGesture?: RangeGesture;
  edgeActive: boolean;
};

export type ClipBodyState = {
  bodyDrag: BodyDrag | null;
  moved: boolean;
  pointerHandled: boolean;
  atLimit: boolean;
  ticks: number[];
  bodyProps: LatestBodyProps;
};

export function ClipBodyDragGuard({
  stateRef,
  zoomNowRef,
  zoomPxPerSec,
  useSharedZoom,
  ticks,
  canMove,
  cancelBodyDrag,
}: {
  stateRef: MutableRefObject<ClipBodyState>;
  zoomNowRef: MutableRefObject<{ zoomPxPerSec: number }>;
  zoomPxPerSec: number;
  useSharedZoom: boolean;
  ticks: number[];
  canMove: boolean;
  cancelBodyDrag: () => void;
}) {
  useLayoutEffect(() => () => cancelBodyDrag(), [cancelBodyDrag]);
  useLayoutEffect(() => {
    if (!useSharedZoom) zoomNowRef.current = { zoomPxPerSec };
    stateRef.current.ticks = ticks;
    const drag = stateRef.current.bodyDrag;
    if (!drag) return;
    const state = useDawStore.getState();
    const { clip } = stateRef.current.bodyProps;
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

export function createBodyDragControls({
  stateRef,
  routerRef,
  onBodyStartRaw,
  onBodyEndRaw,
  zoomNow,
  setBodyBumped,
  setBodyActive,
}: {
  stateRef: MutableRefObject<ClipBodyState | null>;
  routerRef: MutableRefObject<HitRouter | null>;
  onBodyStartRaw: MutableRefObject<LatestBodyProps["onBodyStart"]>;
  onBodyEndRaw: MutableRefObject<LatestBodyProps["onBodyEnd"]>;
  zoomNow: MutableRefObject<{ zoomPxPerSec: number }>;
  setBodyBumped: (next: boolean) => void;
  setBodyActive: (next: boolean) => void;
}) {
  const wrapBodyStart = (id: string) => {
    if (stateRef.current && onBodyStartRaw.current?.(id) === false)
      return false;
    setBodyActive(true);
    return true;
  };
  const wrapBodyEnd = (id: string) => {
    setBodyActive(false);
    onBodyEndRaw.current?.(id);
  };
  const markBodyLimit = (limited: boolean) => {
    const s = stateRef.current;
    if (!s || limited === s.atLimit) return;
    s.atLimit = limited;
    setBodyBumped(limited);
    if (limited)
      useDawStore
        .getState()
        .announceStatus(
          toastCopy("timeline.targetAtLimit", HIT_KINDS.clip.label),
        );
  };
  const cancelBodyDrag = () => {
    const s = stateRef.current;
    const drag = s?.bodyDrag;
    if (!s || !drag) return;
    s.bodyDrag = null;
    setBodyActive(false);
    markBodyLimit(false);
    drag.stopListening();
    if (drag.target.hasPointerCapture?.(drag.pointerId))
      drag.target.releasePointerCapture(drag.pointerId);
    routerRef.current?.disarm(drag.target);
    const p = s.bodyProps;
    if (drag.rangeCandidate) {
      if (drag.started)
        p.onRangeGesture?.(
          "cancel",
          { clientX: drag.originX, clientY: drag.originY },
          drag,
        );
    } else p.onMoveCancel?.(drag.clip.id);
    p.onBodyEnd?.(drag.clip.id);
  };
  const safeRef = stateRef as MutableRefObject<ClipBodyState>;
  return {
    cancelBodyDrag,
    wrapBodyStart,
    wrapBodyEnd,
    hitHandlers: buildClipHitHandlers({
      stateRef: safeRef,
      zoomNow,
      cancelBodyDrag,
      markBodyLimit,
    }),
  };
}

export function useClipBodyController(opts: {
  router: HitRouter | null;
  zoomPxPerSec: number;
  sharedZoomNow?: MutableRefObject<{ zoomPxPerSec: number }>;
  ticks: number[];
  bodyProps: LatestBodyProps;
}) {
  const { router, zoomPxPerSec, sharedZoomNow, ticks, bodyProps } = opts;
  const [bodyBumped, setBodyBumped] = useState(false);
  const [bodyActive, setBodyActive] = useState(false);
  const routerRef = useRef(router);
  routerRef.current = router;
  const onBodyStartRaw = useRef(bodyProps.onBodyStart);
  onBodyStartRaw.current = bodyProps.onBodyStart;
  const onBodyEndRaw = useRef(bodyProps.onBodyEnd);
  onBodyEndRaw.current = bodyProps.onBodyEnd;
  const stateRef = useRef<ClipBodyState | null>(null);
  const localZoomRef = useRef<{ zoomPxPerSec: number } | null>(null);
  if (localZoomRef.current === null && !sharedZoomNow) {
    localZoomRef.current = { zoomPxPerSec };
  }
  const zoomNow =
    sharedZoomNow ??
    (localZoomRef as MutableRefObject<{ zoomPxPerSec: number }>);
  const controlsRef = useRef<ReturnType<typeof createBodyDragControls> | null>(
    null,
  );
  const [{ hitHandlers, cancelBodyDrag, wrapBodyStart, wrapBodyEnd }] =
    useState(() => {
      const ensureControls = () =>
        (controlsRef.current ??= createBodyDragControls({
          stateRef,
          routerRef,
          onBodyStartRaw,
          onBodyEndRaw,
          zoomNow,
          setBodyBumped,
          setBodyActive,
        }));
      return {
        cancelBodyDrag: () => controlsRef.current?.cancelBodyDrag(),
        wrapBodyStart: (id: string) =>
          controlsRef.current ? controlsRef.current.wrapBodyStart(id) : true,
        wrapBodyEnd: (id: string) => controlsRef.current?.wrapBodyEnd(id),
        hitHandlers: {
          onPointerDown: (e) => ensureControls().hitHandlers.onPointerDown?.(e),
          onClick: (e) => {
            if (stateRef.current) {
              clipBodyClick(stateRef as MutableRefObject<ClipBodyState>, e);
            }
          },
          onDoubleClick: ON_CLIP_DOUBLE_CLICK,
        } satisfies ClipHitHandlers,
      };
    });
  const latestProps: LatestBodyProps = {
    ...bodyProps,
    onBodyStart: wrapBodyStart,
    onBodyEnd: wrapBodyEnd,
  };
  if (stateRef.current === null) {
    stateRef.current = {
      bodyDrag: null,
      moved: false,
      pointerHandled: false,
      atLimit: false,
      ticks,
      bodyProps: latestProps,
    };
  } else {
    stateRef.current.bodyProps = latestProps;
    stateRef.current.ticks = ticks;
  }
  return {
    bodyBumped,
    bodyActive,
    zoomNow,
    safeStateRef: stateRef as MutableRefObject<ClipBodyState>,
    hitHandlers,
    cancelBodyDrag,
  };
}

export const ON_CLIP_DOUBLE_CLICK: ClipHitHandlers["onDoubleClick"] = (e) => {
  e.stopPropagation();
  runPointerCommand("edit.inspect", { open: true });
};

export function clipBodyClick(
  stateRef: MutableRefObject<ClipBodyState>,
  e: ReactMouseEvent<HTMLButtonElement>,
) {
  e.stopPropagation();
  e.currentTarget.focus({ preventScroll: true });
  const s = stateRef.current;
  if (s.moved) {
    s.moved = false;
    s.pointerHandled = false;
    return;
  }
  if (!s.pointerHandled) {
    const p = s.bodyProps;
    p.onSelectClip?.(p.clip.id, {
      shift: e.shiftKey,
      mod: e.metaKey || e.ctrlKey,
    });
  }
  s.pointerHandled = false;
}

function createBodyPointerMove(
  stateRef: MutableRefObject<ClipBodyState>,
  markBodyLimit: (limited: boolean) => void,
) {
  return (e: PointerEvent) => {
    const s = stateRef.current;
    const d = s.bodyDrag;
    if (!d || d.pointerId !== e.pointerId) return;
    const p = s.bodyProps;
    const dist = Math.hypot(e.clientX - d.originX, e.clientY - d.originY);
    if (!d.started) {
      if (dist < MOVE_THRESHOLD_PX) return;
      d.started = true;
      s.moved = true;
      if (d.rangeCandidate)
        p.onRangeGesture?.(
          "start",
          { clientX: d.originX, clientY: d.originY },
          d,
        );
    }
    if (d.rangeCandidate) {
      p.onRangeGesture?.("move", e as unknown as ReactPointerEvent, d);
      return;
    }
    const deltaSec = d.travel(e.clientX);
    const held = p.onMovePreview?.(p.clip.id, {
      deltaSec,
      clientX: e.clientX,
      clientY: e.clientY,
      extraTicks: waveformTicksToTimeline(p.clip, s.ticks),
      altKey: e.altKey,
    });
    markBodyLimit(held ?? p.clip.timeline_start + deltaSec < 0);
  };
}

function finishClipBodyDrag(
  stateRef: MutableRefObject<ClipBodyState>,
  cancelBodyDrag: () => void,
  markBodyLimit: (limited: boolean) => void,
  e: PointerEvent,
  cancelled: boolean,
) {
  const s = stateRef.current;
  const d = s.bodyDrag;
  if (!d || d.pointerId !== e.pointerId) return;
  if (cancelled) {
    cancelBodyDrag();
    return;
  }
  const p = s.bodyProps;
  s.bodyDrag = null;
  markBodyLimit(false);
  d.stopListening();
  p.onBodyEnd?.(d.clip.id);
  if (d.rangeCandidate) {
    (e.currentTarget as HTMLElement | null)?.releasePointerCapture?.(
      e.pointerId,
    );
    if (d.started)
      p.onRangeGesture?.("end", e as unknown as ReactPointerEvent, d);
    else p.onSelectClip?.(p.clip.id, d.mods);
    return;
  }
  try {
    (e.currentTarget as HTMLElement | null)?.releasePointerCapture(e.pointerId);
  } catch {
    // already released
  }
  if (!d.started || useDawStore.getState().joinMutationInFlight) {
    p.onMoveCancel?.(d.clip.id);
    if (d.wasSelected && (d.mods.shift || d.mods.mod)) {
      p.onSelectClip?.(p.clip.id, d.mods);
    }
    return;
  }
  p.onMoveCommit?.(d.clip.id, {
    deltaSec: d.travel(e.clientX),
    clientX: e.clientX,
    clientY: e.clientY,
    extraTicks: waveformTicksToTimeline(p.clip, s.ticks),
    altKey: e.altKey,
  });
}

const OWNED_BODY_KEYS = new Set([
  "Escape",
  "ArrowLeft",
  "ArrowRight",
  "ArrowUp",
  "ArrowDown",
  "Home",
  "End",
  "Enter",
  " ",
]);

function attachBodyDragListeners(
  target: HTMLElement,
  cancelBodyDrag: () => void,
  onMove: (e: PointerEvent) => void,
  onUp: (e: PointerEvent) => void,
  onCancel: (e: PointerEvent) => void,
) {
  const onOwnedKey = (event: KeyboardEvent) => {
    if (!OWNED_BODY_KEYS.has(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Escape") cancelBodyDrag();
  };
  document.addEventListener("keydown", onOwnedKey, true);
  target.addEventListener("pointermove", onMove);
  target.addEventListener("pointerup", onUp);
  target.addEventListener("pointercancel", onCancel);
  target.addEventListener("lostpointercapture", onCancel);
  target.addEventListener("blur", cancelBodyDrag);
  const interrupts = new AbortController();
  listenForDragInterrupt(cancelBodyDrag, interrupts.signal);
  return () => {
    document.removeEventListener("keydown", onOwnedKey, true);
    target.removeEventListener("pointermove", onMove);
    target.removeEventListener("pointerup", onUp);
    target.removeEventListener("pointercancel", onCancel);
    target.removeEventListener("lostpointercapture", onCancel);
    target.removeEventListener("blur", cancelBodyDrag);
    interrupts.abort();
  };
}

export function buildClipHitHandlers(opts: {
  stateRef: MutableRefObject<ClipBodyState>;
  zoomNow: MutableRefObject<{ zoomPxPerSec: number }>;
  cancelBodyDrag: () => void;
  markBodyLimit: (limited: boolean) => void;
}): ClipHitHandlers {
  const { stateRef, zoomNow, cancelBodyDrag, markBodyLimit } = opts;
  const onMove = createBodyPointerMove(stateRef, markBodyLimit);
  const onUp = (e: PointerEvent) =>
    finishClipBodyDrag(stateRef, cancelBodyDrag, markBodyLimit, e, false);
  const onCancel = (e: PointerEvent) =>
    finishClipBodyDrag(stateRef, cancelBodyDrag, markBodyLimit, e, true);

  const onPointerDown = (e: ReactPointerEvent) => {
    const s = stateRef.current;
    const p = s.bodyProps;
    if (
      s.bodyDrag ||
      isSplitModifier(e) ||
      !p.interactive ||
      p.edgeActive ||
      (e.pointerType === "mouse" && e.button !== 0)
    ) {
      return;
    }
    e.stopPropagation();
    s.pointerHandled = true;
    const mods: ClipSelectMods = {
      shift: e.shiftKey,
      mod: e.metaKey || e.ctrlKey,
    };
    const wasSelected = p.selected;
    const rangeCandidate = e.shiftKey && Boolean(p.onRangeGesture);
    const ownsGesture =
      (p.canMove || rangeCandidate) &&
      !useDawStore.getState().joinMutationInFlight;
    if (ownsGesture && p.onBodyStart?.(p.clip.id) === false) return;
    if (!rangeCandidate) {
      if (wasSelected) p.onSelect(p.clip.id);
      else {
        p.onSelectClip?.(p.clip.id, mods);
        if (p.editable) p.onShowTrimCoach();
      }
    }
    if (
      (!p.canMove && !rangeCandidate) ||
      useDawStore.getState().joinMutationInFlight
    )
      return;
    e.preventDefault();
    const target = e.currentTarget as HTMLElement;
    try {
      target.setPointerCapture(e.pointerId);
    } catch {
      // optional
    }
    s.moved = false;
    s.bodyDrag = {
      clip: p.clip,
      projectPath: useDawStore.getState().projectPath,
      projectEpoch: useDawStore.getState().projectEpoch,
      target,
      stopListening: attachBodyDragListeners(
        target,
        cancelBodyDrag,
        onMove,
        onUp,
        onCancel,
      ),
      rangeCandidate,
      pointerId: e.pointerId,
      originX: e.clientX,
      travel: laneTravel(target, e.clientX, zoomNow),
      originY: e.clientY,
      started: false,
      mods,
      wasSelected,
    };
  };

  return {
    onPointerDown,
    onClick: (e) => clipBodyClick(stateRef, e),
    onDoubleClick: ON_CLIP_DOUBLE_CLICK,
  };
}
