import type {
  ScriptSelection,
  WordsSelection,
} from "../../../system/scriptPieces";
import type { Selection, TimelineSpan } from "../../../types/project";
import type { ScriptModel, ScriptWordRef } from "./scriptModel";
import {
  indexedHasMark,
  indexedPlacesOf,
  indexedPlaysInOrder,
  indexedRangeSelectionOf,
} from "./scriptModelIndex";

/**
 * What the pane shows for the store's selection. Only a run of words in one
 * track, or a range across tracks, is a Script selection; anything else (a clip,
 * a marker) leaves the pane with nothing selected.
 */
export function scriptSelectionOf(
  model: ScriptModel,
  selection: Selection | null,
): ScriptSelection | null {
  if (selection?.kind === "range") return rangeSelectionOf(model, selection);
  if (selection?.kind !== "transcriptRange") return null;
  const sourceId = selection.sourceId ?? null;
  const anchor = model.indexOf({
    trackId: selection.trackId,
    sourceId,
    wordIndex: selection.startWordIndex,
  });
  const head = model.indexOf(
    {
      trackId: selection.trackId,
      sourceId,
      wordIndex: selection.endWordIndex,
    },
    "last",
  );
  if (anchor === undefined || head === undefined) return null;
  return { kind: "words", anchor, head };
}

/** Whether any word of the model carries this mark: the Script draws the seam or suggestion. */
function modelHasMark(
  model: ScriptModel,
  kind: "cut" | "suggested",
  id: string,
): boolean {
  const known = indexedHasMark(model.turns, kind, id);
  if (known !== undefined) return known;
  return model.turns.some((turn) =>
    turn.words.some((w) => w.mark?.kind === kind && w.mark.id === id),
  );
}

/**
 * What the pane shows for the store's selection once the seam and suggestion
 * the Script draws are counted. Words and ranges come first; a selected pending
 * edit is the suggestion with that id; a selected seam is the cut seam with that
 * id. Anything the Script does not
 * draw selects nothing.
 */
export function scriptReviewSelectionOf(
  model: ScriptModel,
  selection: Selection | null,
): ScriptSelection | null {
  const words = scriptSelectionOf(model, selection);
  if (words) return words;
  if (
    selection?.kind === "pending" &&
    modelHasMark(model, "suggested", selection.id)
  ) {
    return { kind: "suggestion", id: selection.id };
  }
  if (selection?.kind === "seam" && modelHasMark(model, "cut", selection.id)) {
    return { kind: "cut", id: selection.id };
  }
  return null;
}

/**
 * A stored `range` (what a selection across tracks becomes) as the Script's
 * words: from the first to the last uncut word, on a track the range covers,
 * that lies inside its time.
 */
function rangeSelectionOf(
  model: ScriptModel,
  selection: Extract<Selection, { kind: "range" }>,
): ScriptSelection | null {
  return indexedRangeSelectionOf(model, selection);
}

/** What a settled words selection means for the project. */
export type WordsTarget =
  /** Every selected word is on one track: the store's `transcriptRange`. */
  | {
      kind: "track";
      trackId: string;
      sourceId: string | null;
      startWordIndex: number;
      endWordIndex: number;
    }
  /**
   * The selection crosses tracks, so it covers that time on every track it
   * touches (Caleb, 2026-10-28). `trackIds` are the tracks with a selected word.
   * One span, or each place the words play in where a part of the show was moved.
   */
  | {
      kind: "time";
      spans: TimelineSpan[];
      trackIds: readonly string[];
    };

export function wordBefore(model: ScriptModel, before: number): number | null {
  const lane = model.refs[before] ?? model.refs[before - 1];
  for (let at = before - 1; at >= 0; at--) {
    if (model.isCut(at)) continue;
    const ref = model.refs[at];
    if (
      !lane ||
      !ref ||
      ref.wordIndex === null ||
      ref.trackId !== lane.trackId ||
      ref.sourceId !== lane.sourceId
    )
      return null;
    return at;
  }
  return null;
}

/**
 * The project meaning of a words selection, or null when it covers no word the
 * model knows. A time target needs timed words: a selection of cut words only
 * has no time and gives null.
 */
export function wordsTargetOf(
  model: ScriptModel,
  selection: WordsSelection,
): WordsTarget | null {
  const lo = Math.min(selection.anchor, selection.head);
  const hi = Math.max(selection.anchor, selection.head);
  const tracks: string[] = [];
  let first: ScriptWordRef | null = null;
  let last: ScriptWordRef | null = null;
  let sameLane = true;
  let start: number | null = null;
  let maxStart: number | null = null;
  let end: number | null = null;
  let minWordIdx = Number.POSITIVE_INFINITY;
  let maxWordIdx = Number.NEGATIVE_INFINITY;
  let hasWordIdx = false;
  for (let at = lo; at <= hi; at++) {
    const ref = model.refs[at];
    if (!ref) return null;
    // A cut is its own selection: the words it took out are not part of a range.
    if (model.isCut(at)) continue;
    if (!tracks.includes(ref.trackId)) tracks.push(ref.trackId);
    if (first == null) first = ref;
    last = ref;
    if (ref.trackId !== first.trackId || ref.sourceId !== first.sourceId) {
      sameLane = false;
    }
    if (ref.wordIndex != null) {
      hasWordIdx = true;
      if (ref.wordIndex < minWordIdx) minWordIdx = ref.wordIndex;
      if (ref.wordIndex > maxWordIdx) maxWordIdx = ref.wordIndex;
    }
    const time = model.timeOf(at);
    if (time) {
      start = start == null ? time.start : Math.min(start, time.start);
      maxStart = maxStart == null ? time.start : Math.max(maxStart, time.start);
      end = end == null ? time.end : Math.max(end, time.end);
    }
  }
  if (first == null || last == null) return null;
  if (sameLane && hasWordIdx) {
    return {
      kind: "track",
      trackId: first.trackId,
      sourceId: first.sourceId,
      startWordIndex: minWordIdx,
      endWordIndex: maxWordIdx,
    };
  }
  if (start == null || end == null || maxStart == null) return null;
  const whole = { start, end };
  const spans = indexedPlaysInOrder(model, lo, hi, whole)
    ? [whole]
    : indexedPlacesOf(model, lo, hi, start, maxStart);
  return { kind: "time", spans, trackIds: tracks };
}
