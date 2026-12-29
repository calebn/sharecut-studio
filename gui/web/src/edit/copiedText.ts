import type {
  CombinedUtterance,
  ProjectView,
  Selection,
  TranscriptWordView,
} from "../types/project";
import { joinWords } from "../utils/wordSpacing";
import { isScriptRange } from "./rangeSelection";

type Chooses = (row: CombinedUtterance, word: TranscriptWordView) => boolean;

function choosing(selection: Selection): Chooses | null {
  if (selection?.kind === "transcriptRange") {
    const { trackId, sourceId, startWordIndex, endWordIndex } = selection;
    return (row, { word_index: index }) =>
      row.track_id === trackId &&
      (row.source_id ?? null) === (sourceId ?? null) &&
      index != null &&
      index >= startWordIndex &&
      index <= endWordIndex;
  }
  if (selection?.kind !== "range" || !isScriptRange(selection)) return null;
  const { intervals, track_ids: tracks } = selection.target;
  return (row, word) => {
    const middle =
      ((word.timeline_start ?? word.start) + (word.timeline_end ?? word.end)) /
      2;
    return (
      tracks.includes(row.track_id) &&
      intervals.some(({ start, end }) => middle >= start && middle <= end)
    );
  };
}

/**
 * What the selected Script words say in the show, a line for each turn: no word
 * that was cut or muted. Undefined for a selection that is not made of words.
 */
export function copiedText(
  project: ProjectView,
  selection: Selection,
): string | undefined {
  const chosen = choosing(selection);
  if (!chosen) return undefined;
  const lines: string[][] = [];
  const seen = new Set<string>();
  let speaking: string | null = null;
  for (const row of project.transcript?.utterances ?? []) {
    for (const word of row.words ?? []) {
      const key = `${row.track_id}:${row.source_id ?? ""}:${word.word_index ?? `${word.start}`}`;
      if (
        word.mappable === false ||
        word.ignored ||
        word.suppressed ||
        !chosen(row, word) ||
        seen.has(key)
      )
        continue;
      seen.add(key);
      if (speaking !== row.track_id) lines.push([]);
      speaking = row.track_id;
      lines.at(-1)?.push(word.text);
    }
  }
  return lines.map(joinWords).join("\n");
}
