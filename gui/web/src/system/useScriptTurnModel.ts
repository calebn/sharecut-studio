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
  const { stopsPerTurn, stops, stopPos, ranges, markTurns } = useMemo(() => {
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
    return {
      stopsPerTurn: perTurn,
      stops: all,
      stopPos: new Map(all.map((stop, at) => [stop.start, at])),
      ranges: piecesByTurn.map(pieceRange),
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
      slicePerRange(
        playingList,
        ranges,
        (index, lo, hi) => index >= lo && index <= hi,
        NO_NUMBERS,
      ),
    [playingList, ranges],
  );
  const struckByTurn = useMemo(
    () =>
      slicePerRange(
        struck,
        ranges,
        (index, lo, hi) => index >= lo && index <= hi,
        NO_NUMBERS,
      ),
    [struck, ranges],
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
      slicePerRange(
        carets,
        ranges,
        (caret, lo, hi) => caret.before >= lo && caret.before <= hi,
        NO_CARETS,
      ),
    [carets, ranges],
  );
  const foundByTurn = useMemo(
    () =>
      matches.length === 0
        ? ranges.map(() => NO_FOUND)
        : slicePerRange(
            matches.map((match, at) => ({
              ...match,
              current: at === currentMatch,
            })),
            ranges,
            (match, lo, hi) =>
              match.indices.some((index) => index >= lo && index <= hi),
            NO_FOUND,
          ),
    [matches, currentMatch, ranges],
  );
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
