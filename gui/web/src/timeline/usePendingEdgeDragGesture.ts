import { type MutableRefObject, useEffect, useRef, useState } from "react";
import { isHandleDrag } from "../edit/dragThreshold";
import { listenForDragInterrupt } from "../hooks/useInterruptCancel";
import {
  useWaveformSnapTicks,
  type WaveformSnapTickResource,
} from "../hooks/useWaveformSnapTicks";
import { canRetimePendingEdit } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { PendingEditView } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { pendingRetimeRefusal } from "../utils/pendingEditLabels";
import { clipsForOriginTrack } from "../utils/timebase";
import {
  type PendingDragEdge,
  type PendingEdgePlacement,
  pendingEdgePlacement,
  pendingEdgePreview,
} from "./pendingEdgeDrag";
import { snapActive } from "./snapOverlay";

export type DragCapture = {
  pointerId: number;
  projectPath: string;
  projectEpoch: number;
  editId: string;
  trackId: string;
  sourceStart: number;
  sourceEnd: number;
  edge: PendingDragEdge;
  originX: number;
  snap: boolean;
  placement: NonNullable<ReturnType<typeof pendingEdgePlacement>>;
  controller: AbortController;
  watch: AbortController;
};

export type Gesture =
  | { kind: "idle" }
  | ({ kind: "dragging"; sourceDeltaSec: number } & DragCapture)
  | ({
      kind: "settling";
      sourceDeltaSec: number;
      preview: NonNullable<ReturnType<typeof pendingEdgePreview>>;
    } & DragCapture);

export const IDLE: Gesture = { kind: "idle" };

export interface UsePendingEdgeDragGestureOptions {
  edit: PendingEditView;
  projectPath: string;
  projectEpoch: number;
  zoomPxPerSec: number;
  selected: boolean;
  canAdjust: boolean;
  startPlacement: PendingEdgePlacement | null;
  endPlacement: PendingEdgePlacement | null;
  onSelect: (id: string) => void;
  onCommitSpan: (
    projectPath: string,
    projectEpoch: number,
    editId: string,
    expectedSourceStart: number,
    expectedSourceEnd: number,
    sourceStart: number,
    sourceEnd: number,
  ) => Promise<void> | void;
}

const EMPTY_TICKS: number[] = [];

export type PendingEdgeDragEffectsProps = {
  gesture: Gesture;
  editId: string;
  trackId: string;
  projectPath: string;
  projectEpoch: number;
  selected: boolean;
  canAdjust: boolean;
  currentGesture: MutableRefObject<Gesture>;
  commitPendingRef: MutableRefObject<AbortController | null>;
  snapRef: MutableRefObject<WaveformSnapTickResource | null>;
  freshProjectAndEdit: (capture: DragCapture) => boolean;
  cancelGesture: () => void;
  onAbortFromStore: () => void;
  onTicksChange: (ticks: number[]) => void;
};

/** Active-only gesture observers and snap-tick resource, mounted while dragging. */
export function PendingEdgeDragActiveEffects({
  gesture,
  trackId,
  projectPath,
  projectEpoch,
  selected,
  canAdjust,
  currentGesture,
  commitPendingRef,
  snapRef,
  freshProjectAndEdit,
  cancelGesture,
  onAbortFromStore,
  onTicksChange,
}: PendingEdgeDragEffectsProps) {
  const wasSelected = useRef(selected);
  const latestRef = useRef({
    freshProjectAndEdit,
    cancelGesture,
    onAbortFromStore,
  });
  latestRef.current = { freshProjectAndEdit, cancelGesture, onAbortFromStore };
  const dragging = gesture.kind !== "idle";
  const sourceFocus = dragging
    ? (gesture.edge === "start" ? gesture.sourceStart : gesture.sourceEnd) +
      gesture.sourceDeltaSec
    : null;
  const snapResource = useWaveformSnapTicks(
    dragging ? gesture.projectPath : projectPath,
    dragging ? gesture.trackId : trackId,
    sourceFocus,
    dragging && canAdjust && gesture.snap,
  );
  snapRef.current = snapResource;

  useEffect(() => {
    onTicksChange(snapResource.ticks);
  }, [onTicksChange, snapResource.ticks]);

  useEffect(() => {
    if (gesture.kind === "idle") return;
    return useDawStore.subscribe((state) => {
      const active = currentGesture.current;
      if (
        active.kind !== "idle" &&
        (state.projectPath !== active.projectPath ||
          state.projectEpoch !== active.projectEpoch ||
          !latestRef.current.freshProjectAndEdit(active))
      ) {
        active.watch.abort();
        active.controller.abort();
        currentGesture.current = IDLE;
        commitPendingRef.current = null;
        latestRef.current.onAbortFromStore();
      }
    });
  }, [commitPendingRef, currentGesture, gesture.kind]);

  useEffect(() => {
    if (
      gesture.kind !== "idle" &&
      (gesture.projectPath !== projectPath ||
        gesture.projectEpoch !== projectEpoch)
    ) {
      latestRef.current.cancelGesture();
    }
  }, [gesture, projectEpoch, projectPath]);

  useEffect(() => {
    if (wasSelected.current && !selected && gesture.kind !== "idle") {
      latestRef.current.cancelGesture();
    }
    wasSelected.current = selected;
  }, [gesture.kind, selected]);

  useEffect(
    () => () => {
      if (currentGesture.current.kind !== "idle") {
        currentGesture.current.watch.abort();
        currentGesture.current.controller.abort();
      }
      currentGesture.current = IDLE;
      snapRef.current = null;
    },
    [currentGesture, snapRef],
  );

  return null;
}

type PendingDragView = { gesture: Gesture; ticks: number[] };

const IDLE_VIEW: PendingDragView = { gesture: IDLE, ticks: EMPTY_TICKS };

type PendingDragState = {
  opts: UsePendingEdgeDragGestureOptions;
  currentGesture: MutableRefObject<Gesture>;
  commitPendingRef: MutableRefObject<AbortController | null>;
  inFlightOwnerRef: MutableRefObject<AbortController | null>;
  snapRef: MutableRefObject<WaveformSnapTickResource | null>;
  setView: React.Dispatch<React.SetStateAction<PendingDragView>>;
  engine: ReturnType<typeof createPendingEdgeEngine> | null;
};

function freshPendingEditAndPlacement(
  state: PendingDragState,
  capture: DragCapture,
): boolean {
  const store = useDawStore.getState();
  const current = store.project?.pending_edits.find(
    (pending) => pending.id === capture.editId,
  );
  const currentPlacement =
    current &&
    current.source_start != null &&
    current.source_end != null &&
    !current.exact_range
      ? pendingEdgePlacement(
          clipsForOriginTrack(
            store.project?.clips.tracks ?? {},
            capture.trackId,
          ),
          capture.edge === "start" ? current.source_start : current.source_end,
          capture.edge === "start"
            ? (current.source_start_timeline ?? Number.NaN)
            : (current.source_end_timeline ?? Number.NaN),
        )
      : null;
  const samePlacement =
    currentPlacement?.kind === capture.placement.kind &&
    (currentPlacement.kind === "identity" ||
      (capture.placement.kind === "clip" &&
        currentPlacement.clip.id === capture.placement.clip.id &&
        currentPlacement.clip.source_id === capture.placement.clip.source_id &&
        currentPlacement.clip.source_start ===
          capture.placement.clip.source_start &&
        currentPlacement.clip.source_end ===
          capture.placement.clip.source_end &&
        currentPlacement.clip.timeline_start ===
          capture.placement.clip.timeline_start &&
        currentPlacement.clip.timeline_end ===
          capture.placement.clip.timeline_end));
  const active = state.currentGesture.current;
  const boundsMatch =
    current !== undefined &&
    ((current.source_start === capture.sourceStart &&
      current.source_end === capture.sourceEnd) ||
      (active.kind === "settling" &&
        active.controller === capture.controller &&
        current.source_start === active.preview.sourceStart &&
        current.source_end === active.preview.sourceEnd));
  return (
    store.projectPath === capture.projectPath &&
    store.projectEpoch === capture.projectEpoch &&
    canRetimePendingEdit(
      store.projectPath,
      store.shareCapabilities,
      store.shareAuthor,
      current?.author,
      store.frozenReview,
    ) &&
    boundsMatch &&
    current.track_id === capture.trackId &&
    samePlacement
  );
}

async function commitSettlingSpan(
  state: PendingDragState,
  active: Extract<Gesture, { kind: "dragging" }>,
  settling: Extract<Gesture, { kind: "settling" }>,
  preview: NonNullable<ReturnType<typeof pendingEdgePreview>>,
  sourceDeltaSec: number,
  snap: boolean,
  gestureIsCurrent: (capture: DragCapture) => boolean,
  cancelGesture: () => void,
) {
  const { zoomPxPerSec, onCommitSpan } = state.opts;
  let resolvingSnapTicks = true;
  let sent = false;
  try {
    const focusSec =
      active.edge === "start" ? preview.sourceStart : preview.sourceEnd;
    const resolvedTicks =
      snap && state.snapRef.current
        ? await state.snapRef.current.resolveTicks(
            focusSec,
            active.controller.signal,
          )
        : [];
    if (
      !gestureIsCurrent(active) ||
      !freshPendingEditAndPlacement(state, active)
    ) {
      return;
    }
    const resolvedPreview = pendingEdgePreview({
      edge: active.edge,
      sourceStart: active.sourceStart,
      sourceEnd: active.sourceEnd,
      sourceDeltaSec,
      placement: active.placement,
      ticks: resolvedTicks,
      zoomPxPerSec,
    });
    if (
      !resolvedPreview ||
      (resolvedPreview.sourceStart === active.sourceStart &&
        resolvedPreview.sourceEnd === active.sourceEnd)
    ) {
      cancelGesture();
      return;
    }
    const committedGesture: Gesture = {
      ...settling,
      preview: resolvedPreview,
    };
    state.currentGesture.current = committedGesture;
    state.setView((prev) => ({ ...prev, gesture: committedGesture }));
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => resolve()),
    );
    if (
      !gestureIsCurrent(active) ||
      !freshPendingEditAndPlacement(state, active)
    ) {
      return;
    }
    resolvingSnapTicks = false;
    sent = true;
    await onCommitSpan(
      active.projectPath,
      active.projectEpoch,
      active.editId,
      active.sourceStart,
      active.sourceEnd,
      resolvedPreview.sourceStart,
      resolvedPreview.sourceEnd,
    );
  } catch (error) {
    const live = useDawStore.getState();
    let message: string | null = null;
    if (sent) {
      if (
        live.projectPath === active.projectPath &&
        live.projectEpoch === active.projectEpoch
      ) {
        message = pendingRetimeRefusal(error, active.edge);
      }
    } else if (
      !active.controller.signal.aborted &&
      gestureIsCurrent(active) &&
      freshPendingEditAndPlacement(state, active)
    ) {
      message = resolvingSnapTicks
        ? "Nearby waveform snap points could not be loaded. Try again."
        : errorMessage(error);
    }
    if (message !== null) {
      live.announceStatus(message, { tone: "error" });
    }
  } finally {
    if (state.commitPendingRef.current === active.controller)
      state.commitPendingRef.current = null;
    if (state.inFlightOwnerRef.current === active.controller) {
      state.inFlightOwnerRef.current = null;
      const live = useDawStore.getState();
      if (live.pendingRetimeInFlight === active.editId)
        live.setPendingRetimeInFlight(null);
    }
    const current = state.currentGesture.current;
    if (
      current.kind === "settling" &&
      current.controller === active.controller
    ) {
      state.currentGesture.current = IDLE;
      state.setView(IDLE_VIEW);
    }
  }
}

function createPendingEdgeFinish(
  state: PendingDragState,
  cancelGesture: () => void,
) {
  const gestureIsCurrent = (capture: DragCapture) => {
    const active = state.currentGesture.current;
    return (
      active.kind === "settling" &&
      active.controller === capture.controller &&
      !capture.controller.signal.aborted &&
      useDawStore.getState().projectPath === capture.projectPath &&
      useDawStore.getState().projectEpoch === capture.projectEpoch
    );
  };
  return async (pointerId: number, clientX: number, altKey: boolean) => {
    const active = state.currentGesture.current;
    if (active.kind !== "dragging" || active.pointerId !== pointerId) {
      return;
    }
    const { edit, zoomPxPerSec } = state.opts;
    active.watch.abort();
    const sourceDeltaSec = (clientX - active.originX) / zoomPxPerSec;
    const snap = snapActive(useDawStore.getState().snapEnabled, altKey);
    const preview = pendingEdgePreview({
      edge: active.edge,
      sourceStart: active.sourceStart,
      sourceEnd: active.sourceEnd,
      sourceDeltaSec,
      placement: active.placement,
      ticks: [],
      zoomPxPerSec,
    });
    if (
      !preview ||
      !isHandleDrag(active.originX, clientX) ||
      (preview.sourceStart === active.sourceStart &&
        preview.sourceEnd === active.sourceEnd)
    ) {
      cancelGesture();
      return;
    }
    if (
      active.projectPath !== state.opts.projectPath ||
      active.projectEpoch !== useDawStore.getState().projectEpoch ||
      !freshPendingEditAndPlacement(state, active)
    ) {
      cancelGesture();
      return;
    }
    const settling: Gesture = {
      ...active,
      snap,
      kind: "settling",
      sourceDeltaSec,
      preview,
    };
    state.currentGesture.current = settling;
    state.setView((prev) => ({ ...prev, gesture: settling }));
    state.commitPendingRef.current = active.controller;
    state.inFlightOwnerRef.current = active.controller;
    // The Action bar's Cut and Keep read this: they must not decide the bounds being replaced.
    useDawStore.getState().setPendingRetimeInFlight(edit.id);
    await commitSettlingSpan(
      state,
      active,
      settling,
      preview,
      sourceDeltaSec,
      snap,
      gestureIsCurrent,
      cancelGesture,
    );
  };
}

function sameTicks(a: number[], b: number[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function createPendingEdgeEngine(state: PendingDragState) {
  const cancelGesture = () => {
    if (state.currentGesture.current.kind !== "idle") {
      state.currentGesture.current.watch.abort();
      state.currentGesture.current.controller.abort();
    }
    state.currentGesture.current = IDLE;
    state.setView(IDLE_VIEW);
  };
  const beginDrag = (
    edge: PendingDragEdge,
    pointerId: number,
    clientX: number,
    altKey: boolean,
  ): boolean => {
    const {
      edit,
      projectPath,
      canAdjust,
      startPlacement,
      endPlacement,
      onSelect,
    } = state.opts;
    const placement = edge === "start" ? startPlacement : endPlacement;
    if (
      !placement ||
      edit.exact_range ||
      edit.source_start == null ||
      edit.source_end == null ||
      !canAdjust ||
      state.commitPendingRef.current !== null ||
      state.currentGesture.current.kind !== "idle"
    ) {
      return false;
    }
    const next: Gesture = {
      kind: "dragging",
      pointerId,
      projectPath,
      projectEpoch: useDawStore.getState().projectEpoch,
      editId: edit.id,
      trackId: edit.track_id,
      sourceStart: edit.source_start,
      sourceEnd: edit.source_end,
      edge,
      originX: clientX,
      snap: snapActive(useDawStore.getState().snapEnabled, altKey),
      placement,
      controller: new AbortController(),
      watch: new AbortController(),
      sourceDeltaSec: 0,
    };
    state.currentGesture.current = next;
    state.setView((prev) => ({ ...prev, gesture: next }));
    listenForDragInterrupt(() => {
      const held = state.currentGesture.current;
      if (held.kind === "dragging" && held.controller === next.controller)
        cancelGesture();
    }, next.watch.signal);
    onSelect(edit.id);
    return true;
  };
  const moveDrag = (pointerId: number, clientX: number, altKey: boolean) => {
    const active = state.currentGesture.current;
    if (active.kind !== "dragging" || active.pointerId !== pointerId) {
      return;
    }
    const next = {
      ...active,
      sourceDeltaSec: (clientX - active.originX) / state.opts.zoomPxPerSec,
      snap: snapActive(useDawStore.getState().snapEnabled, altKey),
    };
    state.currentGesture.current = next;
    state.setView((prev) => ({ ...prev, gesture: next }));
  };
  return {
    cancelGesture,
    beginDrag,
    moveDrag,
    finishDrag: createPendingEdgeFinish(state, cancelGesture),
    freshProjectAndEdit: (capture: DragCapture) =>
      freshPendingEditAndPlacement(state, capture),
    onAbortFromStore: () => state.setView(IDLE_VIEW),
    onTicksChange: (ticks: number[]) =>
      state.setView((prev) =>
        sameTicks(prev.ticks, ticks) ? prev : { ...prev, ticks },
      ),
  };
}

/**
 * Edge-drag gesture state machine and snap/commit lifecycle for a pending edit region.
 */
export function usePendingEdgeDragGesture(
  options: UsePendingEdgeDragGestureOptions,
) {
  const { edit, projectPath, projectEpoch, zoomPxPerSec, selected, canAdjust } =
    options;
  const [view, setView] = useState<PendingDragView>(IDLE_VIEW);
  const currentGesture = useRef<Gesture>(IDLE);
  const stateRef = useRef<PendingDragState | null>(null);
  if (stateRef.current === null) {
    stateRef.current = {
      opts: options,
      currentGesture,
      commitPendingRef: { current: null },
      inFlightOwnerRef: { current: null },
      snapRef: { current: null },
      setView,
      engine: null,
    };
  } else {
    stateRef.current.opts = options;
    stateRef.current.setView = setView;
  }

  const [{ beginDrag, moveDrag, finishDrag, cancelGesture }] = useState(() => {
    const ensure = () => {
      const s = stateRef.current!;
      return (s.engine ??= createPendingEdgeEngine(s));
    };
    return {
      beginDrag: (
        edge: PendingDragEdge,
        pointerId: number,
        clientX: number,
        altKey: boolean,
      ) => ensure().beginDrag(edge, pointerId, clientX, altKey),
      moveDrag: (pointerId: number, clientX: number, altKey: boolean) =>
        stateRef.current?.engine?.moveDrag(pointerId, clientX, altKey),
      finishDrag: (pointerId: number, clientX: number, altKey: boolean) =>
        stateRef.current?.engine?.finishDrag(pointerId, clientX, altKey),
      cancelGesture: () => stateRef.current?.engine?.cancelGesture(),
    };
  });

  const { gesture, ticks } = view;
  const dragging = gesture.kind !== "idle";
  const livePreview =
    dragging && gesture.editId === edit.id
      ? gesture.kind === "settling"
        ? gesture.preview
        : pendingEdgePreview({
            edge: gesture.edge,
            sourceStart: gesture.sourceStart,
            sourceEnd: gesture.sourceEnd,
            sourceDeltaSec: gesture.sourceDeltaSec,
            placement: gesture.placement,
            ticks: gesture.snap ? ticks : [],
            zoomPxPerSec,
          })
      : null;

  const activeEngine = dragging ? stateRef.current.engine : null;

  return {
    currentGesture,
    gesture,
    dragging,
    livePreview,
    cancelGesture,
    beginDrag,
    moveDrag,
    finishDrag,
    activeEffectsProps:
      dragging && activeEngine
        ? ({
            gesture,
            editId: edit.id,
            trackId: edit.track_id,
            projectPath,
            projectEpoch,
            selected,
            canAdjust,
            currentGesture,
            commitPendingRef: stateRef.current.commitPendingRef,
            snapRef: stateRef.current.snapRef,
            freshProjectAndEdit: activeEngine.freshProjectAndEdit,
            cancelGesture: activeEngine.cancelGesture,
            onAbortFromStore: activeEngine.onAbortFromStore,
            onTicksChange: activeEngine.onTicksChange,
          } satisfies PendingEdgeDragEffectsProps)
        : null,
  };
}
