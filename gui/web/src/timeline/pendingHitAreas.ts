import type { LaneEntry } from "./laneEntries";
import { pendingOverlayWidthPx } from "./pendingOverlayWidth";

export type PendingHitSpan = {
  key: string;
  startPx: number;
  endPx: number;
};

export type PendingHitArea = {
  leftPx: number;
  rightPx: number;
};

export function pendingHitAreas(
  spans: readonly PendingHitSpan[],
  minPx: number,
  canvasWidthPx: number,
): Map<string, PendingHitArea> {
  const areas = new Map<string, PendingHitArea>();
  const isNarrow = (span: PendingHitSpan) => span.endPx - span.startPx < minPx;
  const centreOf = (span: PendingHitSpan) => (span.startPx + span.endPx) / 2;
  const wide = spans.filter((span) => !isNarrow(span));
  // Narrow spans meet halfway between centres, so only the nearest centre on
  // each side counts: a long episode can hold a thousand of them.
  const centres = [
    ...new Set(spans.filter(isNarrow).map((span) => centreOf(span))),
  ].sort((a, b) => a - b);
  const centreAt = new Map(centres.map((centre, at) => [centre, at]));
  for (const span of spans) {
    if (!isNarrow(span)) {
      areas.set(span.key, { leftPx: span.startPx, rightPx: span.endPx });
      continue;
    }
    const centre = centreOf(span);
    const room = Math.min(minPx, canvasWidthPx);
    let leftPx = Math.min(Math.max(centre - room / 2, 0), canvasWidthPx - room);
    let rightPx = leftPx + room;
    const at = centreAt.get(centre)!;
    const previous = centres[at - 1];
    const next = centres[at + 1];
    if (previous !== undefined)
      leftPx = Math.max(leftPx, (previous + centre) / 2);
    if (next !== undefined) rightPx = Math.min(rightPx, (next + centre) / 2);
    for (const other of wide) {
      if (other.startPx <= centre && centre <= other.endPx) continue;
      if (centreOf(other) < centre) leftPx = Math.max(leftPx, other.endPx);
      else rightPx = Math.min(rightPx, other.startPx);
    }
    areas.set(span.key, { leftPx, rightPx: Math.max(leftPx, rightPx) });
  }
  return areas;
}

export function lanePendingHitAreas(
  entries: readonly LaneEntry[],
  zoomPxPerSec: number,
  minPx: number,
  canvasWidthPx: number,
): Map<string, PendingHitArea> {
  const spans = entries.flatMap((entry) =>
    entry.kind === "pending"
      ? entry.edits.flatMap((edit) => {
          const span = edit.timeline_spans[entry.span];
          if (!span) return [];
          const startPx = span.start * zoomPxPerSec;
          return [
            {
              key: `${edit.id}-${entry.span}`,
              startPx,
              endPx:
                startPx +
                pendingOverlayWidthPx(
                  edit.type,
                  (span.end - span.start) * zoomPxPerSec,
                ),
            },
          ];
        })
      : [],
  );
  return pendingHitAreas(spans, minPx, canvasWidthPx);
}

export function pendingHitBox(
  hitArea: PendingHitArea | undefined,
  dragging: boolean,
  centrePx: number,
  widthPx: number,
): { left: number; width: number } {
  const { leftPx, rightPx } = (!dragging && hitArea) || {
    leftPx: centrePx - widthPx / 2,
    rightPx: centrePx + widthPx / 2,
  };
  return { left: (leftPx + rightPx) / 2, width: rightPx - leftPx };
}
