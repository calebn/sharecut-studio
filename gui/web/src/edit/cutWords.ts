import type {
  CombinedUtterance,
  EditBoundaryView,
  TranscriptWordView,
} from "../types/project";
import type { ScriptWordRef } from "./selectionFollow";

export type CutawayWord = EditBoundaryView["cutaway_word_ids"][number];

const plays = (word: TranscriptWordView) =>
  word.mappable !== false && word.timeline_start != null;

/** One name for a word, whether it is running text or in a cut's preview. */
export function cutWordKey(
  ref: ScriptWordRef,
  text: string,
  sourceSpan?: { start: number; end: number },
): string {
  const index = ref.wordIndex;
  const transcriptWordIndex = index != null && index < 0 ? -1 - index : index;
  const source =
    ref.sourceId == null ? "n" : `${ref.sourceId.length}:${ref.sourceId}`;
  const span = sourceSpan ? `|${sourceSpan.start},${sourceSpan.end}` : "";
  return `${ref.trackId.length}:${ref.trackId}|${source}|${transcriptWordIndex ?? "n"}|${text.length}:${text}${span}`;
}

export function cutawayRef(word: CutawayWord): ScriptWordRef {
  return {
    trackId: word.track_id,
    sourceId: word.source_id,
    wordIndex: word.word_index,
  };
}

function crossesCutawayEdge(
  word: CutawayWord,
  boundary: EditBoundaryView,
): boolean {
  return (
    word.end > boundary.cutaway_source_start &&
    word.start < boundary.cutaway_source_end &&
    (word.start < boundary.cutaway_source_start ||
      word.end > boundary.cutaway_source_end)
  );
}

/** Match source spans as well as indices so a renamed or renumbered word cannot hide a preview. */
function keptEdgeKeys(
  utterances: readonly CombinedUtterance[],
  boundaries: readonly EditBoundaryView[],
): ReadonlySet<string> {
  const candidates = new Set<string>();
  // The candidates' start times, so only a word that could match gets a key.
  const starts = new Set<number>();
  for (const boundary of boundaries) {
    for (const word of boundary.cutaway_word_ids) {
      if (!crossesCutawayEdge(word, boundary)) continue;
      candidates.add(cutWordKey(cutawayRef(word), word.text, word));
      starts.add(word.start);
    }
  }
  const kept = new Set<string>();
  if (candidates.size === 0) return kept;
  for (const utterance of utterances) {
    for (const word of utterance.words ?? []) {
      if (!starts.has(word.start)) continue;
      if (word.word_index == null || !plays(word)) continue;
      const target = word.timing_target;
      const ref = target
        ? {
            trackId: target.track_id,
            sourceId: target.source_id,
            wordIndex: target.word_index,
          }
        : {
            trackId: utterance.track_id,
            sourceId: utterance.source_id ?? null,
            wordIndex: word.word_index,
          };
      const key = cutWordKey(ref, word.text, word);
      if (candidates.has(key)) kept.add(key);
    }
  }
  return kept;
}

/** The words each cut took out, without those it only nicked, which still play. */
export function goneCutWords(
  utterances: readonly CombinedUtterance[],
  boundaries: readonly EditBoundaryView[],
): Map<EditBoundaryView, CutawayWord[]> {
  if (boundaries.length === 0) return new Map();
  const kept = keptEdgeKeys(utterances, boundaries);
  const out = new Map<EditBoundaryView, CutawayWord[]>();
  for (const boundary of boundaries) {
    out.set(
      boundary,
      kept.size === 0
        ? boundary.cutaway_word_ids.slice()
        : boundary.cutaway_word_ids.filter(
            (word) =>
              !crossesCutawayEdge(word, boundary) ||
              !kept.has(cutWordKey(cutawayRef(word), word.text, word)),
          ),
    );
  }
  return out;
}
