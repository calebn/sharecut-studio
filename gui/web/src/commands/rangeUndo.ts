import { rangeIsCurrent, resolveSelectionRange } from "../edit/rangeSelection";
import { useDawStore } from "../state/dawStore";
import { isRangeSelection, selectedClipIdsOf } from "../state/selection";
import type { HistoryEntryId, Selection } from "../types/project";

/**
 * The range a Cut or Split of this tab consumed, and the history entry that
 * edit left at the head (#3505). Undoing that entry brings the range back, as
 * Pro Tools and Logic restore the selection an undone edit had.
 */
interface ConsumedRange {
  projectPath: string;
  epoch: number;
  head: HistoryEntryId;
  range: NonNullable<Selection>;
  /** The clips a Split selected in place of the range. */
  pieces: readonly string[];
}

let consumed: ConsumedRange | null = null;

/** A range Cut or Split left `head`; remember the range it consumed. */
export function rememberConsumedRange(
  head: HistoryEntryId | null,
  range: Selection,
): void {
  if (head === null || range === null || !isRangeSelection(range)) return;
  const s = useDawStore.getState();
  consumed = {
    projectPath: s.projectPath,
    epoch: s.projectEpoch,
    head,
    range,
    pieces: [],
  };
}

/** Is a Split at these times the Split at `range`'s own edges? */
export function splitsAtRangeEdges(
  range: Selection,
  atTime: number,
  extraAtTimes: readonly number[],
): boolean {
  const project = useDawStore.getState().project;
  if (!project || range === null || !isRangeSelection(range)) return false;
  const [target] = resolveSelectionRange(project, range).targets;
  if (!target?.intervals.length) return false;
  const start = target.intervals[0]!.start;
  const end = target.intervals.at(-1)!.end;
  const times = [atTime, ...extraAtTimes];
  return (
    times.includes(start) &&
    (end === start || times.includes(end)) &&
    times.every((t) => t === start || t === end)
  );
}

/** The Split that left `head` selected these clips in place of its range. */
export function noteSplitPieces(
  head: HistoryEntryId | null,
  pieces: readonly { id: string }[],
): void {
  if (consumed !== null && head !== null && consumed.head === head)
    consumed = { ...consumed, pieces: pieces.map((piece) => piece.id) };
}

function stillShowsWhatTheEditLeft(
  selection: Selection,
  pieces: readonly string[],
) {
  if (selection === null) return true;
  const held = selectedClipIdsOf(selection);
  return (
    pieces.length > 0 &&
    held.length === pieces.length &&
    held.every((id) => pieces.includes(id))
  );
}

/**
 * This tab's Undo reverted `undone`. When that is the remembered Cut or Split
 * and the person has selected nothing else since, select its range again.
 */
export function restoreConsumedRange(
  projectPath: string,
  undone: HistoryEntryId,
): void {
  const memory = consumed;
  if (memory === null || memory.head !== undone) return;
  consumed = null;
  const s = useDawStore.getState();
  if (
    s.projectPath !== projectPath ||
    memory.projectPath !== projectPath ||
    s.projectEpoch !== memory.epoch ||
    !s.project ||
    s.rangeArmed ||
    s.rangeDraft !== null ||
    !stillShowsWhatTheEditLeft(s.selection, memory.pieces)
  )
    return;
  if (
    memory.range.kind === "range"
      ? !rangeIsCurrent(s.project, memory.range.target)
      : resolveSelectionRange(s.project, memory.range).targets.length !== 1
  )
    return;
  s.setSelection(memory.range);
}

export function _resetConsumedRangeForTests(): void {
  consumed = null;
}
