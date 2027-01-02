import type { PersonData } from "../../../system/personData";
import type { ScriptTurn } from "../../../system/scriptPieces";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
} from "../../../types/project";
import { pendingKind } from "../../../utils/editMarkerRegistry";
import { pendingEditTrackIds } from "../../../utils/edits";
import { buildScriptBaseCached } from "./scriptBaseCache";
import {
  getTurnMarks,
  inheritTurnsWordIndex,
  registerTurnMarks,
} from "./scriptModelIndex";
import type { MarkableWord } from "./scriptTurnChunk";

/**
 * Where a Script word lives in the project: the pane only knows its window index.
 * `wordIndex` is null for a word the project gives no index (a row that has no
 * word timings): it can be shown and seeked but never addressed.
 */
export type ScriptWordRef = {
  trackId: string;
  sourceId: string | null;
  wordIndex: number | null;
};

export type ScriptModelInput = {
  /** The utterances to show. The words an applied cut took out may remain among them as unmappable; the boundaries show those at the join. */
  utterances: readonly CombinedUtterance[];
  /** Applied cuts. Each carries the words it took out, which the model puts back as cut words at the join. */
  boundaries: readonly EditBoundaryView[];
  /** Suggestions the words fall under. Applied ones are skipped. */
  pending: readonly PendingEditView[];
  /** Who speaks on a track, by name and colour. */
  person: (trackId: string, speaker: string) => PersonData;
};

export type ScriptModel = {
  turns: readonly ScriptTurn[];
  /** The project word behind each window index. */
  refs: readonly ScriptWordRef[];
  /**
   * The window index of a project word, or undefined when the pane does not show
   * it. A word listed under two utterances (a word straddling them) has two:
   * `first` (default) gives the earlier one, `last` the later one.
   */
  indexOf: (ref: ScriptWordRef, side?: "first" | "last") => number | undefined;
  /** Where the playhead goes for a window index: the word's start on the timeline, or null for a cut word. */
  seekSecOf: (index: number) => number | null;
  /** The word's span on the timeline, or null for a cut word. */
  timeOf: (index: number) => { start: number; end: number } | null;
  /** Whether the index belongs to a cut preview or seam instead of running text. */
  isCut: (index: number) => boolean;
  /** Source seconds; a cut does not move it. */
  starts: readonly number[];
};

/** The model before suggestions. `lanes` holds each track's uncut words by their middle in source time. */
export type ScriptBase = ScriptModel & {
  lanes: ReadonlyMap<string, readonly MarkableWord[]>;
};

/** The speaker palette has eight colours; a track takes one by its position. */
export function speakerColorIndex(trackPosition: number): number {
  return Math.max(trackPosition, 0) % 8;
}

/** Stable name for a word: the key the pane carries on `ScriptWord.key`. */
export function wordKey(ref: ScriptWordRef): string {
  return `${ref.trackId}:${ref.sourceId ?? ""}:${ref.wordIndex ?? ""}`;
}

/** Pending cuts that can mark words, by track, so a word only looks at its own track's edits. */
function pendingByTrack(
  pending: readonly PendingEditView[],
): Map<string, PendingEditView[]> {
  const byTrack = new Map<string, PendingEditView[]>();
  for (const edit of pending) {
    if (
      edit.applied ||
      edit.source_start == null ||
      edit.source_end == null ||
      pendingKind(edit.type) !== "pending-remove"
    ) {
      continue;
    }
    for (const trackId of pendingEditTrackIds(edit)) {
      const list = byTrack.get(trackId);
      if (list) list.push(edit);
      else byTrack.set(trackId, [edit]);
    }
  }
  return byTrack;
}

/**
 * The project's transcript as the Script pane's turns. A turn is a run of
 * utterances by one speaker on one track, as the old transcript grouped them.
 * An applied cut leaves its words in the utterances as unmappable ones; they
 * are dropped there and its boundary shows them as cut words where the join
 * falls. Window indices run over every word in order, so the pane's selection
 * and carets address words by one number and `refs` maps them back.
 */
export function buildScriptBase(
  input: Omit<ScriptModelInput, "pending">,
  previous?: ScriptBase,
): ScriptBase {
  return buildScriptBaseCached(input, previous);
}

function firstAtOrAfter(lane: readonly MarkableWord[], sec: number): number {
  let lo = 0;
  let hi = lane.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (lane[at]!.sourceMid < sec) lo = at + 1;
    else hi = at;
  }
  return lo;
}

/**
 * The base with the pending cuts' marks on its words. Copies only the turns a
 * cut touches; every other turn, and all word lookup, is the base's own. Where
 * cuts overlap, the first in the list marks the word.
 */
export function withSuggestions(
  { lanes, ...model }: ScriptBase,
  pending: readonly PendingEditView[],
): ScriptModel {
  const marks = new Map<number, string>();
  const touched = new Set<number>();
  const suggestedIds = new Set<string>();
  for (const [trackId, edits] of pendingByTrack(pending)) {
    const lane = lanes.get(trackId);
    if (!lane) continue;
    for (const { id, source_start: from, source_end: to } of edits) {
      if (from == null || to == null) continue;
      for (let at = firstAtOrAfter(lane, from); at < lane.length; at++) {
        const word = lane[at]!;
        if (word.sourceMid > to) break;
        if (marks.has(word.index)) continue;
        marks.set(word.index, id);
        suggestedIds.add(id);
        touched.add(word.turn);
      }
    }
  }
  if (marks.size === 0) return model;
  const turns = [...model.turns];
  for (const at of touched) {
    const turn = turns[at]!;
    turns[at] = {
      ...turn,
      words: turn.words.map((word) => {
        const id = marks.get(word.index);
        return id === undefined
          ? word
          : { ...word, mark: { kind: "suggested", id } };
      }),
    };
  }
  const baseMarks = getTurnMarks(model.turns);
  if (baseMarks) registerTurnMarks(turns, baseMarks.cut, suggestedIds);
  inheritTurnsWordIndex(model.turns, turns);
  return { ...model, turns };
}

export function buildScriptModel(input: ScriptModelInput): ScriptModel {
  return withSuggestions(buildScriptBase(input), input.pending);
}

export {
  scriptReviewSelectionOf,
  scriptSelectionOf,
  type WordsTarget,
  wordBefore,
  wordsTargetOf,
} from "./scriptModelTargets";
