import type { ProjectView, Selection } from "../types/project";
import { findTranscriptWords } from "../utils/transcript";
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
  const found = findTranscriptWords(
    project,
    selection.trackId,
    selection.startWordIndex,
    selection.endWordIndex,
    selection.sourceId,
  );
  const start = found.get(selection.startWordIndex)?.start;
  const end = found.get(selection.endWordIndex)?.end;
  if (
    start === undefined ||
    end === undefined ||
    !(end > start) ||
    end - start > WORD_RUN_MAX_SEC + 1e-9
  )
    return null;
  const words = [];
  for (let i = selection.startWordIndex; i <= selection.endWordIndex; i++) {
    const word = found.get(i);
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
  if (!consecutive) return null;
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
