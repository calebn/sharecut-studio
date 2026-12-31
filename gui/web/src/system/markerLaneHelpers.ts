import type { CSSProperties } from "react";
import { formatRulerTime } from "../utils/time";
import { boundedDelta, spanBounds, within } from "./dragBounds";
import {
  type ActiveNudge,
  type GestureOrigin,
  type ItemProps,
  MARKER_MIN_SPAN,
  type MarkerDrag,
  type MarkerGrip,
  NUDGE,
  NUDGE_BIG,
  type PendingChapterFocus,
} from "./markerLaneTypes";
import {
  isRange,
  type LaneMarker,
  markerEnd,
  type PlacedMarker,
  type StackButtonMetrics,
} from "./markerLayout";
import type { GrabMove } from "./useGrab";

export function readRootFontPx(): number {
  return (
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
  );
}

export const px = (value: number): string =>
  `${Math.round(value * 100) / 100}px`;

export const fraction = (value: number, width: number): number =>
  value / Math.max(width, 1);

export function timeText(marker: LaneMarker): string {
  const from = formatRulerTime(marker.start, 0.1);
  return isRange(marker)
    ? `${from} to ${formatRulerTime(markerEnd(marker), 0.1)}`
    : from;
}

export function signed(seconds: number): string {
  const sign = seconds < 0 ? "−" : "+";
  return `${sign}${Math.abs(seconds).toFixed(2)} s`;
}

export function samePlaced(a: PlacedMarker, b: PlacedMarker): boolean {
  return (
    a.marker === b.marker &&
    a.left === b.left &&
    a.right === b.right &&
    a.titleEnd === b.titleEnd &&
    a.startVisible === b.startVisible &&
    a.endVisible === b.endVisible &&
    a.stacked === b.stacked &&
    a.reachStart === b.reachStart &&
    a.reachEnd === b.reachEnd
  );
}

/** The layout hands out a fresh `placed` each time, so it is compared by what it holds. */
export function sameItem(a: ItemProps, b: ItemProps): boolean {
  const { placed: placedA, ...restA } = a;
  const { placed: placedB, ...restB } = b;
  return (
    samePlaced(placedA, placedB) &&
    (Object.keys(restA) as (keyof typeof restA)[]).every((key) =>
      Object.is(restA[key], restB[key]),
    )
  );
}

export function itemPresentation(placed: PlacedMarker, width: number) {
  const { marker } = placed;
  return {
    at: fraction(placed.left, width),
    to: fraction(
      marker.kind === "chapter" ? placed.titleEnd : placed.right,
      width,
    ),
    time: timeText(marker),
    rootStyle: {
      "--sys-marker-reach-inline": `${px(-placed.reachStart)} ${px(-placed.reachEnd)}`,
    } as CSSProperties,
  };
}

export function edgeSliderValues(
  grip: "start" | "end",
  start: number,
  end: number,
  duration: number,
): { min: number; max: number; now: number } {
  const bounds = spanBounds(grip, start, end, duration, MARKER_MIN_SPAN);
  const [min, max] = bounds;
  const now = within(bounds, grip === "start" ? start : end);
  return { min, max, now };
}

export function updateStackButtons(
  current: ReadonlyMap<string, StackButtonMetrics>,
  id: string,
  count: number,
  size: Omit<StackButtonMetrics, "count"> | null,
): ReadonlyMap<string, StackButtonMetrics> {
  const previous = current.get(id);
  if (size === null) {
    if (previous?.count !== count) return current;
    const next = new Map(current);
    next.delete(id);
    return next;
  }
  if (
    previous?.count === count &&
    previous.width === size.width &&
    previous.borderStart === size.borderStart &&
    previous.borderEnd === size.borderEnd
  ) {
    return current;
  }
  const next = new Map(current);
  next.set(id, { count, ...size });
  return next;
}

export function isMarkerMovable(
  byId: ReadonlyMap<string, LaneMarker>,
  id: string,
  readOnly: boolean,
  grip: MarkerGrip = "move",
): boolean {
  const marker = byId.get(id);
  if (!marker || readOnly || marker.kind === "comment") return false;
  return grip === "move" || marker.kind === "clip";
}

export function markerGripValue(
  byId: ReadonlyMap<string, LaneMarker>,
  id: string,
  grip: MarkerGrip,
): number {
  const marker = byId.get(id);
  if (!marker) return 0;
  return grip === "end" ? markerEnd(marker) : marker.start;
}

export function buildGestureOrigin({
  id,
  grip,
  sourceById,
  byId,
  readOnly,
  duration,
  viewStart,
  pxPerSecond,
}: {
  id: string;
  grip: MarkerGrip;
  sourceById: ReadonlyMap<string, LaneMarker>;
  byId: ReadonlyMap<string, LaneMarker>;
  readOnly: boolean;
  duration: number;
  viewStart: number;
  pxPerSecond: number;
}): GestureOrigin | null {
  const source = sourceById.get(id);
  if (
    !source ||
    source.kind === "comment" ||
    !isMarkerMovable(byId, id, readOnly, grip)
  ) {
    return null;
  }
  return {
    id,
    grip,
    kind: source.kind,
    start: source.start,
    end: markerEnd(source),
    duration,
    viewStart,
    pxPerSecond,
  };
}

export function isValidGestureOrigin(
  origin: GestureOrigin,
  sourceById: ReadonlyMap<string, LaneMarker>,
  readOnly: boolean,
  viewStart: number,
  pxPerSecond: number,
  duration: number,
): boolean {
  const source = sourceById.get(origin.id);
  return (
    !readOnly &&
    source?.kind === origin.kind &&
    source.start === origin.start &&
    markerEnd(source) === origin.end &&
    viewStart === origin.viewStart &&
    // A new length can fit the lane anew, which is not a zoom that somebody made.
    (pxPerSecond === origin.pxPerSecond || duration !== origin.duration)
  );
}

export function computeDragPayload(
  origin: GestureOrigin,
  move: GrabMove,
  duration: number,
  pxPerSecond: number,
  seconds: number,
): MarkerDrag {
  const { grip } = origin;
  return {
    ...move,
    delta: boundedDelta(
      spanBounds(grip, origin.start, origin.end, duration, MARKER_MIN_SPAN),
      grip === "end" ? origin.end : origin.start,
      move.dx / pxPerSecond,
    ),
    seconds,
  };
}

export function buildPendingChapterFocus(
  origin: GestureOrigin,
  delta: number,
  sourceById: ReadonlyMap<string, LaneMarker>,
  markerButtons: ReadonlyMap<string, HTMLButtonElement>,
): PendingChapterFocus | null {
  if (origin.kind !== "chapter" || delta === 0) return null;
  const active = document.activeElement;
  const source = sourceById.get(origin.id);
  if (
    source?.kind === "chapter" &&
    active instanceof HTMLButtonElement &&
    markerButtons.get(origin.id) === active
  ) {
    return {
      prevId: origin.id,
      title: source.title,
      targetStart: origin.start + delta,
      sourceButton: active,
    };
  }
  return null;
}

export function findPendingChapterReplacement(
  pending: PendingChapterFocus,
  sourceById: ReadonlyMap<string, LaneMarker>,
  markers: readonly LaneMarker[],
): LaneMarker | undefined {
  if (sourceById.has(pending.prevId)) return undefined;
  return markers
    .filter((m) => m.kind === "chapter" && m.title === pending.title)
    .sort(
      (a, b) =>
        Math.abs(a.start - pending.targetStart) -
        Math.abs(b.start - pending.targetStart),
    )[0];
}

export function resolvePendingChapterFocus(
  pending: PendingChapterFocus,
  sourceById: ReadonlyMap<string, LaneMarker>,
  markers: readonly LaneMarker[],
  markerButtons: ReadonlyMap<string, HTMLButtonElement>,
  replacementMounted = true,
): boolean {
  const focused = document.activeElement;
  if (
    focused &&
    focused !== document.body &&
    focused !== pending.sourceButton
  ) {
    return true;
  }
  if (!sourceById.has(pending.prevId)) {
    const replacement = findPendingChapterReplacement(
      pending,
      sourceById,
      markers,
    );
    const button = replacement ? markerButtons.get(replacement.id) : undefined;
    if (replacement && !button && !replacementMounted) return false;
    button?.focus({ preventScroll: true });
    return true;
  }
  return false;
}

export function focusEdge(
  from: HTMLElement,
  grip: MarkerGrip,
  direction: -1 | 1,
): void {
  const order: readonly MarkerGrip[] = ["move", "start", "end"];
  const next = order[order.indexOf(grip) + direction];
  if (!next) return;
  from
    .closest(".sys-marker")
    ?.querySelector<HTMLElement>(
      next === "move" ? ".sys-marker-hit" : `[data-edge="${next}"]`,
    )
    ?.focus();
}

export function computeNudgeDelta(
  origin: GestureOrigin,
  grip: MarkerGrip,
  duration: number,
  previous: number,
  direction: -1 | 1,
  big: boolean,
): number {
  return boundedDelta(
    spanBounds(grip, origin.start, origin.end, duration, MARKER_MIN_SPAN),
    grip === "end" ? origin.end : origin.start,
    previous + direction * (big ? NUDGE_BIG : NUDGE),
  );
}

export type NudgeStepResult =
  | { status: "abort" }
  | { status: "skip" }
  | {
      status: "apply";
      next: ActiveNudge;
      stepDelta: number;
      clearPendingFocus: boolean;
    };

export function planNudgeStep({
  current,
  id,
  grip,
  direction,
  big,
  repeat,
  canceledKey,
  duration,
  validOrigin,
  captureOrigin,
}: {
  current: ActiveNudge | null;
  id: string;
  grip: MarkerGrip;
  direction: -1 | 1;
  big: boolean;
  repeat: boolean;
  canceledKey: boolean;
  duration: number;
  validOrigin: (origin: GestureOrigin) => boolean;
  captureOrigin: (id: string, grip: MarkerGrip) => GestureOrigin | null;
}): NudgeStepResult {
  if (repeat && canceledKey && !current) return { status: "skip" };
  if (
    current &&
    (!validOrigin(current.origin) ||
      current.origin.id !== id ||
      current.origin.grip !== grip)
  ) {
    return { status: "abort" };
  }
  const origin = current?.origin ?? captureOrigin(id, grip);
  if (!origin) return { status: "skip" };
  const previous = current?.delta ?? 0;
  const delta = computeNudgeDelta(
    origin,
    grip,
    duration,
    previous,
    direction,
    big,
  );
  return {
    status: "apply",
    next: { origin, delta },
    stepDelta: delta - previous,
    clearPendingFocus: !current,
  };
}

export function isTrackBackground(target: EventTarget | null): boolean {
  return !(
    target instanceof Element && target.closest(".sys-marker, .sys-marker-add")
  );
}
