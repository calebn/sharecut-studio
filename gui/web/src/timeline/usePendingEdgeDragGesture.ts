import { useEffect, useRef, useState } from "react";
import { isHandleDrag } from "../edit/dragThreshold";
import { listenForDragInterrupt } from "../hooks/useInterruptCancel";
import { useWaveformSnapTicks } from "../hooks/useWaveformSnapTicks";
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

/**
 * Edge-drag gesture state machine and snap/commit lifecycle for a pending edit region.
 */
export function usePendingEdgeDragGesture({
  edit,
  projectPath,
  zoomPxPerSec,
  selected,
  canAdjust,
  startPlacement,
  endPlacement,
  onSelect,
  onCommitSpan,
}: UsePendingEdgeDragGestureOptions) {
  const currentGesture = useRef<Gesture>(IDLE);
  // Which save owns each guard (its controller): an earlier save that is aborted, then finishes
  // after a newer drag has started, must not release the newer save's guards.
  const commitPendingRef = useRef<AbortController | null>(null);
  const inFlightOwnerRef = useRef<AbortController | null>(null);
  const wasSelected = useRef(selected);
  const [gesture, setGesture] = useState<Gesture>(IDLE);
  const projectEpoch = useDawStore((state) => state.projectEpoch);

  const cancelGesture = () => {
    if (currentGesture.current.kind !== "idle") {
      currentGesture.current.watch.abort();
      currentGesture.current.controller.abort();
    }
    currentGesture.current = IDLE;
    setGesture(IDLE);
  };
  const gestureIsCurrent = (capture: DragCapture) => {
    const active = currentGesture.current;
    return (
      active.kind === "settling" &&
      active.controller === capture.controller &&
      !capture.controller.signal.aborted &&
      useDawStore.getState().projectPath === capture.projectPath &&
      useDawStore.getState().projectEpoch === capture.projectEpoch
    );
  };
  const boundsAreCaptured = (current: PendingEditView, capture: DragCapture) =>
    current.source_start === capture.sourceStart &&
    current.source_end === capture.sourceEnd;
  const isOwnSavedBounds = (current: PendingEditView, capture: DragCapture) => {
    const active = currentGesture.current;
    return (
      active.kind === "settling" &&
      active.controller === capture.controller &&
      current.source_start === active.preview.sourceStart &&
      current.source_end === active.preview.sourceEnd
    );
  };
  const freshProjectAndEdit = (capture: DragCapture) => {
    const state = useDawStore.getState();
    const current = state.project?.pending_edits.find(
      (pending) => pending.id === capture.editId,
    );
    const currentPlacement =
      current &&
      current.source_start != null &&
      current.source_end != null &&
      !current.exact_range
        ? pendingEdgePlacement(
            clipsForOriginTrack(
              state.project?.clips.tracks ?? {},
              capture.trackId,
            ),
            capture.edge === "start"
              ? current.source_start
              : current.source_end,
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
          currentPlacement.clip.source_id ===
            capture.placement.clip.source_id &&
          currentPlacement.clip.source_start ===
            capture.placement.clip.source_start &&
          currentPlacement.clip.source_end ===
            capture.placement.clip.source_end &&
          currentPlacement.clip.timeline_start ===
            capture.placement.clip.timeline_start &&
          currentPlacement.clip.timeline_end ===
            capture.placement.clip.timeline_end));
    return (
      state.projectPath === capture.projectPath &&
      state.projectEpoch === capture.projectEpoch &&
      canRetimePendingEdit(
        state.projectPath,
        state.shareCapabilities,
        state.shareAuthor,
        current?.author,
        state.frozenReview,
      ) &&
      current !== undefined &&
      (boundsAreCaptured(current, capture) ||
        isOwnSavedBounds(current, capture)) &&
      current.track_id === capture.trackId &&
      samePlacement
    );
  };

  useEffect(
    () =>
      useDawStore.subscribe((state) => {
        const active = currentGesture.current;
        if (
          active.kind !== "idle" &&
          (state.projectPath !== active.projectPath ||
            state.projectEpoch !== active.projectEpoch ||
            !freshProjectAndEdit(active))
        ) {
          active.controller.abort();
          currentGesture.current = IDLE;
          commitPendingRef.current = null;
          setGesture(IDLE);
        }
      }),
    [],
  );

  useEffect(() => {
    if (
      gesture.kind !== "idle" &&
      (gesture.projectPath !== projectPath ||
        gesture.projectEpoch !== projectEpoch)
    ) {
      cancelGesture();
    }
  }, [gesture, projectEpoch, projectPath]);

  useEffect(() => {
    if (wasSelected.current && !selected && gesture.kind !== "idle") {
      cancelGesture();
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
    },
    [],
  );

  const dragging = gesture.kind !== "idle";
  const sourceFocus = dragging
    ? (gesture.edge === "start" ? gesture.sourceStart : gesture.sourceEnd) +
      gesture.sourceDeltaSec
    : null;
  const snapResource = useWaveformSnapTicks(
    dragging ? gesture.projectPath : projectPath,
    dragging ? gesture.trackId : edit.track_id,
    sourceFocus,
    gesture.kind !== "idle" && canAdjust && gesture.snap,
  );
  const ticks = snapResource.ticks;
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

  const beginDrag = (
    edge: PendingDragEdge,
    pointerId: number,
    clientX: number,
    altKey: boolean,
  ) => {
    const placement = edge === "start" ? startPlacement : endPlacement;
    if (
      !placement ||
      edit.exact_range ||
      edit.source_start == null ||
      edit.source_end == null ||
      !canAdjust ||
      commitPendingRef.current !== null ||
      currentGesture.current.kind !== "idle"
    ) {
      return;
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
    currentGesture.current = next;
    setGesture(next);
    listenForDragInterrupt(() => {
      const held = currentGesture.current;
      if (held.kind === "dragging" && held.controller === next.controller)
        cancelGesture();
    }, next.watch.signal);
    onSelect(edit.id);
  };

  const moveDrag = (pointerId: number, clientX: number, altKey: boolean) => {
    const active = currentGesture.current;
    if (active.kind !== "dragging" || active.pointerId !== pointerId) {
      return;
    }
    const next = {
      ...active,
      sourceDeltaSec: (clientX - active.originX) / zoomPxPerSec,
      snap: snapActive(useDawStore.getState().snapEnabled, altKey),
    };
    currentGesture.current = next;
    setGesture(next);
  };

  const finishDrag = async (
    pointerId: number,
    clientX: number,
    altKey: boolean,
  ) => {
    const active = currentGesture.current;
    if (active.kind !== "dragging" || active.pointerId !== pointerId) {
      return;
    }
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
      active.projectPath !== projectPath ||
      active.projectEpoch !== useDawStore.getState().projectEpoch ||
      !freshProjectAndEdit(active)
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
    currentGesture.current = settling;
    setGesture(settling);
    commitPendingRef.current = active.controller;
    inFlightOwnerRef.current = active.controller;
    // The Action bar's Cut and Keep read this: they must not decide the bounds being replaced.
    useDawStore.getState().setPendingRetimeInFlight(active.editId);
    let resolvingSnapTicks = true;
    let sent = false;
    try {
      const focusSec =
        active.edge === "start" ? preview.sourceStart : preview.sourceEnd;
      const resolvedTicks = snap
        ? await snapResource.resolveTicks(focusSec, active.controller.signal)
        : [];
      if (!gestureIsCurrent(active) || !freshProjectAndEdit(active)) {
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
      currentGesture.current = committedGesture;
      setGesture(committedGesture);
      await new Promise<void>((resolve) =>
        requestAnimationFrame(() => resolve()),
      );
      if (!gestureIsCurrent(active) || !freshProjectAndEdit(active)) {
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
        freshProjectAndEdit(active)
      ) {
        message = resolvingSnapTicks
          ? "Nearby waveform snap points could not be loaded. Try again."
          : errorMessage(error);
      }
      if (message !== null) {
        live.announceStatus(message, { tone: "error" });
      }
    } finally {
      if (commitPendingRef.current === active.controller)
        commitPendingRef.current = null;
      if (inFlightOwnerRef.current === active.controller) {
        inFlightOwnerRef.current = null;
        const live = useDawStore.getState();
        if (live.pendingRetimeInFlight === active.editId)
          live.setPendingRetimeInFlight(null);
      }
      const current = currentGesture.current;
      if (
        current.kind === "settling" &&
        current.controller === active.controller
      ) {
        currentGesture.current = IDLE;
        setGesture(IDLE);
      }
    }
  };

  return {
    currentGesture,
    gesture,
    dragging,
    livePreview,
    cancelGesture,
    beginDrag,
    moveDrag,
    finishDrag,
  };
}
