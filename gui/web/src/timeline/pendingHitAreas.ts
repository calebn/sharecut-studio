import { lowerBound, upperBound } from "../utils/math";
import type { PendingLaneEntry } from "./laneEntries";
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
  const wideStarts: number[] = [];
  const wideEnds: number[] = [];
  const narrow: { key: string; centre: number }[] = [];
  const uniqueCentres: number[] = [];
  for (const span of spans) {
    const startPx = span.startPx;
    const endPx = span.endPx;
    if (endPx - startPx >= minPx) {
      areas.set(span.key, { leftPx: startPx, rightPx: endPx });
      wideStarts.push(startPx);
      wideEnds.push(endPx);
    } else {
      const centre = (startPx + endPx) / 2;
      narrow.push({ key: span.key, centre });
      uniqueCentres.push(centre);
    }
  }
  if (narrow.length === 0) {
    return areas;
  }
  // Narrow spans meet halfway between centres, so only the nearest centre on
  // each side counts; wide neighbours stop at max(end < centre) and min(start > centre).
  const centres = [...new Set(uniqueCentres)].sort((a, b) => a - b);
  const centreAt = new Map(centres.map((centre, at) => [centre, at]));
  wideStarts.sort((a, b) => a - b);
  wideEnds.sort((a, b) => a - b);
  const room = Math.min(minPx, canvasWidthPx);
  for (const { key, centre } of narrow) {
    let leftPx = Math.min(Math.max(centre - room / 2, 0), canvasWidthPx - room);
    let rightPx = leftPx + room;
    const at = centreAt.get(centre);
    if (at !== undefined) {
      const previous = centres[at - 1];
      const next = centres[at + 1];
      if (previous !== undefined) {
        leftPx = Math.max(leftPx, (previous + centre) / 2);
      }
      if (next !== undefined) {
        rightPx = Math.min(rightPx, (next + centre) / 2);
      }
    }
    const endIdx = lowerBound(wideEnds, centre);
    if (endIdx > 0) {
      const prevEnd = wideEnds[endIdx - 1];
      if (prevEnd !== undefined) {
        leftPx = Math.max(leftPx, prevEnd);
      }
    }
    const startIdx = upperBound(wideStarts, centre);
    if (startIdx < wideStarts.length) {
      const nextStart = wideStarts[startIdx];
      if (nextStart !== undefined) {
        rightPx = Math.min(rightPx, nextStart);
      }
    }
    areas.set(key, { leftPx, rightPx: Math.max(leftPx, rightPx) });
  }
  return areas;
}

export function lanePendingHitAreas(
  entries: readonly PendingLaneEntry[],
  zoomPxPerSec: number,
  minPx: number,
  canvasWidthPx: number,
): Map<string, PendingHitArea> {
  const spans = entries.flatMap((entry) =>
    entry.edits.flatMap((edit) => {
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
    }),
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
