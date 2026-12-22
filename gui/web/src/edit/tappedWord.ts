import type { DawStore } from "../state/types";
import type { WordTarget } from "../utils/rangeSelect";
import { findTranscriptWord } from "../utils/transcript";

const START_TOLERANCE_SEC = 1e-6;

export function tappedWordOf({
  selection,
  project,
  tappedWord,
}: Pick<DawStore, "selection" | "project" | "tappedWord">): WordTarget | null {
  if (!tappedWord || selection !== null) return null;
  const { trackId, sourceId, wordIndex, start } = tappedWord;
  const word = findTranscriptWord(project, trackId, wordIndex, sourceId);
  // An applied cut keeps the word, index and start, but takes it off the timeline.
  return word &&
    word.mappable !== false &&
    Math.abs(word.start - start) < START_TOLERANCE_SEC
    ? { trackId, sourceId, wordIndex }
    : null;
}
