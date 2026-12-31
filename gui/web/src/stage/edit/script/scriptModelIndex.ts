import type { ScriptSelection, ScriptTurn } from "../../../system/scriptPieces";
import type { Selection, TimelineSpan } from "../../../types/project";
import type { ScriptModel, ScriptWordRef } from "./scriptModel";

/** How far a word's time may stray from a stored range edge and still lie inside it. */
export const RANGE_EDGE_SEC = 1e-3;

type MarkIndex = {
  cut: ReadonlySet<string>;
  suggested: ReadonlySet<string>;
};

const markIndexByTurns = new WeakMap<readonly ScriptTurn[], MarkIndex>();

/** Record the exact sets of `cut` and `suggested` mark IDs present in `turns`. */
export function registerTurnMarks(
  turns: readonly ScriptTurn[],
  cut: ReadonlySet<string>,
  suggested: ReadonlySet<string>,
): void {
  markIndexByTurns.set(turns, { cut, suggested });
}

export function getTurnMarks(
  turns: readonly ScriptTurn[],
): MarkIndex | undefined {
  return markIndexByTurns.get(turns);
}

/** Preserve mark membership across turn transforms that do not alter `word.mark`. */
export function inheritTurnMarks(
  fromTurns: readonly ScriptTurn[],
  toTurns: readonly ScriptTurn[],
): void {
  const known = markIndexByTurns.get(fromTurns);
  if (known) markIndexByTurns.set(toTurns, known);
}

/** O(1) mark lookup when `turns` was indexed; returns undefined to trigger linear fallback. */
export function indexedHasMark(
  turns: readonly ScriptTurn[],
  kind: "cut" | "suggested",
  id: string,
): boolean | undefined {
  const index = markIndexByTurns.get(turns);
  if (!index) return undefined;
  return kind === "cut" ? index.cut.has(id) : index.suggested.has(id);
}

export const WORD_SLOT_STRIDE = 0x1000000;
const MAX_INDEXED_TURNS = 0x10000000;

const wordSlotsByTurns = new WeakMap<
  readonly ScriptTurn[],
  Map<string, number | number[]>
>();
const turnsAlias = new WeakMap<readonly ScriptTurn[], readonly ScriptTurn[]>();

const firstWordIndicesCache = new WeakMap<
  readonly ScriptTurn[],
  readonly number[]
>();

/** Share the lazy word-key index and turn-first indices across word-index-preserving transforms. */
export function inheritTurnsWordIndex(
  fromTurns: readonly ScriptTurn[],
  toTurns: readonly ScriptTurn[],
): void {
  if (fromTurns === toTurns) return;
  const root = turnsAlias.get(fromTurns) ?? fromTurns;
  turnsAlias.set(toTurns, root);
  const known = wordSlotsByTurns.get(fromTurns) ?? wordSlotsByTurns.get(root);
  if (known) wordSlotsByTurns.set(toTurns, known);
  const knownFirsts =
    firstWordIndicesCache.get(fromTurns) ?? firstWordIndicesCache.get(root);
  if (knownFirsts) firstWordIndicesCache.set(toTurns, knownFirsts);
}

/** O(1) lookup for an already-built word-key index without forcing a full-transcript build. */
export function getCachedTurnsWordIndex(
  turns: readonly ScriptTurn[],
): ReadonlyMap<string, number | number[]> | null {
  const direct = wordSlotsByTurns.get(turns);
  if (direct) return direct;
  const root = turnsAlias.get(turns);
  if (!root) return null;
  const fromRoot = wordSlotsByTurns.get(root);
  if (fromRoot) wordSlotsByTurns.set(turns, fromRoot);
  return fromRoot ?? null;
}

/** Cached array of `turn.words[0]?.index ?? -1`, inherited across transforms that keep turn/word indices. */
export function firstWordIndicesOf(
  turns: readonly ScriptTurn[],
): readonly number[] {
  const cached = firstWordIndicesCache.get(turns);
  if (cached) return cached;
  const root = turnsAlias.get(turns);
  if (root) {
    const fromRoot = firstWordIndicesCache.get(root);
    if (fromRoot) {
      firstWordIndicesCache.set(turns, fromRoot);
      return fromRoot;
    }
  }
  const built = turns.map((turn) => turn.words[0]?.index ?? -1);
  if (root) firstWordIndicesCache.set(root, built);
  firstWordIndicesCache.set(turns, built);
  return built;
}

function buildTurnsWordIndex(
  turns: readonly ScriptTurn[],
): Map<string, number | number[]> | null {
  if (turns.length >= MAX_INDEXED_TURNS) return null;
  const map = new Map<string, number | number[]>();
  for (let turnAt = 0; turnAt < turns.length; turnAt++) {
    const words = turns[turnAt]!.words;
    if (words.length >= WORD_SLOT_STRIDE) return null;
    for (let wordAt = 0; wordAt < words.length; wordAt++) {
      const key = words[wordAt]!.key;
      if (key === undefined) continue;
      const slot = turnAt * WORD_SLOT_STRIDE + wordAt;
      const prev = map.get(key);
      if (prev === undefined) {
        map.set(key, slot);
      } else if (typeof prev === "number") {
        map.set(key, [prev, slot]);
      } else {
        prev.push(slot);
      }
    }
  }
  return map;
}

/** Lazy word-key -> packed `(turnAt, wordAt)` index for O(|keys|) waiting/struck updates. */
export function getTurnsWordIndex(
  turns: readonly ScriptTurn[],
): ReadonlyMap<string, number | number[]> | null {
  let map = wordSlotsByTurns.get(turns);
  if (map) return map;
  const root = turnsAlias.get(turns);
  if (root) {
    map = wordSlotsByTurns.get(root);
    if (map) {
      wordSlotsByTurns.set(turns, map);
      return map;
    }
  }
  const built = buildTurnsWordIndex(root ?? turns);
  if (!built) return null;
  if (root) wordSlotsByTurns.set(root, built);
  wordSlotsByTurns.set(turns, built);
  return built;
}

type TimedWord = {
  at: number;
  start: number;
  end: number;
  trackId: string;
};

type LaneRun = {
  from: number;
  to: number;
  opens: number;
  ordered: boolean;
  minStart: number;
  maxEnd: number;
  firstTimedAt: number;
  lastTimedAt: number;
};

type TimelineIndex = {
  timedByStart: readonly TimedWord[];
  maxInversion: number;
  runs: readonly LaneRun[];
  allRunsMonotonic: boolean;
  hasNonFinite: boolean;
};

type TimelineCache = {
  isCut: ScriptModel["isCut"];
  timeOf: ScriptModel["timeOf"];
  index: TimelineIndex;
};

const timelineByRefs = new WeakMap<readonly ScriptWordRef[], TimelineCache>();

function buildTimelineIndex(model: ScriptModel): TimelineIndex {
  const { refs, isCut, timeOf } = model;
  const len = refs.length;
  const timedByStart: TimedWord[] = [];
  const runs: LaneRun[] = [];
  let maxInversion = 0;
  let prevTimedStart = Number.NEGATIVE_INFINITY;
  let timedSorted = true;
  let allRunsMonotonic = true;
  let prevRunOpens = Number.NEGATIVE_INFINITY;
  let hasNonFinite = false;

  for (let from = 0, to = 0; from < len; from = to) {
    const firstRef = refs[from];
    if (!firstRef) {
      hasNonFinite = true;
      break;
    }
    const runTrackId = firstRef.trackId;
    const runSourceId = firstRef.sourceId ?? "";
    let opens: number | null = null;
    let ordered = true;
    let prevWordStart = Number.NEGATIVE_INFINITY;
    let minStart = Number.POSITIVE_INFINITY;
    let maxEnd = Number.NEGATIVE_INFINITY;
    let firstTimedAt = -1;
    let lastTimedAt = -1;

    for (to = from; to < len; to++) {
      const ref = refs[to];
      if (!ref) {
        hasNonFinite = true;
        break;
      }
      if (ref.trackId !== runTrackId || (ref.sourceId ?? "") !== runSourceId) {
        break;
      }
      const time = isCut(to) ? null : timeOf(to);
      if (!time) continue;
      const { start, end } = time;
      if (!Number.isFinite(start) || !Number.isFinite(end)) {
        hasNonFinite = true;
        break;
      }
      if (start < prevTimedStart) timedSorted = false;
      prevTimedStart = start;
      if (start - end > maxInversion) maxInversion = start - end;
      timedByStart.push({ at: to, start, end, trackId: ref.trackId });

      if (opens === null) {
        opens = start;
        firstTimedAt = to;
      }
      lastTimedAt = to;
      if (start < prevWordStart - RANGE_EDGE_SEC) ordered = false;
      prevWordStart = start;
      if (start < minStart) minStart = start;
      if (end > maxEnd) maxEnd = end;
    }
    if (hasNonFinite) break;
    if (opens !== null) {
      if (!ordered || opens < prevRunOpens) allRunsMonotonic = false;
      prevRunOpens = opens;
      runs.push({
        from,
        to,
        opens,
        ordered,
        minStart,
        maxEnd,
        firstTimedAt,
        lastTimedAt,
      });
    }
  }
  if (hasNonFinite) {
    return {
      timedByStart: [],
      maxInversion: 0,
      runs: [],
      allRunsMonotonic: false,
      hasNonFinite: true,
    };
  }
  if (!timedSorted) {
    timedByStart.sort((a, b) => a.start - b.start || a.at - b.at);
  }
  return {
    timedByStart,
    maxInversion,
    runs,
    allRunsMonotonic,
    hasNonFinite: false,
  };
}

function getTimelineIndex(model: ScriptModel): TimelineIndex {
  const cached = timelineByRefs.get(model.refs);
  if (
    cached &&
    cached.isCut === model.isCut &&
    cached.timeOf === model.timeOf
  ) {
    return cached.index;
  }
  const index = buildTimelineIndex(model);
  timelineByRefs.set(model.refs, {
    isCut: model.isCut,
    timeOf: model.timeOf,
    index,
  });
  return index;
}

function firstTimedAtOrAfter(words: readonly TimedWord[], sec: number): number {
  let lo = 0;
  let hi = words.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (words[at]!.start < sec) lo = at + 1;
    else hi = at;
  }
  return lo;
}

/** Indexed range lookup matching `rangeSelectionOf` for finite timelines. */
export function indexedRangeSelectionOf(
  model: ScriptModel,
  selection: Extract<Selection, { kind: "range" }>,
): ScriptSelection | null {
  const { intervals, track_ids: tracks } = selection.target;
  if (tracks.length === 0 || intervals.length === 0) return null;
  const index = getTimelineIndex(model);
  if (index.hasNonFinite) return rangeSelectionOfNaive(model, selection);
  const trackSet = new Set(tracks);
  const { timedByStart, maxInversion } = index;
  let first: number | undefined;
  let last: number | undefined;
  for (const r of intervals) {
    if (Number.isNaN(r.start) || Number.isNaN(r.end)) continue;
    const loStart = r.start - RANGE_EDGE_SEC;
    const hiStart = r.end + RANGE_EDGE_SEC + maxInversion;
    const hiEnd = r.end + RANGE_EDGE_SEC;
    for (
      let i = firstTimedAtOrAfter(timedByStart, loStart);
      i < timedByStart.length;
      i++
    ) {
      const w = timedByStart[i]!;
      if (w.start > hiStart) break;
      if (w.end <= hiEnd && trackSet.has(w.trackId)) {
        if (first === undefined || w.at < first) first = w.at;
        if (last === undefined || w.at > last) last = w.at;
      }
    }
  }
  return first === undefined || last === undefined
    ? null
    : { kind: "words", anchor: first, head: last };
}

function rangeSelectionOfNaive(
  model: ScriptModel,
  selection: Extract<Selection, { kind: "range" }>,
): ScriptSelection | null {
  const { intervals, track_ids: tracks } = selection.target;
  let first: number | undefined;
  let last: number | undefined;
  for (let at = 0; at < model.refs.length; at++) {
    const ref = model.refs[at];
    const time = model.timeOf(at);
    if (!ref || !time || model.isCut(at) || !tracks.includes(ref.trackId))
      continue;
    if (
      !intervals.some(
        (r) =>
          time.start >= r.start - RANGE_EDGE_SEC &&
          time.end <= r.end + RANGE_EDGE_SEC,
      )
    )
      continue;
    first ??= at;
    last = at;
  }
  return first === undefined || last === undefined
    ? null
    : { kind: "words", anchor: first, head: last };
}

function runCountsFor(
  model: ScriptModel,
  run: LaneRun,
  lo: number,
  hi: number,
  spanStartEdge: number,
  spanEndEdge: number,
): boolean {
  if (
    (run.firstTimedAt >= lo && run.firstTimedAt <= hi) ||
    (run.lastTimedAt >= lo && run.lastTimedAt <= hi)
  ) {
    return true;
  }
  if (run.firstTimedAt <= hi && run.lastTimedAt >= lo) {
    const endAt = Math.min(run.to - 1, hi);
    for (let at = Math.max(run.from, lo); at <= endAt; at++) {
      if (!model.isCut(at) && model.timeOf(at)) return true;
    }
  }
  if (run.minStart < spanEndEdge && run.maxEnd > spanStartEdge) {
    for (let at = run.from; at < run.to; at++) {
      const time = model.isCut(at) ? null : model.timeOf(at);
      if (time && time.start < spanEndEdge && time.end > spanStartEdge) {
        return true;
      }
    }
  }
  return false;
}

function playsInOrderNaive(
  model: ScriptModel,
  lo: number,
  hi: number,
  span: TimelineSpan,
): boolean {
  const lane = (at: number) => {
    const ref = model.refs[at];
    return ref && `${ref.trackId}:${ref.sourceId ?? ""}`;
  };
  let turn = Number.NEGATIVE_INFINITY;
  for (let from = 0, to = 0; from < model.refs.length; from = to) {
    let counts = false;
    let ordered = true;
    let opens: number | null = null;
    let word = Number.NEGATIVE_INFINITY;
    for (to = from; to < model.refs.length && lane(to) === lane(from); to++) {
      const time = model.isCut(to) ? null : model.timeOf(to);
      if (!time) continue;
      counts ||=
        (to >= lo && to <= hi) ||
        (time.start < span.end - RANGE_EDGE_SEC &&
          time.end > span.start + RANGE_EDGE_SEC);
      ordered &&= time.start >= word - RANGE_EDGE_SEC;
      opens ??= time.start;
      word = time.start;
    }
    if (!counts || opens === null) continue;
    if (!ordered || opens < turn - RANGE_EDGE_SEC) return false;
    turn = opens;
  }
  return true;
}

/** Indexed lane-order check matching `playsInOrder`. */
export function indexedPlaysInOrder(
  model: ScriptModel,
  lo: number,
  hi: number,
  span: TimelineSpan,
): boolean {
  const index = getTimelineIndex(model);
  if (index.hasNonFinite) return playsInOrderNaive(model, lo, hi, span);
  if (index.allRunsMonotonic) return true;
  const spanStartEdge = span.start + RANGE_EDGE_SEC;
  const spanEndEdge = span.end - RANGE_EDGE_SEC;
  let turn = Number.NEGATIVE_INFINITY;
  for (const run of index.runs) {
    if (!runCountsFor(model, run, lo, hi, spanStartEdge, spanEndEdge)) {
      continue;
    }
    if (!run.ordered || run.opens < turn - RANGE_EDGE_SEC) return false;
    turn = run.opens;
  }
  return true;
}

function placesOfNaive(
  model: ScriptModel,
  lo: number,
  hi: number,
): TimelineSpan[] {
  const heard = model.refs
    .flatMap((_ref, at) => {
      const time = model.isCut(at) ? null : model.timeOf(at);
      return time ? [{ ...time, chosen: at >= lo && at <= hi }] : [];
    })
    .sort((a, b) => a.start - b.start);
  const spans: TimelineSpan[] = [];
  let between: TimelineSpan[] = [];
  for (const { start, end, chosen } of heard) {
    const last = spans.at(-1);
    if (!chosen) {
      if (last && start >= last.end - RANGE_EDGE_SEC)
        between.push({ start, end });
      continue;
    }
    const apart = between.some((word) => word.end <= start + RANGE_EDGE_SEC);
    between = [];
    if (last && !apart) last.end = Math.max(last.end, end);
    else spans.push({ start, end });
  }
  return spans;
}

/** Indexed out-of-order span splitting matching `placesOf`. */
export function indexedPlacesOf(
  model: ScriptModel,
  lo: number,
  hi: number,
  minChosenStart: number,
  maxChosenStart: number,
): TimelineSpan[] {
  const index = getTimelineIndex(model);
  if (index.hasNonFinite) return placesOfNaive(model, lo, hi);
  const { timedByStart } = index;
  const spans: TimelineSpan[] = [];
  let minBetweenEnd = Number.POSITIVE_INFINITY;
  for (
    let i = firstTimedAtOrAfter(timedByStart, minChosenStart);
    i < timedByStart.length;
    i++
  ) {
    const w = timedByStart[i]!;
    if (w.start > maxChosenStart) break;
    const chosen = w.at >= lo && w.at <= hi;
    const last = spans.at(-1);
    if (!chosen) {
      if (
        last &&
        w.start >= last.end - RANGE_EDGE_SEC &&
        w.end < minBetweenEnd
      ) {
        minBetweenEnd = w.end;
      }
      continue;
    }
    const apart = minBetweenEnd <= w.start + RANGE_EDGE_SEC;
    minBetweenEnd = Number.POSITIVE_INFINITY;
    if (last && !apart) last.end = Math.max(last.end, w.end);
    else spans.push({ start: w.start, end: w.end });
  }
  return spans;
}
