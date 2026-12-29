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
let stopWaiting: () => void = () => undefined;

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

/** Whether the range can be selected again; "wait" while its words are still being read. */
function restorable(memory: ConsumedRange): boolean | "wait" {
  const s = useDawStore.getState();
  if (
    s.projectPath !== memory.projectPath ||
    s.projectEpoch !== memory.epoch ||
    !s.project ||
    s.rangeArmed ||
    s.rangeDraft !== null ||
    !stillShowsWhatTheEditLeft(s.selection, memory.pieces)
  )
    return false;
  if (memory.range.kind === "range")
    return rangeIsCurrent(s.project, memory.range.target);
  const { targets, refreshing } = resolveSelectionRange(
    s.project,
    memory.range,
  );
  return refreshing ? "wait" : targets.length === 1;
}

/**
 * This tab's Undo reverted `undone`. When that is the remembered Cut or Split
 * and the person has selected nothing else since, select its range again. Words
 * can land after the Undo; the wait for them ends when the history moves on.
 */
export function restoreConsumedRange(
  projectPath: string,
  undone: HistoryEntryId,
): void {
  const memory = consumed;
  if (memory === null || memory.head !== undone) return;
  consumed = null;
  if (memory.projectPath !== projectPath) return;
  const shownHead = () => useDawStore.getState().project?.history.head_id;
  const landed = shownHead();
  const settled = () => {
    const ready = shownHead() === landed && restorable(memory);
    if (ready === "wait") return false;
    stopWaiting();
    if (ready)
      useDawStore.getState().setSelection(memory.range, { shownOn: [] });
    return true;
  };
  stopWaiting();
  if (!settled()) stopWaiting = useDawStore.subscribe(settled);
}

export function _resetConsumedRangeForTests(): void {
  consumed = null;
  stopWaiting();
}
