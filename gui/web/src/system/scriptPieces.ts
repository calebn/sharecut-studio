import { TRANSCRIPT_SUSPECT_HALLUCINATION_TIP } from "../transcript/transcriptModeCopy";
import { joinWords, spaceBetween } from "../utils/wordSpacing";
import type { PersonData } from "./personData";
import { formatSeconds } from "./seconds";

/**
 * What an edit has done to a word. A cut and a suggestion carry the id of the
 * edit, so two neighbouring ones stay two. A cut carries the seconds it
 * removed, which the host measures (pauses inside a cut count), so the pill
 * never sums word lengths.
 */
export type ScriptMark =
  | { kind: "cut"; id: string; seconds: number; seamOnly?: true }
  | { kind: "suggested"; id: string }
  | { kind: "muted" };

export type ScriptWord = {
  /** Position in the window of turns the pane was given. Selections, carets and callbacks use it. */
  index: number;
  /**
   * The host's stable name for the word, for example "trackId:sourceId:wordIndex".
   * The pane never reads it. It lets the host map an index back to the store.
   */
  key?: string;
  /** The word with its punctuation: "Hello,". */
  text: string;
  mark?: ScriptMark;
  lowConfidence?: boolean;
  /** The pipeline found no matching speech under the word. Marked apart from `lowConfidence`; it is not counted or walked. */
  hallucination?: boolean;
  /** A person or agent set the word's suppression directly; the automatic pass leaves it alone. */
  locked?: boolean;
  /** Ignored or suppressed in the transcript: unfindable even if a pending suggestion paints over `mark`. */
  muted?: boolean;
  /** Just brought back: a static highlight that clears on the next action. */
  restored?: boolean;
  waiting?: "cut" | "mute";
  waitingSuggestion?: boolean;
  /** Where another person's cursor or selection finds this word (a `data-presence-anchor` id). */
  anchor?: string;
};

export type ScriptTurn = {
  id: string;
  /** Who speaks. Two turns by one speaker id merge; names can repeat. */
  speakerId: string;
  speaker: PersonData;
  /** Where the turn starts, "12:04". */
  time: string;
  /** Seconds since the previous turn ended, measured by the host. Under 2 s and the same speaker id, the name is not repeated. */
  pauseBefore?: number;
  words: readonly ScriptWord[];
  /**
   * A line whose words are not known yet: the character count of each word it
   * will show. The pane draws one bar per count and no words, so the line
   * cannot be tapped, selected, found or reached by Tab.
   */
  settling?: readonly number[];
  trackMuted?: true;
};

export const TRACK_MUTED_NOTE = "(muted)";

/** The first word of a name, with its number: "Speaker 1" and "Speaker 2" stay apart. */
export const firstName = (name: string) =>
  /^\S+(\s+\d+(?!\S))?/.exec(name)?.[0] ?? name;

export function turnAttributes(turn: ScriptTurn) {
  return {
    "aria-label": `${firstName(turn.speaker.name)}${turn.trackMuted ? ` ${TRACK_MUTED_NOTE}` : ""}, ${turn.time}`,
    "data-track-muted": turn.trackMuted ? "" : undefined,
  };
}

export function speakerButtonLabel(turn: ScriptTurn) {
  return `${turn.speaker.name}${turn.trackMuted ? ` ${TRACK_MUTED_NOTE}` : ""}, change speaker`;
}

/** One bar per word of a settling line, keyed by where it starts in the line. */
export function settlingBars(
  counts: readonly number[],
): { key: number; chars: number }[] {
  let offset = 0;
  return counts.map((chars) => {
    const bar = { key: offset, chars };
    offset += chars;
    return bar;
  });
}

/** Words `start` to `end`, both included. */
export type ScriptSpan = { start: number; end: number };

/** The words of one Find hit, ascending. Gaps are another transcript's words, which the hit does not cover. */
export type FindHit = { indices: readonly [number, ...number[]] };

/**
 * What is selected. One thing at a time: a run of words, one cut or one
 * suggestion. `anchor` stays put and `head` moves, so Shift+Left after
 * Shift+Right shrinks instead of flipping.
 */
export type ScriptSelection =
  | { kind: "words"; anchor: number; head: number }
  | { kind: "cut"; id: string }
  | { kind: "suggestion"; id: string };

export type WordsSelection = Extract<ScriptSelection, { kind: "words" }>;

/** A caret sits before word `before`. Without a person it is your own. */
export type ScriptCaret = { before: number; person?: PersonData };

export type ScriptStatus =
  | { kind: "ready" }
  | { kind: "loading"; elapsedMs?: number; onRetry?: () => void }
  /** `onTranscribe` is left out for a viewer who may not start one. */
  | { kind: "empty"; onTranscribe?: () => void }
  | {
      kind: "transcribing";
      /** 0 to 1; left out when only the stage, not the fraction, is known. */
      progress?: number;
      /** The time still to come, "12:00 to 52:10". */
      notYet?: string;
    }
  | { kind: "outOfDate"; onUpdate: () => void };

export type ScriptPiece =
  | { kind: "word"; word: ScriptWord }
  | {
      kind: "cut";
      id: string;
      start: number;
      end: number;
      removed: string;
      words: string;
      /** The boundary has no removed words to show. */
      seamOnly?: true;
      /** The cut began in an earlier turn: this pill is its rest and does not repeat the length. */
      continued?: boolean;
      /** The cut runs on into a later turn. Only the pill where it begins shows the length. */
      continues?: boolean;
    }
  | {
      kind: "suggestion";
      id: string;
      start: number;
      end: number;
      text: string;
    }
  | { kind: "muted"; words: readonly ScriptWord[] }
  | { kind: "editing"; start: number; end: number };

/** One place the keyboard can stop: a word, a cut pill or a suggested run. */
export type ScriptStop = {
  kind: "word" | "cut" | "suggestion";
  start: number;
  end: number;
  id?: string;
};

export function pieceStart(piece: ScriptPiece): number {
  switch (piece.kind) {
    case "word":
      return piece.word.index;
    case "muted":
      return piece.words[0]?.index ?? 0;
    default:
      return piece.start;
  }
}

export function pieceEnd(piece: ScriptPiece): number {
  switch (piece.kind) {
    case "word":
      return piece.word.index;
    case "muted":
      return piece.words.at(-1)?.index ?? 0;
    default:
      return piece.end;
  }
}

/** The first (0) or last (-1) word a piece shows. A pill and the Fix text field are not words. */
function edgeWord(piece: ScriptPiece, side: 0 | -1): string {
  switch (piece.kind) {
    case "word":
      return piece.word.text;
    case "muted":
      return piece.words.at(side)?.text ?? "";
    case "suggestion":
      return piece.text;
    default:
      return "";
  }
}

/** The space between two neighbouring pieces, "" where their language has none. */
export const spaceBetweenPieces = (before: ScriptPiece, after: ScriptPiece) =>
  spaceBetween(edgeWord(before, -1), edgeWord(after, 0));

export function pieceRange(pieces: readonly ScriptPiece[]): {
  lo: number;
  hi: number;
} {
  const first = pieces[0];
  const last = pieces.at(-1);
  return {
    lo: first ? pieceStart(first) : -1,
    hi: last ? pieceEnd(last) : -1,
  };
}

const sameMark = (a: ScriptMark | undefined, b: ScriptMark | undefined) =>
  a !== undefined &&
  b !== undefined &&
  a.kind === b.kind &&
  (a.kind === "muted" || a.id === (b as typeof a).id);

/**
 * Runs of one mark become one piece: cut words collapse into a pill unless
 * their text shows, suggested words into one hatched run, muted words into a
 * group behind one glyph. A run ends where the mark's id changes.
 */
export function piecesOf(
  words: readonly ScriptWord[],
  showCutText: boolean,
): ScriptPiece[] {
  const pieces: ScriptPiece[] = [];
  let at = 0;
  while (at < words.length) {
    const word = words[at];
    if (!word) break;
    const mark =
      word.mark?.kind === "cut" && showCutText && !word.mark.seamOnly
        ? undefined
        : word.mark;
    let next = at + 1;
    while (mark !== undefined && next < words.length) {
      const candidate = words[next];
      if (!candidate || !sameMark(mark, candidate.mark)) break;
      next += 1;
    }
    const run = words.slice(at, next);
    const firstWord = run[0];
    const lastWord = run.at(-1);
    if (!firstWord || !lastWord) break;
    const text = joinWords(run.map((w) => w.text));
    const span = { start: firstWord.index, end: lastWord.index };
    if (mark?.kind === "cut") {
      pieces.push({
        kind: "cut",
        id: mark.id,
        ...span,
        removed: formatSeconds(mark.seconds),
        words: text,
        ...(mark.seamOnly ? { seamOnly: true } : {}),
      });
    } else if (mark?.kind === "suggested") {
      pieces.push({ kind: "suggestion", id: mark.id, ...span, text });
    } else if (mark?.kind === "muted") {
      pieces.push({ kind: "muted", words: run });
    } else {
      pieces.push({ kind: "word", word });
    }
    at = mark === undefined ? at + 1 : next;
  }
  return pieces;
}

/**
 * One cut that crosses a turn boundary is one piece in each turn it touches.
 * Marks the later pieces `continued` and the earlier ones `continues`, so the
 * length the host measured is shown once, on the pill where the cut begins.
 */
export function linkCuts(byTurn: ScriptPiece[][]): ScriptPiece[][] {
  const last = new Map<string, number>();
  byTurn.forEach((pieces, turn) => {
    for (const piece of pieces) {
      if (piece.kind === "cut") last.set(piece.id, turn);
    }
  });
  const seen = new Set<string>();
  return byTurn.map((pieces, turn) => {
    const linked = pieces.map((piece): ScriptPiece => {
      if (piece.kind !== "cut") return piece;
      const continued = seen.has(piece.id) ? true : undefined;
      const continues = (last.get(piece.id) ?? turn) > turn ? true : undefined;
      seen.add(piece.id);
      return continued || continues
        ? { ...piece, continued, continues }
        : piece;
    });
    return linked.some((piece, at) => piece !== pieces[at]) ? linked : pieces;
  });
}

/**
 * Pieces with every piece the editing span touches replaced by one slot for
 * the Fix text field. The same array comes back when nothing is touched.
 */
export function withEditing(
  pieces: ScriptPiece[],
  editing: ScriptSpan | null | undefined,
): ScriptPiece[] {
  if (!editing) return pieces;
  const touched = pieces.filter(
    (piece) =>
      pieceStart(piece) <= editing.end && pieceEnd(piece) >= editing.start,
  );
  if (touched.length === 0) return pieces;
  const firstTouched = touched[0];
  const lastTouched = touched.at(-1);
  if (!firstTouched || !lastTouched) return pieces;
  const slot: ScriptPiece = {
    kind: "editing",
    start: pieceStart(firstTouched),
    end: pieceEnd(lastTouched),
  };
  const first = pieces.indexOf(firstTouched);
  return [
    ...pieces.slice(0, first),
    slot,
    ...pieces.slice(first + touched.length),
  ];
}

/** The keyboard's places, in reading order. A muted word is a place; the field being edited is not. */
export function stopsOf(pieces: readonly ScriptPiece[]): ScriptStop[] {
  return pieces.flatMap((piece): ScriptStop[] => {
    switch (piece.kind) {
      case "word":
        return [
          { kind: "word", start: piece.word.index, end: piece.word.index },
        ];
      case "muted":
        return piece.words.map((word) => ({
          kind: "word",
          start: word.index,
          end: word.index,
        }));
      case "cut":
      case "suggestion":
        return [
          {
            kind: piece.kind,
            start: piece.start,
            end: piece.end,
            id: piece.id,
          },
        ];
      case "editing":
        return [];
    }
  });
}

type StopIndexEntry = {
  readonly length: number;
  readonly first: ScriptStop | undefined;
  readonly last: ScriptStop | undefined;
  readonly sortedDisjoint: boolean;
};

const stopIndexCache = new WeakMap<readonly ScriptStop[], StopIndexEntry>();

function isSortedDisjointStops(stops: readonly ScriptStop[]): boolean {
  const cached = stopIndexCache.get(stops);
  const n = stops.length;
  if (
    cached &&
    cached.length === n &&
    cached.first === stops[0] &&
    cached.last === stops[n - 1]
  ) {
    return cached.sortedDisjoint;
  }
  let sortedDisjoint = true;
  let prevEnd = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < n; i += 1) {
    const s = stops[i]!;
    if (!(s.start > prevEnd && s.end >= s.start)) {
      sortedDisjoint = false;
      break;
    }
    prevEnd = s.end;
  }
  stopIndexCache.set(stops, {
    length: n,
    first: stops[0],
    last: stops[n - 1],
    sortedDisjoint,
  });
  return sortedDisjoint;
}

/** The place that holds word `index`, if the pane shows it. */
export function stopContaining(
  stops: readonly ScriptStop[],
  index: number | undefined,
): ScriptStop | undefined {
  if (index === undefined || stops.length === 0) return undefined;
  if (stops.length <= 16 || !isSortedDisjointStops(stops)) {
    return stops.find((stop) => stop.start <= index && index <= stop.end);
  }
  let lo = 0;
  let hi = stops.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (stops[mid]!.start <= index) lo = mid + 1;
    else hi = mid;
  }
  const candidate = lo > 0 ? stops[lo - 1] : undefined;
  return candidate && index <= candidate.end ? candidate : undefined;
}

/** Whether the turn repeats the previous speaker closely enough to drop the name. */
export function continuesSpeaker(
  turn: ScriptTurn,
  previous: ScriptTurn | undefined,
): boolean {
  return (
    previous !== undefined &&
    previous.speakerId === turn.speakerId &&
    turn.pauseBefore !== undefined &&
    turn.pauseBefore < 2
  );
}

const SUSPECT_HALLUCINATION_NOTE =
  TRANSCRIPT_SUSPECT_HALLUCINATION_TIP.toLowerCase();

const LOCKED_NOTE = "suppression locked";

export type WordFound = "match" | "current";

/**
 * The name a screen reader gives a word whose state the eye reads from style.
 * A plain word has none, so its text is its name. Playing is `aria-current`.
 * A cut word only reaches here struck, because a collapsed cut is a pill.
 */
export function wordLabel(
  word: ScriptWord,
  state: { selected: boolean; found?: WordFound; struck?: boolean },
): string | undefined {
  const notes = [
    word.mark?.kind === "cut" || state.struck ? "cut" : null,
    word.mark?.kind === "muted" ? "muted" : null,
    word.locked ? LOCKED_NOTE : null,
    word.lowConfidence ? "unsure" : null,
    word.hallucination ? SUSPECT_HALLUCINATION_NOTE : null,
    word.restored ? "restored" : null,
    waitingNote(word),
    state.found === "current" ? "current match" : null,
    state.found === "match" ? "match" : null,
    state.selected ? "selected" : null,
  ].filter((note) => note !== null);
  return notes.length > 0 ? `${word.text} (${notes.join(", ")})` : undefined;
}

export function wordFlagAttributes(word: ScriptWord) {
  return {
    "data-unsure": word.lowConfidence ? "" : undefined,
    "data-hallucination": word.hallucination ? "" : undefined,
    "data-locked": word.locked ? "" : undefined,
    "data-restored": word.restored ? "" : undefined,
    "data-waiting": word.waiting,
    "data-suggestion": word.waitingSuggestion ? "" : undefined,
  };
}

function waitingNote(word: ScriptWord): string | null {
  if (!word.waiting) return null;
  if (word.waitingSuggestion)
    return `suggested ${word.waiting}, waiting to send`;
  return word.waiting === "cut"
    ? "cut, waiting to send"
    : "muted, waiting to send";
}

const structureSourceByTurns = new WeakMap<
  readonly ScriptTurn[],
  readonly ScriptTurn[]
>();

/**
 * Record that `toTurns` preserves every word's `(turnAt, wordAt, index, key,
 * text, mark, muted)` from `fromTurns` (e.g. `applyWaitingMarks` or
 * `withTrackMute`), allowing find/playback indexes to reuse `fromTurns`'s cache.
 */
export function inheritScriptWordStructure(
  fromTurns: readonly ScriptTurn[],
  toTurns: readonly ScriptTurn[],
): void {
  if (fromTurns === toTurns) return;
  structureSourceByTurns.set(
    toTurns,
    structureSourceByTurns.get(fromTurns) ?? fromTurns,
  );
}

/** Root turns array whose structural word data `(mark, muted, text, key, index)` matches `turns`. */
export function canonicalScriptWordTurns(
  turns: readonly ScriptTurn[],
): readonly ScriptTurn[] {
  return structureSourceByTurns.get(turns) ?? turns;
}

export const within = (span: ScriptSpan | null, index: number) =>
  span !== null && index >= span.start && index <= span.end;

export const overlaps = (span: ScriptSpan | null, from: number, to: number) =>
  span !== null && span.start <= to && span.end >= from;
