import { upperBound } from "../utils/math";

interface IntervalIndex {
  readonly finite: boolean;
  readonly ordered: readonly number[];
  readonly starts: readonly number[];
  readonly ends: readonly number[];
  readonly prefixMaxEnds: readonly number[];
}

const indexCache = new WeakMap<readonly unknown[], IntervalIndex>();

function buildIntervalIndex<T>(
  items: readonly T[],
  startOf: (item: T) => number,
  endOf: (item: T) => number,
): IntervalIndex {
  const n = items.length;
  const rawStarts = new Array<number>(n);
  const rawEnds = new Array<number>(n);
  const ordered = new Array<number>(n);
  let sorted = true;
  let finite = true;
  let prevStart = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < n; i += 1) {
    const item = items[i]!;
    const s = startOf(item);
    const eRaw = endOf(item);
    if (!Number.isFinite(s) || !Number.isFinite(eRaw)) finite = false;
    const e = Math.max(s, eRaw);
    rawStarts[i] = s;
    rawEnds[i] = e;
    ordered[i] = i;
    if (s < prevStart) sorted = false;
    prevStart = s;
  }
  if (!finite) {
    return {
      finite: false,
      ordered: [],
      starts: [],
      ends: [],
      prefixMaxEnds: [],
    };
  }
  if (!sorted) {
    ordered.sort((a, b) => rawStarts[a]! - rawStarts[b]! || a - b);
  }
  const starts = new Array<number>(n);
  const ends = new Array<number>(n);
  const prefixMaxEnds = new Array<number>(n);
  let maxEnd = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < n; i += 1) {
    const orig = ordered[i]!;
    const s = rawStarts[orig]!;
    const e = rawEnds[orig]!;
    starts[i] = s;
    ends[i] = e;
    if (e > maxEnd) maxEnd = e;
    prefixMaxEnds[i] = maxEnd;
  }
  return { finite: true, ordered, starts, ends, prefixMaxEnds };
}

function getIntervalIndex<T>(
  items: readonly T[],
  startOf: (item: T) => number,
  endOf: (item: T) => number,
): IntervalIndex {
  const cached = indexCache.get(items);
  if (cached) return cached;
  const built = buildIntervalIndex(items, startOf, endOf);
  indexCache.set(items, built);
  return built;
}

/**
 * Filter `items` overlapping `[leftSec, rightSec]` (plus optional `retainedIndex`) in
 * `O(log N + K)` using a WeakMap-cached `(starts, prefixMaxEnds)` index, preserving
 * exact original array order and floating-point predicates via `include`.
 */
export function windowedIntervals<T>(
  items: readonly T[],
  startOf: (item: T) => number,
  endOf: (item: T) => number,
  leftSec: number,
  rightSec: number,
  include: (item: T) => boolean,
  retainedIndex = -1,
): T[] {
  if (items.length === 0) return [];
  if (!Number.isFinite(leftSec) || !Number.isFinite(rightSec)) {
    return items.filter((item, idx) => idx === retainedIndex || include(item));
  }
  const leftEps = Math.max(1e-9, Math.abs(leftSec) * 1e-12);
  const rightEps = Math.max(1e-9, Math.abs(rightSec) * 1e-12);
  const loBound = leftSec - leftEps;
  const hiBound = rightSec + rightEps;
  const { finite, ordered, starts, ends, prefixMaxEnds } = getIntervalIndex(
    items,
    startOf,
    endOf,
  );
  if (!finite) {
    return items.filter((item, idx) => idx === retainedIndex || include(item));
  }
  const matched: number[] = [];
  let hasRetained = false;
  const hi = upperBound(starts, hiBound);
  for (let i = hi - 1; i >= 0 && prefixMaxEnds[i]! >= loBound; i -= 1) {
    if (ends[i]! < loBound) continue;
    const orig = ordered[i]!;
    if (orig === retainedIndex) {
      matched.push(orig);
      hasRetained = true;
    } else if (include(items[orig]!)) {
      matched.push(orig);
    }
  }
  if (!hasRetained && retainedIndex >= 0 && retainedIndex < items.length) {
    matched.push(retainedIndex);
  }
  matched.sort((a, b) => a - b);
  return matched.map((idx) => items[idx]!);
}
