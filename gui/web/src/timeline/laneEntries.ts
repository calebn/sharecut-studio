import type { ClipRow, PendingEditView } from "../types/project";
import { pendingEditTrackIds } from "../utils/edits";
import { orderLaneItems } from "./timelineFocusOrder";

export type LaneEntry =
  | { kind: "clip"; id: string; start: number; index: number }
  | {
      kind: "pending";
      id: string;
      start: number;
      edits: readonly PendingEditView[];
      span: number;
    };

export function laneEntries(
  clips: readonly ClipRow[],
  clipIndices: readonly number[],
  pendingEdits: readonly PendingEditView[],
  trackId: string,
): LaneEntry[] {
  const clipEntries = clipIndices.flatMap((index): LaneEntry[] => {
    const clip = clips[index];
    return clip
      ? [{ kind: "clip", id: clip.id, start: clip.timeline_start, index }]
      : [];
  });
  const pendingEntries = pendingEdits.flatMap((edit): LaneEntry[] =>
    edit.mappable && pendingEditTrackIds(edit).includes(trackId)
      ? edit.timeline_spans.map(
          (span, spanIndex): LaneEntry => ({
            kind: "pending",
            id: `${edit.id}:${spanIndex}`,
            start: span.start,
            edits: [edit],
            span: spanIndex,
          }),
        )
      : [],
  );
  return orderLaneItems([...clipEntries, ...pendingEntries]);
}
