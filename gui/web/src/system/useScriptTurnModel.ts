import { useMemo } from "react";
import type { FoundHit, TurnMargin } from "./scriptLive";
import {
  continuesSpeaker,
  type FindHit,
  linkCuts,
  overlaps,
  pieceRange,
  piecesOf,
  type ScriptCaret,
  type ScriptSelection,
  type ScriptSpan,
  type ScriptTurn,
  stopsOf,
  withEditing,
} from "./scriptPieces";
import {
  type MarginControl,
  selectionSummaryInTurns,
  spanOf,
} from "./scriptSelection";

export const NO_CARETS: readonly ScriptCaret[] = [];
const NO_NUMBERS: readonly number[] = [];
const NO_FOUND: readonly FoundHit[] = [];

type TurnRangeEntry = { turnAt: number; lo: number; hi: number };

type TurnRangeOrder = {
  ordered: boolean;
  nonEmpty: readonly TurnRangeEntry[];
  his: readonly number[];
};

function buildTurnRangeOrder(
  ranges: readonly { lo: number; hi: number }[],
  piecesByTurn: readonly (readonly unknown[])[],
): TurnRangeOrder {
  const nonEmpty: TurnRangeEntry[] = [];
  const his: number[] = [];
  let ordered = true;
  let prevHi = Number.NEGATIVE_INFINITY;
  for (let turnAt = 0; turnAt < ranges.length; turnAt += 1) {
    if (piecesByTurn[turnAt]!.length === 0) continue;
    const { lo, hi } = ranges[turnAt]!;
    if (lo > hi) continue;
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || lo <= prevHi) {
      ordered = false;
    }
    prevHi = hi;
    nonEmpty.push({ turnAt, lo, hi });
    his.push(hi);
  }
  return { ordered, nonEmpty, his };
}

function findTurnIndex(order: TurnRangeOrder, wordIndex: number): number {
  const { nonEmpty, his } = order;
  let lo = 0;
  let hi = his.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (his[mid]! < wordIndex) lo = mid + 1;
    else hi = mid;
  }
  if (lo >= nonEmpty.length) return -1;
  const entry = nonEmpty[lo]!;
  return wordIndex >= entry.lo ? entry.turnAt : -1;
}

/** For each range, the items that touch it. One shared empty list when none do, so untouched turns keep their props. */
function slicePerRange<T>(
  items: readonly T[],
  ranges: readonly { lo: number; hi: number }[],
  touches: (item: T, lo: number, hi: number) => boolean,
  none: readonly T[],
): (readonly T[])[] {
  if (items.length === 0) return ranges.map(() => none);
  return ranges.map(({ lo, hi }) => {
    const hit = items.filter((item) => touches(item, lo, hi));
    return hit.length > 0 ? hit : none;
  });
}

function slicePointItems<T>(
  items: readonly T[],
  ranges: readonly { lo: number; hi: number }[],
  order: TurnRangeOrder,
  indexOf: (item: T) => number,
  touches: (item: T, lo: number, hi: number) => boolean,
  none: readonly T[],
): (readonly T[])[] {
  if (items.length === 0) return ranges.map(() => none);
  if (!order.ordered || items.length < 2) {
    return slicePerRange(items, ranges, touches, none);
  }
  const out: (T[] | readonly T[])[] = new Array(ranges.length).fill(none);
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i]!;
    const turnAt = findTurnIndex(order, indexOf(item));
    if (turnAt < 0) continue;
    let bucket = out[turnAt];
    if (bucket === none) {
      bucket = [];
      out[turnAt] = bucket;
    }
    (bucket as T[]).push(item);
  }
  return out;
}

type MatchSlot = { turnAt: number; pos: number };
type MatchBucketCache = {
  baseByTurn: readonly (readonly FoundHit[])[];
  slotsByMatch: readonly (MatchSlot | readonly MatchSlot[] | null)[];
};

function buildMatchBucketCache(
  matches: readonly FindHit[],
  ranges: readonly { lo: number; hi: number }[],
  order: TurnRangeOrder,
): MatchBucketCache | null {
  if (matches.length === 0 || !order.ordered) return null;
  const mutableTurns: (FoundHit[] | readonly FoundHit[])[] = new Array(
    ranges.length,
  ).fill(NO_FOUND);
  const slotsByMatch: (MatchSlot | MatchSlot[] | null)[] = new Array(
    matches.length,
  ).fill(null);
  for (let matchAt = 0; matchAt < matches.length; matchAt += 1) {
    const match = matches[matchAt]!;
    const indices = match.indices;
    let firstTurn = -1;
    let extraTurns: Set<number> | null = null;
    for (let j = 0; j < indices.length; j += 1) {
      const turnAt = findTurnIndex(order, indices[j]!);
      if (turnAt < 0) continue;
      if (firstTurn < 0) {
        firstTurn = turnAt;
      } else if (turnAt !== firstTurn) {
        extraTurns ??= new Set([firstTurn]);
        extraTurns.add(turnAt);
      }
    }
    if (firstTurn < 0) continue;
    const baseHit: FoundHit = { ...match, current: false };
    if (!extraTurns) {
      let bucket = mutableTurns[firstTurn];
      if (bucket === NO_FOUND) {
        bucket = [];
        mutableTurns[firstTurn] = bucket;
      }
      const pos = (bucket as FoundHit[]).length;
      (bucket as FoundHit[]).push(baseHit);
      slotsByMatch[matchAt] = { turnAt: firstTurn, pos };
    } else {
      const slots: MatchSlot[] = [];
      for (const turnAt of extraTurns) {
        let bucket = mutableTurns[turnAt];
        if (bucket === NO_FOUND) {
          bucket = [];
          mutableTurns[turnAt] = bucket;
        }
        const pos = (bucket as FoundHit[]).length;
        (bucket as FoundHit[]).push(baseHit);
        slots.push({ turnAt, pos });
      }
      slotsByMatch[matchAt] = slots;
    }
  }
  return { baseByTurn: mutableTurns, slotsByMatch };
}

/** Everything the turns draw, derived from the pane's props. */
export function useScriptTurnModel({
  turns,
  showCutText,
  editing,
  playing,
  struck,
  selection,
  carets,
  matches,
  currentMatch,
  canSeekTurn,
  canSpeaker,
  skipUnsure = false,
}: {
  turns: readonly ScriptTurn[];
  showCutText: boolean;
  editing: ScriptSpan | null | undefined;
  playing: number | readonly number[] | undefined;
  struck: readonly number[];
  selection: ScriptSelection | null;
  carets: readonly ScriptCaret[];
  matches: readonly FindHit[];
  currentMatch: number | undefined;
  canSeekTurn: boolean;
  canSpeaker: boolean;
  skipUnsure?: boolean;
}) {
  const span = useMemo(() => spanOf(selection), [selection]);

  const editStart = editing?.start;
  const editEnd = editing?.end;
  const basePieces = useMemo(
    () => linkCuts(turns.map((turn) => piecesOf(turn.words, showCutText))),
    [turns, showCutText],
  );
  const piecesByTurn = useMemo(
    () =>
      editStart === undefined || editEnd === undefined
        ? basePieces
        : basePieces.map((pieces) =>
            withEditing(pieces, { start: editStart, end: editEnd }),
          ),
    [basePieces, editStart, editEnd],
  );
  const { editTurn, editSlot } = useMemo(() => {
    if (editStart === undefined || editEnd === undefined) {
      return { editTurn: -1, editSlot: null };
    }
    const slots = piecesByTurn.flatMap((pieces, turn) =>
      pieces.flatMap((piece) =>
        piece.kind === "editing"
          ? [{ turn, start: piece.start, end: piece.end }]
          : [],
      ),
    );
    const firstSlot = slots[0];
    const lastSlot = slots.at(-1);
    return {
      editTurn: firstSlot?.turn ?? -1,
      editSlot:
        firstSlot && lastSlot
          ? { start: firstSlot.start, end: lastSlot.end }
          : null,
    };
  }, [piecesByTurn, editStart, editEnd]);
  const { stopsPerTurn, stops, stopPos, ranges, turnOrder, markTurns } =
    useMemo(() => {
      const perTurn = piecesByTurn.map(stopsOf);
      const all = perTurn.flat();
      const marks = new Map<string, Set<number>>();
      piecesByTurn.forEach((pieces, turnIndex) => {
        for (const piece of pieces) {
          if (piece.kind === "cut" || piece.kind === "suggestion") {
            const name = `${piece.kind}:${piece.id}`;
            marks.set(name, (marks.get(name) ?? new Set()).add(turnIndex));
          }
        }
      });
      const builtRanges = piecesByTurn.map(pieceRange);
      return {
        stopsPerTurn: perTurn,
        stops: all,
        stopPos: new Map(all.map((stop, at) => [stop.start, at])),
        ranges: builtRanges,
        turnOrder: buildTurnRangeOrder(builtRanges, piecesByTurn),
        markTurns: marks,
      };
    }, [piecesByTurn]);
  const { margin, marginAt } = useMemo(() => {
    const byTurn = new Map<string, TurnMargin>();
    const byStop = new Map<number, string>();
    turns.forEach((turn, turnIndex) => {
      if (continuesSpeaker(turn, turns[turnIndex - 1])) return;
      const controls: MarginControl[] = [
        ...(canSpeaker ? (["speaker"] as const) : []),
        ...(canSeekTurn ? (["time"] as const) : []),
      ];
      const first = stopsPerTurn[turnIndex]?.[0]?.start;
      if (controls.length === 0 || first === undefined) return;
      const at = stopPos.get(first) ?? 0;
      byTurn.set(turn.id, {
        controls,
        first,
        before: at > 0 ? stops[at - 1]?.start : undefined,
      });
      byStop.set(first, turn.id);
    });
    return { margin: byTurn, marginAt: byStop };
  }, [turns, stopsPerTurn, stops, stopPos, canSpeaker, canSeekTurn]);
  const unsure = useMemo(() => {
    if (skipUnsure) return 0;
    let sum = 0;
    for (let t = 0; t < turns.length; t++) {
      const { words } = turns[t]!;
      for (let w = 0; w < words.length; w++) {
        if (words[w]!.lowConfidence) sum++;
      }
    }
    return sum;
  }, [turns, skipUnsure]);

  const playingList = useMemo(
    () =>
      playing === undefined
        ? NO_NUMBERS
        : typeof playing === "number"
          ? [playing]
          : playing,
    [playing],
  );
  const playingByTurn = useMemo(
    () =>
      slicePointItems(
        playingList,
        ranges,
        turnOrder,
        (index) => index,
        (index, lo, hi) => index >= lo && index <= hi,
        NO_NUMBERS,
      ),
    [playingList, ranges, turnOrder],
  );
  const struckByTurn = useMemo(
    () =>
      slicePointItems(
        struck,
        ranges,
        turnOrder,
        (index) => index,
        (index, lo, hi) => index >= lo && index <= hi,
        NO_NUMBERS,
      ),
    [struck, ranges, turnOrder],
  );
  const selectionByTurn = useMemo(
    () => ranges.map(({ lo, hi }) => (overlaps(span, lo, hi) ? span : null)),
    [span, ranges],
  );
  const ownCaret = useMemo(
    () => carets.find((caret) => caret.person === undefined)?.before,
    [carets],
  );
  const caretsByTurn = useMemo(
    () =>
      slicePointItems(
        carets,
        ranges,
        turnOrder,
        (caret) => caret.before,
        (caret, lo, hi) => caret.before >= lo && caret.before <= hi,
        NO_CARETS,
      ),
    [carets, ranges, turnOrder],
  );
  const matchBuckets = useMemo(
    () => buildMatchBucketCache(matches, ranges, turnOrder),
    [matches, ranges, turnOrder],
  );
  const emptyFoundByTurn = useMemo(() => ranges.map(() => NO_FOUND), [ranges]);
  const foundByTurn = useMemo(() => {
    if (matches.length === 0) return emptyFoundByTurn;
    if (!matchBuckets) {
      return slicePerRange(
        matches.map((match, at) => ({
          ...match,
          current: at === currentMatch,
        })),
        ranges,
        (match, lo, hi) =>
          match.indices.some((index) => index >= lo && index <= hi),
        NO_FOUND,
      );
    }
    if (
      currentMatch === undefined ||
      currentMatch < 0 ||
      currentMatch >= matches.length
    ) {
      return matchBuckets.baseByTurn;
    }
    const slotOrSlots = matchBuckets.slotsByMatch[currentMatch];
    if (!slotOrSlots) return matchBuckets.baseByTurn;
    const result = matchBuckets.baseByTurn.slice();
    const applySlot = ({ turnAt, pos }: MatchSlot) => {
      const copy = result[turnAt]!.slice();
      copy[pos] = { ...copy[pos]!, current: true };
      result[turnAt] = copy;
    };
    if (Array.isArray(slotOrSlots)) {
      for (let i = 0; i < slotOrSlots.length; i += 1) {
        applySlot(slotOrSlots[i]!);
      }
    } else {
      applySlot(slotOrSlots as MatchSlot);
    }
    return result;
  }, [matches, currentMatch, ranges, matchBuckets, emptyFoundByTurn]);
  const summary = useMemo(
    () => selectionSummaryInTurns(piecesByTurn, ranges, selection),
    [piecesByTurn, ranges, selection],
  );

  return {
    span,
    piecesByTurn,
    editTurn,
    editSlot,
    stops,
    stopPos,
    ranges,
    markTurns,
    margin,
    marginAt,
    unsure,
    playingList,
    playingByTurn,
    struckByTurn,
    selectionByTurn,
    ownCaret,
    caretsByTurn,
    foundByTurn,
    summary,
  };
}
