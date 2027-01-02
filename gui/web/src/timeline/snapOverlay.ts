import { lowerBound } from "../utils/math";
import { SNAP_TICK_DECIMALS } from "../utils/timelineZoom.generated";

export type SnapTick = {
  sec: number;
};

const MAGNET_PX = 8;
const SNAP_TICK_SCALE = 10 ** SNAP_TICK_DECIMALS;

export function snapActive(snapEnabled: boolean, altKey: boolean): boolean {
  return snapEnabled !== altKey;
}

export function roundSnapTick(value: number): number {
  return Math.round(value * SNAP_TICK_SCALE) / SNAP_TICK_SCALE;
}

function nearestInSortedTicks(
  proposedSec: number,
  ticks: readonly number[],
  maxSec: number,
): { best: number; bestD: number; matched: boolean } {
  const lo = lowerBound(ticks, proposedSec);
  let best = proposedSec;
  let bestD = maxSec;
  let matched = false;
  if (lo > 0) {
    const left = ticks[lo - 1];
    if (left !== undefined) {
      const d = Math.abs(left - proposedSec);
      if (d <= bestD) {
        bestD = d;
        best = left;
        matched = true;
      }
    }
  }
  if (lo < ticks.length) {
    const right = ticks[lo];
    if (right !== undefined) {
      const d = Math.abs(right - proposedSec);
      if (d <= bestD) {
        bestD = d;
        best = right;
        matched = true;
      }
    }
  }
  return { best, bestD, matched };
}

/**
 * Snaps `proposedSec` to the nearest tick in `ticks` (sorted ascending) within `maxPx`.
 * Ties favor the larger tick, matching a left-to-right scan.
 */
export function magnetSec(
  proposedSec: number,
  ticks: readonly number[],
  zoomPxPerSec: number,
  maxPx = MAGNET_PX,
): number {
  if (ticks.length === 0 || !(zoomPxPerSec > 0)) {
    return proposedSec;
  }
  return nearestInSortedTicks(proposedSec, ticks, maxPx / zoomPxPerSec).best;
}

/**
 * Snaps `proposedSec` against pre-sorted `sortedTicks` plus dynamic `playheadSec` / `extraTicks`
 * in `O(log C + E)`, matching `magnetSec(proposedSec, uniqueTicks([...sortedTicks, ...]))` exactly.
 */
export function magnetSecWithExtras(
  proposedSec: number,
  sortedTicks: readonly number[],
  zoomPxPerSec: number,
  playheadSec?: number,
  extraTicks?: readonly number[],
  maxPx = MAGNET_PX,
): number {
  if (
    !(zoomPxPerSec > 0) ||
    (sortedTicks.length === 0 &&
      playheadSec === undefined &&
      !extraTicks?.length)
  ) {
    return proposedSec;
  }
  if (playheadSec === undefined && !extraTicks?.length) {
    return magnetSec(proposedSec, sortedTicks, zoomPxPerSec, maxPx);
  }
  const maxSec = maxPx / zoomPxPerSec;
  let { best, bestD, matched } =
    sortedTicks.length > 0
      ? nearestInSortedTicks(proposedSec, sortedTicks, maxSec)
      : { best: proposedSec, bestD: maxSec, matched: false };

  const consider = (raw: number) => {
    const t = roundSnapTick(raw);
    const d = Math.abs(t - proposedSec);
    if (d < bestD || (d === bestD && (!matched || t > best))) {
      bestD = d;
      best = t;
      matched = true;
    }
  };
  if (playheadSec !== undefined) {
    consider(playheadSec);
  }
  if (extraTicks) {
    for (const raw of extraTicks) {
      consider(raw);
    }
  }
  return best;
}

export function uniqueTicks(values: number[]): number[] {
  // 1 µs (contract `snap_tick_decimals`, like the server).
  return [...new Set(values.map(roundSnapTick))].sort((a, b) => a - b);
}

/** `ticks` with each of `extra` that none of them already holds within `eps`, sorted ascending. */
export function mergeTicks(
  ticks: readonly number[],
  extra: readonly number[],
  eps: number,
): number[] {
  let sorted = true;
  let hasNaN = false;
  for (let i = 0; i < ticks.length; i++) {
    const t = ticks[i]!;
    if (Number.isNaN(t)) {
      hasNaN = true;
    } else if (i > 0 && t < ticks[i - 1]!) {
      sorted = false;
    }
  }
  const base = hasNaN
    ? null
    : sorted
      ? ticks
      : [...ticks].sort((a, b) => a - b);
  const out = [...ticks];
  for (const sec of extra) {
    if (base === null) {
      if (!ticks.some((t) => Math.abs(t - sec) <= eps)) out.push(sec);
      continue;
    }
    if (Number.isNaN(sec)) {
      out.push(sec);
      continue;
    }
    const lo = lowerBound(base, sec);
    const nearPrev = lo > 0 && Math.abs(base[lo - 1]! - sec) <= eps;
    const nearCurr = lo < base.length && Math.abs(base[lo]! - sec) <= eps;
    if (!nearPrev && !nearCurr) out.push(sec);
  }
  return out.length === ticks.length && sorted && !hasNaN
    ? out
    : out.sort((a, b) => a - b);
}
