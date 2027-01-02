import type { CSSProperties } from "react";
import { useMemo } from "react";
import type { PointerKind } from "../types/pointerKind";
import type { ClipRow, PendingEditView } from "../types/project";
import { tip } from "../ui/tip";
import { isPendingProposalOp } from "../utils/edits";
import { pendingReasonLabel } from "../utils/pendingEditLabels";
import { clipsForOriginTrack } from "../utils/timebase";
import {
  canShowPendingCoarseHandles,
  pendingCoarseHandleCenters,
} from "./pendingCoarseControls";
import {
  pendingEdgePlacement,
  pendingOuterEndpoint,
  previewedSpan,
} from "./pendingEdgeDrag";
import { pendingHandleGeometry } from "./pendingHandleGeometry";
import { type PendingHitArea, pendingHitBox } from "./pendingHitAreas";
import { touchTargetPx } from "./pendingOverlayViewport";
import { pendingOverlayWidthPx } from "./pendingOverlayWidth";
import type { usePendingEdgeDragGesture } from "./usePendingEdgeDragGesture";

const reasonTipCache = new Map<string, ReturnType<typeof tip>>();

/** Cached tooltip descriptor for a pending overlay's reason/kind pair. */
export function pendingReasonTip(
  reason: PendingEditView["reason"],
  kind: PendingEditView["kind"],
): ReturnType<typeof tip> {
  const key = `${kind ?? ""}\0${reason ?? ""}`;
  let cached = reasonTipCache.get(key);
  const descId = cached?.["aria-describedby"];
  if (!cached || (descId && !document.getElementById(descId)?.isConnected)) {
    cached = tip(pendingReasonLabel(reason, kind));
    if (reasonTipCache.size < 256) {
      reasonTipCache.set(key, cached);
    }
  }
  return cached;
}

/** Attach per-pointerId drag listeners lazily when a pending handle press begins. */
export function attachPendingHandleListeners(opts: {
  target: HTMLElement;
  pid: number;
  stopMap: Map<number, () => void>;
  currentGesture: ReturnType<
    typeof usePendingEdgeDragGesture
  >["currentGesture"];
  moveDrag: ReturnType<typeof usePendingEdgeDragGesture>["moveDrag"];
  finishDrag: ReturnType<typeof usePendingEdgeDragGesture>["finishDrag"];
  cancelGesture: () => void;
}) {
  const {
    target,
    pid,
    stopMap,
    currentGesture,
    moveDrag,
    finishDrag,
    cancelGesture,
  } = opts;
  stopMap.get(pid)?.();
  const onMove = (ev: PointerEvent) =>
    moveDrag(ev.pointerId, ev.clientX, ev.altKey);
  const stop = () => {
    target.removeEventListener("pointermove", onMove);
    target.removeEventListener("pointerup", onUp);
    target.removeEventListener("pointercancel", onCancel);
    target.removeEventListener("lostpointercapture", onCancel);
    if (stopMap.get(pid) === stop) stopMap.delete(pid);
  };
  const onUp = (ev: PointerEvent) => {
    if (ev.pointerId === pid) stop();
    void finishDrag(ev.pointerId, ev.clientX, ev.altKey);
  };
  const onCancel = (ev: PointerEvent) => {
    if (ev.pointerId === pid) stop();
    if (
      currentGesture.current.kind === "dragging" &&
      currentGesture.current.pointerId === ev.pointerId
    ) {
      cancelGesture();
    }
  };
  stopMap.set(pid, stop);
  target.addEventListener("pointermove", onMove);
  target.addEventListener("pointerup", onUp);
  target.addEventListener("pointercancel", onCancel);
  target.addEventListener("lostpointercapture", onCancel);
}

/** Derive adjustable endpoint placements on the origin lane without scanning ineligible edits. */
export function usePendingOriginPlacements(opts: {
  edit: PendingEditView;
  span: PendingEditView["timeline_spans"][number];
  spanIndex: number;
  trackId: string;
  canAdjust: boolean;
  clipsByTrack: Record<string, ClipRow[]>;
}) {
  const { edit, span, spanIndex, trackId, canAdjust, clipsByTrack } = opts;
  const isSplit = edit.type === "split";
  const isTimelineProposal =
    edit.timebase === "timeline" || isPendingProposalOp(edit.type);
  const mayAdjustOrigin =
    !isSplit &&
    !isTimelineProposal &&
    canAdjust &&
    trackId === edit.track_id &&
    !edit.exact_range;
  const outerStart = edit.timeline_spans[0]?.start ?? span.start;
  const outerEnd = edit.timeline_spans.at(-1)?.end ?? span.end;
  const startEligible =
    mayAdjustOrigin &&
    spanIndex === 0 &&
    edit.source_start != null &&
    edit.source_start_timeline != null &&
    pendingOuterEndpoint(
      "start",
      edit.source_start_timeline,
      outerStart,
      outerEnd,
    );
  const endEligible =
    mayAdjustOrigin &&
    spanIndex === edit.timeline_spans.length - 1 &&
    edit.source_end != null &&
    edit.source_end_timeline != null &&
    pendingOuterEndpoint("end", edit.source_end_timeline, outerStart, outerEnd);
  const originClips = useMemo(
    () =>
      startEligible || endEligible
        ? clipsForOriginTrack(clipsByTrack, edit.track_id)
        : [],
    [startEligible, endEligible, clipsByTrack, edit.track_id],
  );
  const startPlacement = useMemo(
    () =>
      startEligible && edit.source_start != null
        ? pendingEdgePlacement(
            originClips,
            edit.source_start,
            edit.source_start_timeline ?? Number.NaN,
          )
        : null,
    [startEligible, originClips, edit.source_start, edit.source_start_timeline],
  );
  const endPlacement = useMemo(
    () =>
      endEligible && edit.source_end != null
        ? pendingEdgePlacement(
            originClips,
            edit.source_end,
            edit.source_end_timeline ?? Number.NaN,
          )
        : null,
    [endEligible, originClips, edit.source_end, edit.source_end_timeline],
  );
  return {
    isSplit,
    startPlacement,
    endPlacement,
    canDragStart: startEligible && startPlacement != null,
    canDragEnd: endEligible && endPlacement != null,
  };
}

/** Compute overlay box, coarse handle readiness, and CSS custom property bundle for a pending region. */
export function computePendingRegionGeometry(opts: {
  edit: PendingEditView;
  span: PendingEditView["timeline_spans"][number];
  hitArea: PendingHitArea | undefined;
  zoomPxPerSec: number;
  dragging: boolean;
  gesture: ReturnType<typeof usePendingEdgeDragGesture>["gesture"];
  livePreview: ReturnType<typeof usePendingEdgeDragGesture>["livePreview"];
  pointerKind: PointerKind;
  selected: boolean;
  overlayHeightPx: number;
  timelineWidthPx: number;
  rootRemPx: number;
}) {
  const {
    edit,
    span,
    hitArea,
    zoomPxPerSec,
    dragging,
    gesture,
    livePreview,
    pointerKind,
    selected,
    overlayHeightPx,
    timelineWidthPx,
    rootRemPx,
  } = opts;
  const { start, end } = previewedSpan(
    span,
    livePreview && gesture.kind !== "idle" ? gesture.edge : null,
    livePreview?.timelinePoint,
  );
  const visibleWidth = pendingOverlayWidthPx(
    edit.type,
    (end - start) * zoomPxPerSec,
  );
  const regionCenter = ((start + end) / 2) * zoomPxPerSec;
  const { left, width } = pendingHitBox(
    hitArea,
    dragging,
    regionCenter,
    visibleWidth,
  );
  const coarsePointer = pointerKind === "coarse";
  // Read only where it is used: it asks the browser for a style.
  const coarseTargetPx = coarsePointer && selected ? touchTargetPx() : 0;
  const coarseHandleGeometryReady =
    coarsePointer &&
    selected &&
    canShowPendingCoarseHandles(visibleWidth, overlayHeightPx, coarseTargetPx);
  const coarseCenters = coarseHandleGeometryReady
    ? pendingCoarseHandleCenters(
        start * zoomPxPerSec,
        end * zoomPxPerSec,
        timelineWidthPx,
        coarseTargetPx,
      )
    : null;
  const coarseHandles = coarseCenters !== null;
  const { handleHalfWidth, startHandleOffset, endHandleOffset } =
    pendingHandleGeometry({
      coarseHandles,
      coarseTargetPx,
      coarseCenters,
      timelineWidthPx,
      zoomPxPerSec,
      start,
      end,
      rootRemPx,
    });
  const regionStyle: CSSProperties & {
    "--pending-region-width": string;
    "--pending-region-offset": string;
    "--pending-handle-start-offset": string;
    "--pending-handle-end-offset": string;
    "--pending-handle-half-width": string;
  } = {
    left,
    width,
    "--pending-region-width": `${visibleWidth}px`,
    "--pending-region-offset": `${regionCenter - left}px`,
    "--pending-handle-start-offset": `${startHandleOffset}px`,
    "--pending-handle-end-offset": `${endHandleOffset}px`,
    "--pending-handle-half-width": `${handleHalfWidth}px`,
  };
  return { start, end, left, width, coarsePointer, coarseHandles, regionStyle };
}
