import type {
  MutableRefObject,
  PointerEvent as ReactPointerEvent,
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
import type { ClipHitHandlers } from "./ClipBlockView";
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

export function buildClipHitHandlers(opts: {
  bodyRef: MutableRefObject<BodyDrag | null>;
  zoomNow: MutableRefObject<{ zoomPxPerSec: number }>;
  bodyMovedRef: MutableRefObject<boolean>;
  pointerHandledRef: MutableRefObject<boolean>;
  ticks: number[];
  ticksRef: MutableRefObject<number[]>;
  bodyProps: LatestBodyProps;
  latestBodyProps: MutableRefObject<LatestBodyProps>;
  cancelBodyDrag: () => void;
  markBodyLimit: (limited: boolean) => void;
}): ClipHitHandlers {
  const {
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
  } = opts;
  const extraTicks = () =>
    waveformTicksToTimeline(latestBodyProps.current.clip, ticksRef.current);

  const onPointerDown = (e: ReactPointerEvent) => {
    latestBodyProps.current = bodyProps;
    ticksRef.current = ticks;
    const p = bodyProps;
    if (
      bodyRef.current ||
      isSplitModifier(e) ||
      !p.interactive ||
      p.edgeActive ||
      (e.pointerType === "mouse" && e.button !== 0)
    ) {
      return;
    }
    e.stopPropagation();
    pointerHandledRef.current = true;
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
    try {
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    } catch {
      // optional
    }
    const target = e.currentTarget as HTMLElement;
    const onOwnedKey = (event: KeyboardEvent) => {
      if (
        ![
          "Escape",
          "ArrowLeft",
          "ArrowRight",
          "ArrowUp",
          "ArrowDown",
          "Home",
          "End",
          "Enter",
          " ",
        ].includes(event.key)
      )
        return;
      event.preventDefault();
      event.stopPropagation();
      if (event.key === "Escape") cancelBodyDrag();
    };
    document.addEventListener("keydown", onOwnedKey, true);
    const interrupts = new AbortController();
    listenForDragInterrupt(cancelBodyDrag, interrupts.signal);
    bodyMovedRef.current = false;
    bodyRef.current = {
      clip: p.clip,
      projectPath: useDawStore.getState().projectPath,
      projectEpoch: useDawStore.getState().projectEpoch,
      target,
      stopListening: () => {
        document.removeEventListener("keydown", onOwnedKey, true);
        interrupts.abort();
      },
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

  const onPointerMove = (e: ReactPointerEvent) => {
    const d = bodyRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    const p = latestBodyProps.current;
    const dist = Math.hypot(e.clientX - d.originX, e.clientY - d.originY);
    if (!d.started) {
      if (dist < MOVE_THRESHOLD_PX) return;
      d.started = true;
      bodyMovedRef.current = true;
      if (d.rangeCandidate)
        p.onRangeGesture?.(
          "start",
          { clientX: d.originX, clientY: d.originY },
          d,
        );
    }
    if (d.rangeCandidate) {
      p.onRangeGesture?.("move", e, d);
      return;
    }
    const deltaSec = d.travel(e.clientX);
    const held = p.onMovePreview?.(p.clip.id, {
      deltaSec,
      clientX: e.clientX,
      clientY: e.clientY,
      extraTicks: extraTicks(),
      altKey: e.altKey,
    });
    markBodyLimit(held ?? p.clip.timeline_start + deltaSec < 0);
  };

  const endBodyDrag = (e: ReactPointerEvent, cancelled: boolean) => {
    const d = bodyRef.current;
    if (!d || d.pointerId !== e.pointerId) return;
    if (cancelled) {
      cancelBodyDrag();
      return;
    }
    const p = latestBodyProps.current;
    bodyRef.current = null;
    markBodyLimit(false);
    d.stopListening();
    p.onBodyEnd?.(d.clip.id);
    if (d.rangeCandidate) {
      (e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId);
      if (d.started) p.onRangeGesture?.("end", e, d);
      else p.onSelectClip?.(p.clip.id, d.mods);
      return;
    }
    try {
      (e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId);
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
    p.onMoveCommit?.(p.clip.id, {
      deltaSec: d.travel(e.clientX),
      clientX: e.clientX,
      clientY: e.clientY,
      extraTicks: extraTicks(),
      altKey: e.altKey,
    });
  };

  return {
    onPointerDown,
    onPointerMove,
    onPointerUp: (e) => endBodyDrag(e, false),
    onPointerCancel: (e) => endBodyDrag(e, true),
    onLostPointerCapture: (e) => endBodyDrag(e, true),
    onBlur: cancelBodyDrag,
    onClick: (e) => {
      e.stopPropagation();
      e.currentTarget.focus({ preventScroll: true });
      if (bodyMovedRef.current) {
        bodyMovedRef.current = false;
        pointerHandledRef.current = false;
        return;
      }
      const p = bodyProps;
      if (!pointerHandledRef.current) {
        p.onSelectClip?.(p.clip.id, {
          shift: e.shiftKey,
          mod: e.metaKey || e.ctrlKey,
        });
      }
      pointerHandledRef.current = false;
    },
    onDoubleClick: (e) => {
      e.stopPropagation();
      runPointerCommand("edit.inspect", { open: true });
    },
  };
}
