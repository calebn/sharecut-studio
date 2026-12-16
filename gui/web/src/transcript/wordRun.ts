import type { ProjectView, Selection } from "../types/project";
import { findTranscriptWord } from "../utils/transcript";
import type { TimingSubject } from "./TranscriptWordbar";

/** Longest run the Wordbar times: past this its waveform is too coarse to place an edge. */
export const WORD_RUN_MAX_SEC = 10;

/**
 * The run a passage of two or more words names, for the Wordbar: one stored
 * transcript, consecutive stored words, no longer than `WORD_RUN_MAX_SEC`.
 * Its text is the words joined by spaces, its bounds the first start and the
 * last end, which is how the server reads a run (`timing_word`).
 */
export function wordRunOf(
  project: ProjectView | null,
  selection: Selection,
): TimingSubject | null {
  if (
    selection?.kind !== "transcriptRange" ||
    selection.endWordIndex <= selection.startWordIndex
  )
    return null;
  const words = [];
  for (let i = selection.startWordIndex; i <= selection.endWordIndex; i++) {
    const word = findTranscriptWord(
      project,
      selection.trackId,
      i,
      selection.sourceId ?? null,
    );
    if (!word?.timing_target) return null;
    words.push({ word, target: word.timing_target });
  }
  const first = words[0];
  const last = words[words.length - 1];
  if (!first || !last) return null;
  const consecutive = words.every(
    ({ target }, i) =>
      target.track_id === first.target.track_id &&
      target.source_id === first.target.source_id &&
      target.word_index === first.target.word_index + i,
  );
  const start = first.word.start;
  const end = last.word.end;
  if (!consecutive || !(end > start) || end - start > WORD_RUN_MAX_SEC + 1e-9)
    return null;
  return {
    target: {
      track_id: first.target.track_id,
      source_id: first.target.source_id,
      word_index: first.target.word_index,
      end_word_index: last.target.word_index,
    },
    word: { text: words.map(({ word }) => word.text).join(" "), start, end },
  };
}
