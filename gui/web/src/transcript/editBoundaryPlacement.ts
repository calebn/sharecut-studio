import type { EditBoundaryView } from "../types/project";

/** Flattened word clock used only for placing boundary glyphs. */
export type PlacementWord = {
  timelineStart: number;
  timelineEnd: number;
};

export type PlacementTurn = {
  trackId: string;
  words: PlacementWord[];
};

export type BoundaryPlacement = {
  boundary: EditBoundaryView;
  turnIndex: number;
  /** -1 = before the first word of the turn; otherwise after that word index. */
  afterWordIndex: number;
};

/** When a turn's first-heard word starts. A turn with no words precedes every join. */
function turnStart(turn: PlacementTurn): number {
  if (turn.words.length === 0) return Number.NEGATIVE_INFINITY;
  let min = Number.POSITIVE_INFINITY;
  for (const word of turn.words) {
    if (word.timelineStart < min) min = word.timelineStart;
  }
  return min;
}

/**
 * For each position, the smallest value from there to the end. It never falls
 * from left to right, so `lastAtOrBefore` can search it.
 */
function smallestFrom(values: readonly number[]): number[] {
  const out = new Array<number>(values.length);
  let min = Number.POSITIVE_INFINITY;
  for (let i = values.length - 1; i >= 0; i--) {
    if (values[i]! < min) min = values[i]!;
    out[i] = min;
  }
  return out;
}

/** The last position whose own value is at or before `limit`, or -1. Values need not be in order. */
function lastAtOrBefore(smallest: readonly number[], limit: number): number {
  let lo = 0;
  let hi = smallest.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (smallest[at]! <= limit) lo = at + 1;
    else hi = at;
  }
  return lo - 1;
}

/**
 * Place every edit boundary once in the transcript flow.
 *
 * 1. Pick the last turn on that track whose start is ≤ join time (precedes or
 *    contains the join). If none, pin to the first turn on that track.
 * 2. Within the turn, put the glyph after the last word whose end is ≤ join
 *    (or before the first word when the join is earlier than all words).
 *
 * Both are searches, not scans: one speaker alone is a single turn that holds
 * every word, and a long episode has thousands of boundaries.
 */
export function placeEditBoundaries(
  turns: readonly PlacementTurn[],
  boundaries: readonly EditBoundaryView[],
): BoundaryPlacement[] {
  if (boundaries.length === 0) {
    return [];
  }
  const turnsOfTrack = new Map<string, number[]>();
  for (const [turnIndex, turn] of turns.entries()) {
    const own = turnsOfTrack.get(turn.trackId);
    if (own) own.push(turnIndex);
    else turnsOfTrack.set(turn.trackId, [turnIndex]);
  }
  const startsOfTrack = new Map<string, number[]>();
  const startsOf = (trackId: string, own: readonly number[]) => {
    let starts = startsOfTrack.get(trackId);
    if (!starts) {
      starts = smallestFrom(own.map((at) => turnStart(turns[at]!)));
      startsOfTrack.set(trackId, starts);
    }
    return starts;
  };
  const endsOfTurn = new Map<number, number[]>();
  const endsOf = (turnIndex: number) => {
    let ends = endsOfTurn.get(turnIndex);
    if (!ends) {
      ends = smallestFrom(turns[turnIndex]!.words.map((w) => w.timelineEnd));
      endsOfTurn.set(turnIndex, ends);
    }
    return ends;
  };
  const out: BoundaryPlacement[] = [];
  for (const boundary of boundaries) {
    const own = turnsOfTrack.get(boundary.track_id);
    if (!own) continue;
    const join = boundary.timeline_join_sec;
    const at = lastAtOrBefore(startsOf(boundary.track_id, own), join + 1e-3);
    const turnIndex = own[Math.max(at, 0)]!;
    const afterWordIndex = lastAtOrBefore(endsOf(turnIndex), join + 0.05);
    out.push({ boundary, turnIndex, afterWordIndex });
  }

  out.sort(
    (a, b) =>
      a.turnIndex - b.turnIndex ||
      a.afterWordIndex - b.afterWordIndex ||
      a.boundary.timeline_join_sec - b.boundary.timeline_join_sec,
  );
  return out;
}

/** turnIndex → afterWordIndex → boundaries (stable for render). */
export function indexBoundaryPlacements(
  placements: readonly BoundaryPlacement[],
): Map<number, Map<number, EditBoundaryView[]>> {
  const byTurn = new Map<number, Map<number, EditBoundaryView[]>>();
  for (const p of placements) {
    let byWord = byTurn.get(p.turnIndex);
    if (!byWord) {
      byWord = new Map();
      byTurn.set(p.turnIndex, byWord);
    }
    const list = byWord.get(p.afterWordIndex) ?? [];
    list.push(p.boundary);
    byWord.set(p.afterWordIndex, list);
  }
  return byTurn;
}
