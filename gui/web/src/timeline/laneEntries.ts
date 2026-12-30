import type { ClipRow, PendingEditView } from "../types/project";
import { pendingEditTrackIds } from "../utils/edits";
import { LANE_JUMP, orderLaneItems } from "./timelineFocusOrder";
import type { LaneViewportWindow } from "./useLaneViewportWindow";

export type PendingLaneEntry = {
  kind: "pending";
  id: string;
  start: number;
  edits: readonly PendingEditView[];
  span: number;
};

export type LaneEntry =
  { kind: "clip"; id: string; start: number; index: number } | PendingLaneEntry;

/** One entry per place a suggestion marks on the lane. Kept while the suggestions are, so a drawn one stays as it is. */
export function pendingLaneEntries(
  pendingEdits: readonly PendingEditView[],
  trackId: string,
): PendingLaneEntry[] {
  return pendingEdits.flatMap((edit) =>
    edit.mappable && pendingEditTrackIds(edit).includes(trackId)
      ? edit.timeline_spans.map((span, spanIndex) => ({
          kind: "pending" as const,
          id: `${edit.id}:${spanIndex}`,
          start: span.start,
          edits: [edit],
          span: spanIndex,
        }))
      : [],
  );
}

export function laneEntries(
  clips: readonly ClipRow[],
  clipIndices: readonly number[],
  pendingEntries: readonly PendingLaneEntry[],
): LaneEntry[] {
  const clipEntries = clipIndices.flatMap((index): LaneEntry[] => {
    const clip = clips[index];
    return clip
      ? [{ kind: "clip", id: clip.id, start: clip.timeline_start, index }]
      : [];
  });
  return orderLaneItems([...clipEntries, ...pendingEntries]);
}

/** Where one entry's suggestion sits against the window: before it, in it or after it. */
function sideOf(
  entry: PendingLaneEntry,
  zoomPxPerSec: number,
  window: LaneViewportWindow,
): -1 | 0 | 1 {
  const span = entry.edits[0]?.timeline_spans[entry.span];
  if (!span) return 0;
  if (span.end * zoomPxPerSec < window.leftPx) return -1;
  return span.start * zoomPxPerSec > window.rightPx ? 1 : 0;
}

/**
 * The entries to mount for the active viewport window. Clips are already
 * windowed (`lodClipPlan`); this drops the suggestions far off screen, except
 * the ones the keyboard can reach next from an item in view: the first and last
 * entry, the nearest suggestion on each side of the window (Up and Down from a
 * lane whose neighbour is empty there), and as many either side of the focused
 * item as PageDown jumps. `retainEditIds` stay wherever they are.
 */
export function drawnLaneEntries(opts: {
  entries: readonly LaneEntry[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  retainEditIds: ReadonlySet<string>;
  focusedId: string | null;
}): readonly LaneEntry[] {
  const { entries, zoomPxPerSec, window, retainEditIds, focusedId } = opts;
  if (!window || zoomPxPerSec <= 0) return entries;
  const keep = new Set<number>([0, entries.length - 1]);
  let before: number | null = null;
  let after: number | null = null;
  for (const [at, entry] of entries.entries()) {
    const id = entry.kind === "clip" ? entry.id : entry.edits[0]?.id;
    if (id !== undefined && id === focusedId) {
      for (let i = at - LANE_JUMP; i <= at + LANE_JUMP; i++) keep.add(i);
    }
    if (entry.kind === "clip") {
      keep.add(at);
      continue;
    }
    const side = sideOf(entry, zoomPxPerSec, window);
    if (side === 0 || (id !== undefined && retainEditIds.has(id))) keep.add(at);
    if (side < 0) before = at;
    if (side > 0) after ??= at;
  }
  if (before !== null) keep.add(before);
  if (after !== null) keep.add(after);
  return entries.filter((_, at) => keep.has(at));
}
