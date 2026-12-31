import { joinWords, SENTENCE_END } from "../utils/wordSpacing";
import {
  pieceEnd,
  pieceStart,
  piecesOf,
  type ScriptPiece,
  type ScriptSelection,
  type ScriptSpan,
  type ScriptStop,
  type ScriptTurn,
  type ScriptWord,
  type WordsSelection,
} from "./scriptPieces";

type NavKey =
  "ArrowLeft" | "ArrowRight" | "ArrowUp" | "ArrowDown" | "Home" | "End";

export const isNavKey = (key: string): key is NavKey =>
  key === "ArrowLeft" ||
  key === "ArrowRight" ||
  key === "ArrowUp" ||
  key === "ArrowDown" ||
  key === "Home" ||
  key === "End";

export const isLeftKey = (key: string) => key === "ArrowLeft";

export const isVerticalKey = (key: string) =>
  key === "ArrowUp" || key === "ArrowDown";

/** One place back (Left) or on (Right); the other keys have no horizontal step. */
export function horizontalStep(key: string): -1 | 1 | null {
  return key === "ArrowRight" ? 1 : key === "ArrowLeft" ? -1 : null;
}

/** Where one place sits on screen, in any one coordinate space. */
export type StopRect = {
  top: number;
  bottom: number;
  left: number;
  right: number;
};

/**
 * Where one place sits: a rect for each line it occupies, in reading order.
 * A suggested run that wraps has several.
 */
export type StopRects = readonly StopRect[];

/** The screen position of every stop (null when it is not drawn) and the column a vertical run of moves keeps. */
export type Vertical = {
  rects: readonly (StopRects | null)[];
  goalX: number;
};

/** An edge of a words selection. */
export type HandleEdge = "start" | "end";

export type Navigation = {
  /** The place that takes focus, as a position in `stops`. */
  to: number;
  /** A plain move: the caret now sits before this word. */
  caret?: number;
  /** A Shift move: the selection now runs from its anchor to this head. */
  selection?: WordsSelection;
};

/** The words a selection covers, or null when it is a cut, a suggestion or nothing. */
export function spanOf(
  selection: ScriptSelection | null | undefined,
): ScriptSpan | null {
  if (selection?.kind !== "words") return null;
  return {
    start: Math.min(selection.anchor, selection.head),
    end: Math.max(selection.anchor, selection.head),
  };
}

/**
 * The sentence around word `index`: back to the word after the previous one
 * that ends a sentence (`SENTENCE_END`), on to the next such word. A turn with no
 * terminal punctuation is one sentence. Null when no word has that index.
 */
export function sentenceSpan(
  words: readonly ScriptWord[],
  index: number,
): ScriptSpan | null {
  const at = words.findIndex((word) => word.index === index);
  const currentWord = words[at];
  if (at < 0 || !currentWord) return null;
  let first = at;
  while (first > 0) {
    const prev = words[first - 1];
    if (!prev || SENTENCE_END.test(prev.text)) break;
    first -= 1;
  }
  let last = at;
  while (last < words.length - 1) {
    const curr = words[last];
    if (!curr || SENTENCE_END.test(curr.text)) break;
    last += 1;
  }
  const firstWord = words[first] ?? currentWord;
  const lastWord = words[last] ?? currentWord;
  return { start: firstWord.index, end: lastWord.index };
}

/**
 * The selection a Shift move or a Shift-click makes: the anchor stays and the
 * head lands on the far edge of the place it reaches in the direction of
 * travel, so a pill or a suggested run is taken whole. A head that falls on
 * the anchor's own place stays on the anchor, so the way back shrinks.
 */
export function extendTo(
  anchor: number,
  reached: Pick<ScriptStop, "start" | "end">,
): WordsSelection {
  const head =
    reached.end < anchor
      ? reached.start
      : reached.start > anchor
        ? reached.end
        : anchor;
  return { kind: "words", anchor, head };
}

const centreY = (r: StopRect) => (r.top + r.bottom) / 2;

/**
 * The place one line up or down that sits nearest the column `goalX`, leaving
 * from the first line of a wrapped place going up and its last going down.
 * Places whose centres lie within half a place's height of each other share a
 * line, and a wrapped place can be reached on any of its lines. Null when
 * there is no line in that direction.
 */
export function verticalStop(
  rects: readonly (StopRects | null)[],
  at: number,
  direction: -1 | 1,
  goalX: number,
): number | null {
  const lines = rects[at];
  const here = lines && (direction > 0 ? lines[lines.length - 1] : lines[0]);
  if (!here) return null;
  const tolerance = (here.bottom - here.top) / 2;
  const reachable = rects.flatMap((fragments, index) =>
    index === at || !fragments
      ? []
      : fragments
          .filter(
            (rect) => direction * (centreY(rect) - centreY(here)) > tolerance,
          )
          .map((rect) => ({ rect, index })),
  );
  if (reachable.length === 0) return null;
  const nearest = reachable.reduce((best, line) =>
    direction * centreY(line.rect) < direction * centreY(best.rect)
      ? line
      : best,
  );
  const sameLine = reachable.filter(
    ({ rect }) => Math.abs(centreY(rect) - centreY(nearest.rect)) <= tolerance,
  );
  const gap = ({ rect }: (typeof sameLine)[number]) =>
    goalX < rect.left
      ? rect.left - goalX
      : goalX > rect.right
        ? goalX - rect.right
        : 0;
  return sameLine.reduce((best, line) => (gap(line) < gap(best) ? line : best))
    .index;
}

const outside = (low: number, high: number, at: number) =>
  at < low ? low - at : at > high ? at - high : 0;

export type SnapCaps = { x: number; y: number };

export function snapCaps(rootPx: number): SnapCaps {
  return { x: 0.75 * rootPx, y: rootPx };
}

export function nearestWordWithin(
  rects: readonly (StopRects | null)[],
  isWord: (index: number) => boolean,
  x: number,
  y: number,
  caps: SnapCaps,
): number | null {
  const near = rects
    .flatMap((fragments, index) =>
      (fragments ?? []).map((rect) => ({
        index,
        dy: outside(rect.top, rect.bottom, y),
        dx: outside(rect.left, rect.right, x),
      })),
    )
    .filter(({ dx, dy }) => dx <= caps.x && dy <= caps.y);
  if (near.length === 0) return null;
  const best = near.reduce((a, b) =>
    b.dy < a.dy ||
    (b.dy === a.dy && (b.dx < a.dx || (b.dx === a.dx && b.index < a.index)))
      ? b
      : a,
  );
  return isWord(best.index) ? best.index : null;
}

/**
 * Find the word nearest a client point (x, y) inside `body`, snapping within
 * `snapCaps(rootPx)` and ignoring points over turn margins.
 */
export function snapWordAt(
  body: HTMLElement,
  rects: readonly (StopRects | null)[],
  stops: readonly ScriptStop[],
  x: number,
  y: number,
): number | null {
  const origin = body.getBoundingClientRect();
  const root =
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize) ||
    16;
  const dx = body.scrollLeft - origin.left;
  const dy = body.scrollTop - origin.top;
  const margins: StopRects[] = [];
  for (const row of body.querySelectorAll<HTMLElement>(".sys-script-margin")) {
    const r = row.getBoundingClientRect();
    if (r.height <= 0) continue;
    margins.push([
      {
        left: r.left + dx,
        right: r.right + dx,
        top: r.top + dy,
        bottom: r.bottom + dy,
      },
    ]);
  }
  const at = nearestWordWithin(
    [...rects, ...margins],
    (i) => stops[i]?.kind === "word",
    x - origin.left + body.scrollLeft,
    y - origin.top + body.scrollTop,
    snapCaps(root),
  );
  return at === null ? null : (stops[at]?.start ?? null);
}

/**
 * The place nearest a point: first by distance from its line, then along the
 * line, over every line a wrapped place occupies. Null when nothing is drawn.
 */
export function nearestStop(
  rects: readonly (StopRects | null)[],
  x: number,
  y: number,
): number | null {
  const scored = rects.flatMap((fragments, index) =>
    (fragments ?? []).map((rect) => ({
      index,
      dy: outside(rect.top, rect.bottom, y),
      dx: outside(rect.left, rect.right, x),
    })),
  );
  if (scored.length === 0) return null;
  return scored.reduce((best, item) =>
    item.dy < best.dy || (item.dy === best.dy && item.dx < best.dx)
      ? item
      : best,
  ).index;
}

/**
 * Where a navigation key takes the keyboard. A plain key moves the caret to
 * the place it reaches. With Shift the selection grows from its real anchor,
 * which is where the move began when nothing was selected. Up and Down need
 * `vertical`, the stops' screen positions. Null when the key changes nothing.
 */
export function navigate(
  stops: readonly ScriptStop[],
  at: number,
  key: NavKey,
  shift: boolean,
  selection: ScriptSelection | null | undefined,
  vertical?: Vertical,
): Navigation | null {
  if (stops.length === 0 || at < 0 || at >= stops.length) return null;
  const forward = key === "ArrowRight" || key === "End" || key === "ArrowDown";
  const to = (() => {
    switch (key) {
      case "ArrowRight":
        return Math.min(stops.length - 1, at + 1);
      case "ArrowLeft":
        return Math.max(0, at - 1);
      case "ArrowUp":
      case "ArrowDown":
        return vertical
          ? verticalStop(
              vertical.rects,
              at,
              key === "ArrowDown" ? 1 : -1,
              vertical.goalX,
            )
          : null;
      case "Home":
        return 0;
      case "End":
        return stops.length - 1;
    }
  })();
  if (to === null) return null;
  const targetStop = stops[to];
  const currentStop = stops[at];
  if (!targetStop || !currentStop) return null;
  if (!shift) {
    return to === at ? null : { to, caret: targetStop.start };
  }
  const anchor =
    selection?.kind === "words"
      ? selection.anchor
      : forward
        ? currentStop.start
        : currentStop.end;
  const next = extendTo(anchor, targetStop);
  if (
    selection?.kind === "words" &&
    selection.anchor === next.anchor &&
    selection.head === next.head
  ) {
    return null;
  }
  return { to, selection: next };
}

const positionOf = (stops: readonly ScriptStop[], word: number) =>
  stops.findIndex((stop) => stop.start <= word && word <= stop.end);

/**
 * A words selection with one edge moved onto `target`. The edges never cross:
 * the start stops on the last place and the end on the first. The direction
 * of the selection, anchor before head or after, is kept. Null when nothing
 * changes or the selection is not a run of words.
 */
export function dragEdge(
  stops: readonly ScriptStop[],
  selection: ScriptSelection | null | undefined,
  edge: HandleEdge,
  target: Pick<ScriptStop, "start" | "end">,
): WordsSelection | null {
  const span = spanOf(selection);
  if (selection?.kind !== "words" || !span) return null;
  const last = stops[positionOf(stops, span.end)];
  const first = stops[positionOf(stops, span.start)];
  const start =
    edge === "start"
      ? Math.min(target.start, last?.start ?? span.end)
      : span.start;
  const end =
    edge === "end" ? Math.max(target.end, first?.end ?? span.start) : span.end;
  if (start === span.start && end === span.end) return null;
  return selection.anchor <= selection.head
    ? { kind: "words", anchor: start, head: end }
    : { kind: "words", anchor: end, head: start };
}

/** `dragEdge` onto the place a step away from the edge's own place. */
export function stepEdge(
  stops: readonly ScriptStop[],
  selection: ScriptSelection | null | undefined,
  edge: HandleEdge,
  step: -1 | 1,
): WordsSelection | null {
  const span = spanOf(selection);
  if (!span || stops.length === 0) return null;
  const at = positionOf(stops, edge === "start" ? span.start : span.end);
  if (at < 0) return null;
  const to = Math.min(stops.length - 1, Math.max(0, at + step));
  const target = stops[to];
  return target ? dragEdge(stops, selection, edge, target) : null;
}

export type MarginControl = "speaker" | "time";

type MarginMove =
  { kind: "control"; at: number } | { kind: "text" } | { kind: "before" };

/**
 * A key pressed on a turn's margin controls. Up and Down walk the controls,
 * Right goes back into the turn's words and Left leaves for the turn before.
 */
export function marginStep(
  controls: readonly MarginControl[],
  at: number,
  key: string,
): MarginMove | null {
  switch (key) {
    case "ArrowDown":
      return at + 1 < controls.length ? { kind: "control", at: at + 1 } : null;
    case "ArrowUp":
      return at > 0 ? { kind: "control", at: at - 1 } : null;
    case "ArrowRight":
      return { kind: "text" };
    case "ArrowLeft":
      return { kind: "before" };
    default:
      return null;
  }
}

function summarizeMatchedSelection(
  turnPieces: readonly (readonly ScriptPiece[])[],
  ranges: readonly { lo: number; hi: number }[] | null,
  selection: ScriptSelection | null | undefined,
): string {
  if (!selection) return "";
  if (selection.kind === "cut") {
    for (let t = 0; t < turnPieces.length; t += 1) {
      for (const piece of turnPieces[t]!) {
        if (piece.kind === "cut" && piece.id === selection.id) {
          return `Cut selected, ${piece.removed} removed`;
        }
      }
    }
    return "";
  }
  if (selection.kind === "suggestion") {
    for (let t = 0; t < turnPieces.length; t += 1) {
      for (const piece of turnPieces[t]!) {
        if (piece.kind === "suggestion" && piece.id === selection.id) {
          return `Suggested cut selected: ${piece.text}`;
        }
      }
    }
    return "";
  }
  const span = spanOf(selection);
  if (!span) return "";
  let seamStops = 0;
  const words: string[] = [];
  for (let t = 0; t < turnPieces.length; t += 1) {
    if (ranges) {
      const r = ranges[t];
      if (!r || r.hi < span.start || r.lo > span.end) continue;
    }
    const pieces = turnPieces[t]!;
    for (let p = 0; p < pieces.length; p += 1) {
      const piece = pieces[p]!;
      if (pieceEnd(piece) < span.start || pieceStart(piece) > span.end)
        continue;
      switch (piece.kind) {
        case "word":
          words.push(piece.word.text);
          break;
        case "muted":
          for (const w of piece.words) {
            if (w.index >= span.start && w.index <= span.end) {
              words.push(w.text);
            }
          }
          break;
        case "cut":
          if (piece.seamOnly) {
            seamStops += 1;
          } else {
            words.push(`cut ${piece.words}`);
          }
          break;
        case "suggestion":
          words.push(piece.text);
          break;
        case "editing":
          break;
      }
    }
  }
  const shown = words.length > 12 ? [...words.slice(0, 12), "..."] : words;
  const count = span.end - span.start + 1 - seamStops;
  if (count === 0) return "";
  return `${count} ${count === 1 ? "word" : "words"} selected: ${joinWords(shown)}`;
}

/** What a polite live region says when the selection changes. Empty for nothing selected. */
export function selectionSummary(
  pieces: readonly ScriptPiece[],
  selection: ScriptSelection | null | undefined,
): string {
  return summarizeMatchedSelection([pieces], null, selection);
}

/** Turn-partitioned variant of `selectionSummary` avoiding `piecesByTurn.flat()`. */
export function selectionSummaryInTurns(
  piecesByTurn: readonly (readonly ScriptPiece[])[],
  ranges: readonly { lo: number; hi: number }[],
  selection: ScriptSelection | null | undefined,
): string {
  return summarizeMatchedSelection(piecesByTurn, ranges, selection);
}

/**
 * One track's share of a words selection. A span that crosses a speaker
 * change covers each speaker's words on that speaker's track, so the host
 * writes one store selection per entry. `startIndex` and `endIndex` are the
 * pane's window indices of that track's first and last word inside the span;
 * `first` and `last` are those words' `key`s, which the host maps back to
 * `trackId:sourceId:wordIndex`. A track's words inside a span are contiguous
 * on that track, even when another speaker's turn sits between two of its
 * turns. Cut, suggested and muted words are counted: the pane's drag takes a
 * pill or a run whole, and a cut word is still a word of the track.
 */
export type ScriptTrackSpan = {
  speakerId: string;
  startIndex: number;
  endIndex: number;
  first: string | undefined;
  last: string | undefined;
  /** Turns the track's words in the span sit in, in reading order. */
  turnIds: readonly string[];
};

export function trackSpans(
  turns: readonly ScriptTurn[],
  span: ScriptSpan | null,
): ScriptTrackSpan[] {
  if (!span) return [];
  const bySpeaker = new Map<string, ScriptTrackSpan & { turnIds: string[] }>();
  for (const turn of turns) {
    for (const word of turn.words) {
      if (word.index < span.start || word.index > span.end) continue;
      const found = bySpeaker.get(turn.speakerId);
      if (!found) {
        bySpeaker.set(turn.speakerId, {
          speakerId: turn.speakerId,
          startIndex: word.index,
          endIndex: word.index,
          first: word.key,
          last: word.key,
          turnIds: [turn.id],
        });
        continue;
      }
      found.endIndex = word.index;
      found.last = word.key;
      if (found.turnIds[found.turnIds.length - 1] !== turn.id) {
        found.turnIds.push(turn.id);
      }
    }
  }
  return [...bySpeaker.values()];
}

/**
 * What a copy of the selection puts on the clipboard: the words as the pane
 * shows them. A collapsed cut is a pill and gives nothing; with the cut text
 * showing, its struck words are text and are copied. A turn is a line.
 * Empty for a cut, a suggestion or nothing selected.
 */
export function selectionText(
  turns: readonly ScriptTurn[],
  selection: ScriptSelection | null | undefined,
  showCutText: boolean,
): string {
  const span = spanOf(selection);
  if (!span) return "";
  return turns
    .map((turn) =>
      joinWords(
        piecesOf(turn.words, showCutText).flatMap((piece) => {
          if (pieceEnd(piece) < span.start || pieceStart(piece) > span.end) {
            return [];
          }
          switch (piece.kind) {
            case "word":
              return [piece.word.text];
            case "muted":
              return piece.words
                .filter((w) => w.index >= span.start && w.index <= span.end)
                .map((w) => w.text);
            case "suggestion":
              return [piece.text];
            default:
              return [];
          }
        }),
      ),
    )
    .filter((line) => line !== "")
    .join("\n");
}
