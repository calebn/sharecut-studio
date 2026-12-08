import { clamp } from "./math";
import { SCROLL_SYNC_EPS_PX } from "./timelineViewport";

export type RevealGeometry = Readonly<{
  viewStart: number;
  viewSize: number;
  contentSize: number;
  spanStart: number;
  spanEnd: number;
  inset: number;
}>;

function targetOffset(geometry: RevealGeometry): number | null {
  const { viewStart, viewSize, spanStart, spanEnd } = geometry;
  const margin = Math.min(geometry.inset, viewSize / 4);
  const innerStart = viewStart + margin;
  const innerEnd = viewStart + viewSize - margin;
  const fits = spanEnd - spanStart <= viewSize - 2 * margin;
  const own = spanStart - margin;
  if (spanStart >= innerStart && spanStart <= innerEnd) {
    if (spanEnd <= innerEnd || !fits) return null;
    return spanEnd + margin - viewSize;
  }
  if (spanStart < innerStart) {
    if (spanStart >= viewStart - viewSize) return own;
  } else if (spanStart - (viewStart + viewSize) <= viewSize) {
    return fits ? spanEnd + margin - viewSize : own;
  }
  return fits ? (spanStart + spanEnd) / 2 - viewSize / 2 : own;
}

export function scriptRevealMargin(viewHeight: number): number {
  return clamp(0.15 * viewHeight, 48, 120);
}

export function revealOffset(geometry: RevealGeometry): number | null {
  const { viewStart, viewSize, contentSize } = geometry;
  if (contentSize <= viewSize) return null;
  const target = targetOffset(geometry);
  if (target === null) return null;
  const clamped = clamp(target, 0, contentSize - viewSize);
  return Math.abs(clamped - viewStart) <= SCROLL_SYNC_EPS_PX ? null : clamped;
}
