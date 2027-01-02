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

const sortedPendingEntries = new WeakSet<readonly PendingLaneEntry[]>();
const singleEditTuple = new WeakMap<
  PendingEditView,
  readonly [PendingEditView]
>();

function editTuple(edit: PendingEditView): readonly [PendingEditView] {
  let tuple = singleEditTuple.get(edit);
  if (!tuple) {
    tuple = [edit];
    singleEditTuple.set(edit, tuple);
  }
  return tuple;
}

function isFiniteSorted(entries: readonly { start: number }[]): boolean {
  let prev = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < entries.length; i += 1) {
    const start = entries[i]!.start;
    if (!Number.isFinite(start) || start < prev) {
      return false;
    }
    prev = start;
  }
  return true;
}

/** One entry per place a suggestion marks on the lane. Kept while the suggestions are, so a drawn one stays as it is. */
export function pendingLaneEntries(
  pendingEdits: readonly PendingEditView[],
  trackId: string,
): PendingLaneEntry[] {
  const entries = pendingEdits.flatMap((edit) =>
    edit.mappable && pendingEditTrackIds(edit).includes(trackId)
      ? edit.timeline_spans.map((span, spanIndex) => ({
          kind: "pending" as const,
          id: `${edit.id}:${spanIndex}`,
          start: span.start,
          edits: editTuple(edit),
          span: spanIndex,
        }))
      : [],
  );
  const sorted = orderLaneItems(entries);
  if (isFiniteSorted(sorted)) {
    sortedPendingEntries.add(sorted);
  }
  return sorted;
}

export function laneEntries(
  clips: readonly ClipRow[],
  clipIndices: readonly number[],
  pendingEntries: readonly PendingLaneEntry[],
): LaneEntry[] {
  const clipEntries: LaneEntry[] = [];
  let clipsSorted = true;
  let prevClipStart = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < clipIndices.length; i += 1) {
    const index = clipIndices[i]!;
    const clip = clips[index];
    if (!clip) continue;
    const start = clip.timeline_start;
    if (!Number.isFinite(start) || start < prevClipStart) {
      clipsSorted = false;
    }
    prevClipStart = start;
    clipEntries.push({ kind: "clip", id: clip.id, start, index });
  }
  const pendingSorted =
    sortedPendingEntries.has(pendingEntries) || isFiniteSorted(pendingEntries);
  if (!clipsSorted || !pendingSorted) {
    return orderLaneItems([...clipEntries, ...pendingEntries]);
  }
  const merged = new Array<LaneEntry>(
    clipEntries.length + pendingEntries.length,
  );
  let ci = 0;
  let pi = 0;
  let out = 0;
  while (ci < clipEntries.length && pi < pendingEntries.length) {
    const ce = clipEntries[ci]!;
    const pe = pendingEntries[pi]!;
    if (ce.start <= pe.start) {
      merged[out++] = ce;
      ci += 1;
    } else {
      merged[out++] = pe;
      pi += 1;
    }
  }
  while (ci < clipEntries.length) {
    merged[out++] = clipEntries[ci++]!;
  }
  while (pi < pendingEntries.length) {
    merged[out++] = pendingEntries[pi++]!;
  }
  return merged;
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
  const n = entries.length;
  if (n === 0) return [];
  const keep = new Uint8Array(n);
  keep[0] = 1;
  keep[n - 1] = 1;
  let before = -1;
  let after = -1;
  for (let at = 0; at < n; at += 1) {
    const entry = entries[at]!;
    const id = entry.kind === "clip" ? entry.id : entry.edits[0]?.id;
    if (id !== undefined && id === focusedId) {
      const lo = Math.max(0, at - LANE_JUMP);
      const hi = Math.min(n - 1, at + LANE_JUMP);
      for (let i = lo; i <= hi; i += 1) keep[i] = 1;
    }
    if (entry.kind === "clip") {
      keep[at] = 1;
      continue;
    }
    const side = sideOf(entry, zoomPxPerSec, window);
    if (side === 0 || (id !== undefined && retainEditIds.has(id))) {
      keep[at] = 1;
    }
    if (side < 0) before = at;
    if (side > 0 && after === -1) after = at;
  }
  if (before !== -1) keep[before] = 1;
  if (after !== -1) keep[after] = 1;
  const out: LaneEntry[] = [];
  for (let at = 0; at < n; at += 1) {
    if (keep[at] === 1) out.push(entries[at]!);
  }
  return out;
}
