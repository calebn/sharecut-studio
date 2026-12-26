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
  selectionSummary,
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
      basePieces.map((pieces) =>
        withEditing(
          pieces,
          editStart === undefined || editEnd === undefined
            ? null
            : { start: editStart, end: editEnd },
        ),
      ),
    [basePieces, editStart, editEnd],
  );
  const { editTurn, editSlot } = useMemo(() => {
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
  }, [piecesByTurn]);
  const { stops, stopPos, ranges, markTurns } = useMemo(() => {
    const all = piecesByTurn.flatMap(stopsOf);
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
      const first = stopsOf(piecesByTurn[turnIndex] ?? [])[0]?.start;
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
  }, [turns, piecesByTurn, stops, stopPos, canSpeaker, canSeekTurn]);
  const unsure = useMemo(
    () =>
      turns.reduce(
        (sum, turn) => sum + turn.words.filter((w) => w.lowConfidence).length,
        0,
      ),
    [turns],
  );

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
      slicePerRange(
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
    () => selectionSummary(piecesByTurn.flat(), selection),
    [piecesByTurn, selection],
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
