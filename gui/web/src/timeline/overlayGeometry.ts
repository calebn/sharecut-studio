import { snapMoveDeltaSec } from "../edit/clipMove";
import type { ClipGrip } from "../system/Clip";
import type { ProgramOverlayView } from "../types/project.generated";
import type { OverlayCommand } from "../video/overlayCommands";
import { magnetSec } from "./snapOverlay";

export type Span = { readonly start: number; readonly end: number };

/** The shortest an overlay gets by its edges; the host refuses one under this too. */
export const MIN_OVERLAY_SEC = 0.05;
/** The lane grows by a line for each row of overlays, up to this many. */
export const MAX_OVERLAY_LINES = 3;

/** The overlays that share a row with *origin*: it may not overlap them. */
export const sharingRow = (
  overlays: readonly ProgramOverlayView[],
  origin: ProgramOverlayView,
): readonly ProgramOverlayView[] =>
  overlays.filter(({ id, row }) => row === origin.row && id !== origin.id);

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

/** Spans computed from each other differ by less than this; the host allows as much. */
const ROUNDING_SEC = 1e-9;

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
    if (start - from >= length - ROUNDING_SEC) {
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

/** How far each edge can be trimmed out: to its neighbours, the show's ends and its first picture. */
export function overlayTrimLimits({
  origin,
  others,
  endSec,
}: Pick<OverlayDragInput, "origin" | "others" | "endSec">): Span {
  const before = others
    .filter(({ end }) => end <= origin.start + ROUNDING_SEC)
    .map(({ end }) => end);
  const after = others
    .filter(({ start }) => start >= origin.end - ROUNDING_SEC)
    .map(({ start }) => start);
  const firstPicture =
    origin.kind === "broll" ? origin.start - origin.source_start : 0;
  return {
    start: Math.max(0, firstPicture, ...before),
    end: Math.min(Math.max(endSec, origin.end), ...after),
  };
}

/**
 * Where a drag puts an overlay. It stops at its neighbours in the row and at the first picture
 * of its clip, as the host refuses more, and at the ends of the show. A move jumps over a
 * neighbour when the room behind it is nearer.
 */
export function draggedOverlay(drag: OverlayDragInput): Span {
  const { origin, grip, deltaSec, others, endSec, ticks, pxPerSec } = drag;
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
      nearestFreeStart(
        origin.start + snapped,
        length,
        others,
        Math.max(endSec, origin.end),
      ) ?? origin.start;
    return { start, end: start + length };
  }
  const limits = overlayTrimLimits(drag);
  const pulled = (sec: number) => magnetSec(sec, [...ticks], pxPerSec);
  return grip === "trim-in"
    ? {
        start: clamp(
          pulled(origin.start + deltaSec),
          limits.start,
          origin.end - MIN_OVERLAY_SEC,
        ),
        end: origin.end,
      }
    : {
        start: origin.start,
        end: clamp(
          pulled(origin.end + deltaSec),
          origin.start + MIN_OVERLAY_SEC,
          limits.end,
        ),
      };
}

/** The overlay as a drag leaves it: a trimmed start takes the moment of its clip along. */
export const overlayAfter = (
  origin: ProgramOverlayView,
  grip: ClipGrip,
  { start, end }: Span,
): ProgramOverlayView => ({
  ...origin,
  start,
  end,
  source_start:
    grip === "trim-in" && origin.kind === "broll"
      ? origin.source_start + start - origin.start
      : origin.source_start,
});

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
