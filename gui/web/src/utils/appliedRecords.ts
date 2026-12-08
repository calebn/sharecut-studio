import type { AppliedEditRecord } from "../types/project";
import { markerLabel } from "./editMarkerRegistry";
import { capitalize } from "./format";
import { plainReason } from "./pendingEditLabels";

export function isMuteRecord(record: AppliedEditRecord): boolean {
  return (
    record.params?.mute === true ||
    (record.operation === "edit_selected_range" &&
      record.params?.action === "mute")
  );
}

/** True when an applied mute record can be inspected and restored individually (ready or blocked). */
export function isRestorableMuteRecord(record: AppliedEditRecord): boolean {
  return (
    isMuteRecord(record) &&
    (record.restore?.state === "ready" || record.restore?.state === "blocked")
  );
}

function isNumberPair(value: unknown): value is [number, number] {
  return (
    Array.isArray(value) &&
    value.length === 2 &&
    typeof value[0] === "number" &&
    typeof value[1] === "number"
  );
}

/** ``params.per_track_source[trackId]`` when present, else the record's own source span. */
export function sourcePairFor(
  record: AppliedEditRecord,
  trackId: string,
): [number, number] | null {
  const perTrack = record.params?.per_track_source;
  if (perTrack && typeof perTrack === "object") {
    const pair = (perTrack as Record<string, unknown>)[trackId];
    if (isNumberPair(pair)) {
      return [pair[0], pair[1]];
    }
  }
  if (record.source_start != null && record.source_end != null) {
    return [record.source_start, record.source_end];
  }
  return null;
}

const OPERATION_LABELS: Record<string, string> = {
  ripple_delete: "Ripple delete",
  punch_delete: "Punch delete",
  ripple_delete_clips: "Ripple delete clips",
  delete_clips: "Delete clips",
  trim_clip_edge: "Trim",
  split_clips_at: "Split",
  approve_split: "Split",
  roll_clip_join: "Roll join",
  move_clips: "Move",
  balance_levels: "Auto levels",
  extract_room_tone_beds: "Room-tone bed",
  fill_gate_holes: "Gate fill",
};

/** Human title for a record, e.g. "Ripple delete", "Cut: Filler word \"um\"", "Mute". */
export function appliedEditTitle(record: AppliedEditRecord): string {
  let label: string;
  const mappedLabel = Object.hasOwn(OPERATION_LABELS, record.operation)
    ? OPERATION_LABELS[record.operation]
    : undefined;
  if (isMuteRecord(record)) {
    label = markerLabel("applied-mute");
  } else if (record.operation === "edit_selected_range") {
    label = markerLabel("applied-seam");
  } else if (mappedLabel !== undefined) {
    label = mappedLabel;
  } else if (
    record.operation === "approve_edits" ||
    record.operation === "apply_prefix_edits"
  ) {
    label = markerLabel("applied-seam");
  } else {
    label = capitalize(record.operation.replaceAll("_", " "));
  }
  const reason = plainReason(record.reason, undefined, { author: false });
  return reason ? `${label}: ${reason}` : label;
}

const EDGE_OPERATIONS: ReadonlySet<string> = new Set([
  "trim_clip_edge",
  "split_clips_at",
  "approve_split",
  "roll_clip_join",
  "fill_with_room_tone",
  "move_clips",
]);

/** True when the record took time out, so it leaves a seam that Keep can restore. A mute, trim, split, roll, fill or move leaves an edge. */
export function isRemovalRecord(record: AppliedEditRecord): boolean {
  return !isMuteRecord(record) && !EDGE_OPERATIONS.has(record.operation);
}
