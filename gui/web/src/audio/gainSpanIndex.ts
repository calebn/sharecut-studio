export interface SpanWithFades {
  readonly start: number;
  readonly end: number;
  readonly fadeOutSec: number;
  readonly fadeInSec: number;
}

export interface SpanIntervalEntry<T> {
  readonly span: T;
  readonly minEdge: number;
  readonly maxEdge: number;
  readonly order: number;
}

export interface SpanIntervalIndex<T> {
  readonly entries: readonly SpanIntervalEntry<T>[];
  readonly subtreeMaxEnd: Float64Array;
  readonly hasNonFinite: boolean;
}

export class GainMinHeap<T extends { gain: number; end: number }> {
  private readonly items: T[] = [];

  get size(): number {
    return this.items.length;
  }

  peek(): T | undefined {
    return this.items[0];
  }

  push(item: T): void {
    const items = this.items;
    let i = items.length;
    items.push(item);
    while (i > 0) {
      const p = (i - 1) >> 1;
      const parent = items[p]!;
      if (item.gain >= parent.gain) break;
      items[i] = parent;
      i = p;
    }
    items[i] = item;
  }

  pop(): T | undefined {
    const items = this.items;
    const n = items.length;
    if (n === 0) return undefined;
    const top = items[0]!;
    const last = items.pop()!;
    const m = n - 1;
    if (m > 0) {
      let i = 0;
      const half = m >> 1;
      while (i < half) {
        let child = (i << 1) + 1;
        const right = child + 1;
        if (right < m && items[right]!.gain < items[child]!.gain) {
          child = right;
        }
        if (items[child]!.gain >= last.gain) break;
        items[i] = items[child]!;
        i = child;
      }
      items[i] = last;
    }
    return top;
  }
}

const spanIndexCache = new WeakMap<
  readonly SpanWithFades[],
  SpanIntervalIndex<SpanWithFades>
>();

const sortedStartsCache = new WeakMap<readonly SpanWithFades[], boolean>();

export function isSortedSpanStarts(spans: readonly SpanWithFades[]): boolean {
  const cached = sortedStartsCache.get(spans);
  if (cached !== undefined) return cached;
  let sorted = spans.length === 0 || Number.isFinite(spans[0]!.start);
  if (sorted) {
    for (let i = 1; i < spans.length; i += 1) {
      const curr = spans[i]!.start;
      if (!Number.isFinite(curr) || curr < spans[i - 1]!.start) {
        sorted = false;
        break;
      }
    }
  }
  sortedStartsCache.set(spans, sorted);
  return sorted;
}

export function getSpanIntervalIndex<T extends SpanWithFades>(
  spans: readonly T[],
): SpanIntervalIndex<T> {
  const cached = spanIndexCache.get(spans);
  if (cached) return cached as SpanIntervalIndex<T>;

  const entries: SpanIntervalEntry<T>[] = new Array(spans.length);
  for (let i = 0; i < spans.length; i += 1) {
    const span = spans[i]!;
    const { start, end, fadeOutSec, fadeInSec } = span;
    if (
      !Number.isFinite(start) ||
      !Number.isFinite(end) ||
      !Number.isFinite(fadeOutSec) ||
      !Number.isFinite(fadeInSec)
    ) {
      const fallback: SpanIntervalIndex<T> = {
        entries: [],
        subtreeMaxEnd: new Float64Array(0),
        hasNonFinite: true,
      };
      spanIndexCache.set(spans, fallback);
      return fallback;
    }
    const minEdge = Math.min(start, start + fadeOutSec, end - fadeInSec, end);
    const maxEdge = Math.max(start, start + fadeOutSec, end - fadeInSec, end);
    entries[i] = { span, minEdge, maxEdge, order: i };
  }

  entries.sort((a, b) => a.minEdge - b.minEdge || a.order - b.order);
  const subtreeMaxEnd = new Float64Array(entries.length);

  function fill(lo: number, hi: number): number {
    if (lo >= hi) return Number.NEGATIVE_INFINITY;
    const mid = (lo + hi) >> 1;
    const leftMax = fill(lo, mid);
    const rightMax = fill(mid + 1, hi);
    const max = Math.max(entries[mid]!.maxEdge, Math.max(leftMax, rightMax));
    subtreeMaxEnd[mid] = max;
    return max;
  }

  fill(0, entries.length);
  const index: SpanIntervalIndex<T> = {
    entries,
    subtreeMaxEnd,
    hasNonFinite: false,
  };
  spanIndexCache.set(spans, index);
  return index;
}

export function querySpanIntervals<T extends SpanWithFades>(
  index: SpanIntervalIndex<T>,
  loSec: number,
  hiSec: number,
  visitSpan: (entry: SpanIntervalEntry<T>) => void,
): void {
  const { entries, subtreeMaxEnd } = index;
  function visit(lo: number, hi: number): void {
    if (lo >= hi) return;
    const mid = (lo + hi) >> 1;
    if (subtreeMaxEnd[mid]! < loSec) return;
    const entry = entries[mid]!;
    visit(lo, mid);
    if (entry.minEdge <= hiSec) {
      if (entry.maxEdge >= loSec) visitSpan(entry);
      visit(mid + 1, hi);
    }
  }
  visit(0, entries.length);
}
