import { snapMoveDeltaSec } from "../edit/clipMove";
import type { ClipGrip } from "../system/Clip";
import { magnetSec } from "../timeline/snapOverlay";
import type { ProgramOverlayView } from "../types/project.generated";
import type { OverlayCommand } from "./overlayCommands";

export type Span = { readonly start: number; readonly end: number };

/** The shortest an overlay gets by its edges; the host refuses one under this too. */
export const MIN_OVERLAY_SEC = 0.05;
/** The lane grows by a line for each row of overlays, up to this many. */
export const MAX_OVERLAY_LINES = 3;

/** The rows that hold an overlay, the one on top in the picture first. */
export const overlayRowsOf = (
  overlays: readonly Pick<ProgramOverlayView, "row">[],
): readonly number[] =>
  [...new Set(overlays.map(({ row }) => row))].sort((a, b) => b - a);

export const overlayLines = (
  overlays: readonly Pick<ProgramOverlayView, "row">[] | undefined,
): number => Math.min(MAX_OVERLAY_LINES, overlayRowsOf(overlays ?? []).length);

const clamp = (value: number, lo: number, hi: number): number =>
  Math.min(Math.max(value, lo), Math.max(lo, hi));

/** The start nearest to *want* where *length* fits between *others*, which don't overlap. */
function nearestFreeStart(
  want: number,
  length: number,
  others: readonly Span[],
  endSec: number,
): number | null {
  let best: number | null = null;
  let from = 0;
  const around = others.toSorted((a, b) => a.start - b.start);
  for (const { start, end } of [...around, { start: endSec, end: endSec }]) {
    if (start - from >= length) {
      const at = clamp(want, from, start - length);
      if (best === null || Math.abs(at - want) < Math.abs(best - want)) {
        best = at;
      }
    }
    from = Math.max(from, end);
  }
  return best;
}

export type OverlayDragInput = {
  readonly origin: ProgramOverlayView;
  readonly grip: ClipGrip;
  readonly deltaSec: number;
  /** The other overlays of its row. */
  readonly others: readonly Span[];
  /** Where the show ends. */
  readonly endSec: number;
  /** Times that pull an edge to them; none while snapping is off. */
  readonly ticks: readonly number[];
  readonly pxPerSec: number;
};

/**
 * Where a drag puts an overlay. It stops where the host would refuse it: at its neighbours in
 * the row, the ends of the show and the first picture of its clip. A move jumps over a
 * neighbour when the room behind it is nearer.
 */
export function draggedOverlay({
  origin,
  grip,
  deltaSec,
  others,
  endSec,
  ticks,
  pxPerSec,
}: OverlayDragInput): Span {
  const showEnd = Math.max(endSec, origin.end);
  if (grip === "move") {
    const snapped = snapMoveDeltaSec({
      anchorStart: origin.start,
      anchorEnd: origin.end,
      deltaSec,
      ticks: [...ticks],
      zoomPxPerSec: pxPerSec,
    });
    const length = origin.end - origin.start;
    const start =
      nearestFreeStart(origin.start + snapped, length, others, showEnd) ??
      origin.start;
    return { start, end: start + length };
  }
  const pulled = (sec: number) => magnetSec(sec, [...ticks], pxPerSec);
  if (grip === "trim-in") {
    const before = others
      .filter(({ end }) => end <= origin.start)
      .map(({ end }) => end);
    const firstPicture =
      origin.kind === "broll" ? origin.start - origin.source_start : 0;
    const start = clamp(
      pulled(origin.start + deltaSec),
      Math.max(0, firstPicture, ...before),
      origin.end - MIN_OVERLAY_SEC,
    );
    return { start, end: origin.end };
  }
  const after = others
    .filter(({ start }) => start >= origin.end)
    .map(({ start }) => start);
  const end = clamp(
    pulled(origin.end + deltaSec),
    origin.start + MIN_OVERLAY_SEC,
    Math.min(showEnd, ...after),
  );
  return { start: origin.start, end };
}

/** What a drag sends: a move keeps the length, a trim names the one edge. Null when nothing moved. */
export function overlayDragCommand(
  origin: ProgramOverlayView,
  grip: ClipGrip,
  { start, end }: Span,
): OverlayCommand | null {
  const overlay_id = origin.id;
  if (start === origin.start && end === origin.end) return null;
  if (grip === "move") return { kind: "move", payload: { overlay_id, start } };
  return {
    kind: "trim",
    payload: grip === "trim-in" ? { overlay_id, start } : { overlay_id, end },
  };
}
