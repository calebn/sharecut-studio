import type { ClipRow } from "../types/project";

export interface IndexedClip {
  readonly clip: ClipRow;
  readonly order: number;
}

export interface ClipIndex {
  readonly byId: ReadonlyMap<string, ClipRow>;
  sourceStartBetween(loSec: number, hiSec: number): IndexedClip[];
  sourceEndBetween(loSec: number, hiSec: number): IndexedClip[];
  overlappingSource(startSec: number, endSec: number): IndexedClip[];
  overlappingTimeline(startSec: number, endSec: number): IndexedClip[];
}

interface IntervalTree {
  readonly sorted: readonly IndexedClip[];
  readonly subtreeMaxEnd: Float64Array;
  readonly startOf: (clip: ClipRow) => number;
  readonly endOf: (clip: ClipRow) => number;
}

interface CachedEntry {
  readonly length: number;
  readonly index: ClipIndex;
}

const EMPTY_MAP: ReadonlyMap<string, ClipRow> = new Map();

const EMPTY_INDEX: ClipIndex = {
  byId: EMPTY_MAP,
  sourceStartBetween: () => [],
  sourceEndBetween: () => [],
  overlappingSource: () => [],
  overlappingTimeline: () => [],
};

const clipIndexCache = new WeakMap<readonly ClipRow[], CachedEntry>();

function finiteMax(a: number, b: number): number {
  if (!Number.isFinite(a)) return b;
  if (!Number.isFinite(b)) return a;
  return a > b ? a : b;
}

function buildIntervalTree(
  ordered: readonly IndexedClip[],
  startOf: (clip: ClipRow) => number,
  endOf: (clip: ClipRow) => number,
): IntervalTree {
  const sorted = [...ordered].sort(
    (a, b) => startOf(a.clip) - startOf(b.clip) || a.order - b.order,
  );
  const subtreeMaxEnd = new Float64Array(sorted.length);

  function fill(lo: number, hi: number): number {
    if (lo >= hi) return Number.NEGATIVE_INFINITY;
    const mid = (lo + hi) >> 1;
    const leftMax = fill(lo, mid);
    const rightMax = fill(mid + 1, hi);
    const max = finiteMax(
      endOf(sorted[mid]!.clip),
      finiteMax(leftMax, rightMax),
    );
    subtreeMaxEnd[mid] = max;
    return max;
  }

  fill(0, sorted.length);
  return { sorted, subtreeMaxEnd, startOf, endOf };
}

function queryIntervalTree(
  tree: IntervalTree,
  startSec: number,
  endSec: number,
): IndexedClip[] {
  if (endSec < startSec || tree.sorted.length === 0) {
    return [];
  }
  const { sorted, subtreeMaxEnd, startOf, endOf } = tree;
  const hits: IndexedClip[] = [];

  function visit(lo: number, hi: number): void {
    if (lo >= hi) return;
    const mid = (lo + hi) >> 1;
    if (subtreeMaxEnd[mid]! < startSec) {
      return;
    }
    const entry = sorted[mid]!;
    visit(lo, mid);
    if (startOf(entry.clip) <= endSec) {
      if (endOf(entry.clip) >= startSec) {
        hits.push(entry);
      }
      visit(mid + 1, hi);
    }
  }

  visit(0, sorted.length);
  return hits;
}

function queryPointRange(
  sorted: readonly IndexedClip[],
  valueOf: (clip: ClipRow) => number,
  loSec: number,
  hiSec: number,
): IndexedClip[] {
  if (hiSec < loSec || sorted.length === 0) {
    return [];
  }
  let lo = 0;
  let hi = sorted.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (valueOf(sorted[mid]!.clip) < loSec) lo = mid + 1;
    else hi = mid;
  }
  const hits: IndexedClip[] = [];
  for (let i = lo; i < sorted.length; i += 1) {
    const entry = sorted[i]!;
    if (valueOf(entry.clip) > hiSec) break;
    hits.push(entry);
  }
  return hits;
}

function buildClipIndex(clips: readonly ClipRow[]): ClipIndex {
  const byId = new Map<string, ClipRow>();
  const ordered: IndexedClip[] = new Array(clips.length);
  for (let order = 0; order < clips.length; order += 1) {
    const clip = clips[order]!;
    ordered[order] = { clip, order };
    if (!byId.has(clip.id)) {
      byId.set(clip.id, clip);
    }
  }

  const sourceTree = buildIntervalTree(
    ordered,
    (c) => c.source_start,
    (c) => c.source_end,
  );
  const bySourceEnd = [...ordered].sort(
    (a, b) => a.clip.source_end - b.clip.source_end || a.order - b.order,
  );
  let timelineTree: IntervalTree | null = null;

  return {
    byId,
    sourceStartBetween(loSec, hiSec) {
      return queryPointRange(
        sourceTree.sorted,
        (c) => c.source_start,
        loSec,
        hiSec,
      );
    },
    sourceEndBetween(loSec, hiSec) {
      return queryPointRange(bySourceEnd, (c) => c.source_end, loSec, hiSec);
    },
    overlappingSource(startSec, endSec) {
      return queryIntervalTree(sourceTree, startSec, endSec);
    },
    overlappingTimeline(startSec, endSec) {
      timelineTree ??= buildIntervalTree(
        ordered,
        (c) => c.timeline_start,
        (c) => c.timeline_end,
      );
      return queryIntervalTree(timelineTree, startSec, endSec);
    },
  };
}

/**
 * Cached per-lane clip lookup index keyed by `ClipRow[]` array identity.
 * Resolves ids in `O(1)` and source/timeline interval or edge queries in `O(log C_t + k)`.
 */
export function clipIndex(clips: readonly ClipRow[]): ClipIndex {
  if (clips.length === 0) {
    return EMPTY_INDEX;
  }
  const hit = clipIndexCache.get(clips);
  if (hit && hit.length === clips.length) {
    return hit.index;
  }
  const index = buildClipIndex(clips);
  clipIndexCache.set(clips, { length: clips.length, index });
  return index;
}
