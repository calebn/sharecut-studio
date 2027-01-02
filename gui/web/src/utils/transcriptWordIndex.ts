import type { CombinedUtterance, TranscriptWordView } from "../types/project";

export type IndexedTranscriptWord = {
  readonly index: number;
  readonly word: TranscriptWordView;
};

export type LaneWordIndex = {
  readonly allInOrder: readonly IndexedTranscriptWord[];
  readonly firstByIndex: ReadonlyMap<number, TranscriptWordView>;
  readonly conflictingIndices: ReadonlySet<number>;
  readonly strictlyIncreasing: boolean;
  readonly allInts: boolean;
};

type UtterancesLaneCache = {
  readonly length: number;
  readonly byTrackSource: Map<string, Map<string | null, CombinedUtterance[]>>;
  readonly laneIndexes: Map<string, Map<string | null, LaneWordIndex>>;
};

const EMPTY_WORDS: readonly IndexedTranscriptWord[] = [];
const utterancesCache = new WeakMap<
  readonly CombinedUtterance[],
  UtterancesLaneCache
>();

function getUtterancesCache(
  utterances: readonly CombinedUtterance[],
): UtterancesLaneCache {
  const existing = utterancesCache.get(utterances);
  if (existing && existing.length === utterances.length) {
    return existing;
  }
  const byTrackSource = new Map<
    string,
    Map<string | null, CombinedUtterance[]>
  >();
  for (let i = 0; i < utterances.length; i += 1) {
    const u = utterances[i]!;
    let bySource = byTrackSource.get(u.track_id);
    if (!bySource) {
      bySource = new Map();
      byTrackSource.set(u.track_id, bySource);
    }
    const sourceId = u.source_id ?? null;
    let list = bySource.get(sourceId);
    if (!list) {
      list = [];
      bySource.set(sourceId, list);
    }
    list.push(u);
  }
  const built: UtterancesLaneCache = {
    length: utterances.length,
    byTrackSource,
    laneIndexes: new Map(),
  };
  utterancesCache.set(utterances, built);
  return built;
}

function buildLaneWordIndex(
  laneUtterances: readonly CombinedUtterance[],
): LaneWordIndex {
  const allInOrder: IndexedTranscriptWord[] = [];
  const firstByIndex = new Map<number, TranscriptWordView>();
  const conflictingIndices = new Set<number>();
  let strictlyIncreasing = true;
  let allInts = true;
  let prevIndex = Number.NEGATIVE_INFINITY;

  for (let i = 0; i < laneUtterances.length; i += 1) {
    const words = laneUtterances[i]!.words;
    if (!words || words.length === 0) continue;
    for (let j = 0; j < words.length; j += 1) {
      const word = words[j]!;
      const index = word.word_index;
      if (index == null) continue;
      allInOrder.push({ index, word });
      if (!Number.isInteger(index)) allInts = false;
      if (strictlyIncreasing && !(index > prevIndex)) {
        strictlyIncreasing = false;
      }
      prevIndex = index;
      const seen = firstByIndex.get(index);
      if (seen === undefined) {
        firstByIndex.set(index, word);
      } else if (seen.text !== word.text) {
        conflictingIndices.add(index);
      }
    }
  }

  return {
    allInOrder,
    firstByIndex,
    conflictingIndices,
    strictlyIncreasing,
    allInts,
  };
}

export function getLaneWordIndex(
  utterances: readonly CombinedUtterance[] | undefined,
  trackId: string,
  sourceId?: string | null,
): LaneWordIndex | null {
  if (!utterances || utterances.length === 0) return null;
  const cache = getUtterancesCache(utterances);
  const src = sourceId ?? null;
  let laneMap = cache.laneIndexes.get(trackId);
  const cachedLane = laneMap?.get(src);
  if (cachedLane) return cachedLane;

  const laneUtterances = cache.byTrackSource.get(trackId)?.get(src);
  if (!laneUtterances || laneUtterances.length === 0) return null;

  const built = buildLaneWordIndex(laneUtterances);
  if (!laneMap) {
    laneMap = new Map();
    cache.laneIndexes.set(trackId, laneMap);
  }
  laneMap.set(src, built);
  return built;
}

function lowerBoundEntries(
  entries: readonly IndexedTranscriptWord[],
  target: number,
): number {
  let lo = 0;
  let hi = entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (entries[mid]!.index < target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

export function laneWordsInOrder(
  utterances: readonly CombinedUtterance[] | undefined,
  trackId: string,
  sourceId?: string | null,
): readonly IndexedTranscriptWord[] {
  return (
    getLaneWordIndex(utterances, trackId, sourceId)?.allInOrder ?? EMPTY_WORDS
  );
}

export function visitFirstWordsInRange(
  lane: LaneWordIndex,
  lo: number,
  hi: number,
  onWord: (index: number, word: TranscriptWordView) => void,
): void {
  if (lane.allInOrder.length === 0) return;

  if (
    lane.allInts &&
    Number.isFinite(lo) &&
    Number.isFinite(hi) &&
    hi >= lo &&
    hi - lo <= 256
  ) {
    const start = Math.ceil(lo);
    const end = Math.floor(hi);
    for (let idx = start; idx <= end; idx += 1) {
      const word = lane.firstByIndex.get(idx);
      if (word !== undefined) onWord(idx, word);
    }
    return;
  }

  if (lane.strictlyIncreasing && Number.isFinite(lo) && Number.isFinite(hi)) {
    if (hi < lo) return;
    const entries = lane.allInOrder;
    for (let i = lowerBoundEntries(entries, lo); i < entries.length; i += 1) {
      const entry = entries[i]!;
      if (entry.index > hi) break;
      onWord(entry.index, entry.word);
    }
    return;
  }

  if (!Number.isNaN(lo) && !Number.isNaN(hi)) {
    if (hi < lo) return;
    for (const [idx, word] of lane.firstByIndex) {
      if (idx >= lo && idx <= hi) {
        onWord(idx, word);
      }
    }
    return;
  }

  // Exact fallback for NaN bounds matching JS `<` / `>` comparisons.
  const seen = new Set<number>();
  for (let i = 0; i < lane.allInOrder.length; i += 1) {
    const { index, word } = lane.allInOrder[i]!;
    if (index < lo || index > hi || seen.has(index)) continue;
    seen.add(index);
    onWord(index, word);
  }
}
