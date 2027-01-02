import { rootRem } from "./pendingOverlayViewport";

export function pendingHandleGeometry({
  coarseHandles,
  coarseTargetPx,
  coarseCenters,
  timelineWidthPx,
  zoomPxPerSec,
  start,
  end,
  rootRemPx,
}: {
  coarseHandles: boolean;
  coarseTargetPx: number;
  coarseCenters: { start: number; end: number } | null;
  timelineWidthPx: number;
  zoomPxPerSec: number;
  start: number;
  end: number;
  rootRemPx?: number;
}) {
  const handleHalfWidth = coarseHandles
    ? coarseTargetPx / 2
    : 0.25 * (rootRemPx ?? rootRem());
  const maxHandleCenter = Math.max(
    handleHalfWidth,
    timelineWidthPx - handleHalfWidth,
  );
  const clampHandleCenter = (edgeSec: number) =>
    Math.min(
      Math.max(edgeSec * zoomPxPerSec, handleHalfWidth),
      maxHandleCenter,
    );
  let startHandleCenter = coarseCenters?.start ?? clampHandleCenter(start);
  let endHandleCenter = coarseCenters?.end ?? clampHandleCenter(end);
  if (
    !coarseHandles &&
    endHandleCenter - startHandleCenter < 2 * handleHalfWidth
  ) {
    const middle = (startHandleCenter + endHandleCenter) / 2;
    startHandleCenter = middle - handleHalfWidth;
    endHandleCenter = middle + handleHalfWidth;
    if (startHandleCenter < handleHalfWidth) {
      const correction = handleHalfWidth - startHandleCenter;
      startHandleCenter += correction;
      endHandleCenter += correction;
    }
    if (endHandleCenter > maxHandleCenter) {
      const correction = endHandleCenter - maxHandleCenter;
      startHandleCenter -= correction;
      endHandleCenter -= correction;
    }
  }
  return {
    handleHalfWidth,
    startHandleOffset: startHandleCenter - start * zoomPxPerSec,
    endHandleOffset: endHandleCenter - end * zoomPxPerSec,
  };
}
