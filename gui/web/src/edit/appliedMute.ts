import type {
  AppliedEditRecord,
  ClipRow,
  ExactRangeTarget,
} from "../types/project";
import {
  appliedEditTitle,
  isMuteRecord,
  isRestorableMuteRecord,
  sourcePairFor,
} from "../utils/appliedRecords";
import { clipIndex } from "../utils/clipIndex";
import { clipVirtualPieces, pieceTimelineEnd } from "../utils/clipTiming";
import { formatRulerTime } from "../utils/time";
import { sourceSecInClipToTimeline } from "../utils/timebase";
import { GUEST_HISTORY_ONLY, UNDO_IN_HISTORY } from "./seam";

const MUTE_EDGE_EPS_SEC = 1e-3;

export interface AppliedMuteTarget {
  record: AppliedEditRecord;
  trackId: string;
  timelineStart: number;
  timelineEnd: number;
  sourceStart: number | null;
  sourceEnd: number | null;
}

export type AppliedMuteRestorePlan =
  | {
      kind: "restore";
      id: string;
      durationSec: number;
      trackCount: number;
    }
  | {
      kind: "disabled";
      reason: string;
      openHistory: boolean;
    };

function sourceSpansForMute(
  record: AppliedEditRecord,
  trackId: string,
): Array<{ start: number; end: number; sourceId: string | null }> {
  const pair = sourcePairFor(record, trackId);
  const recordSourceId =
    typeof record.params?.source_id === "string"
      ? record.params.source_id
      : null;
  if (pair && pair[1] > pair[0]) {
    return [{ start: pair[0], end: pair[1], sourceId: recordSourceId }];
  }
  if (record.operation !== "edit_selected_range") {
    return [];
  }
  const target = record.params?.exact_range as ExactRangeTarget | undefined;
  if (
    target?.kind !== "exact_range" ||
    !Array.isArray(target.clips) ||
    !Array.isArray(target.intervals)
  ) {
    return [];
  }
  const spans: Array<{ start: number; end: number; sourceId: string | null }> =
    [];
  for (const clip of target.clips) {
    if (clip.track_id !== trackId) continue;
    const pieces = clipVirtualPieces(clip);
    for (const interval of target.intervals) {
      let start: number | null = null;
      let end = 0;
      for (const piece of pieces) {
        const ovStart = Math.max(interval.start, piece.tlA);
        const ovEnd = Math.min(interval.end, pieceTimelineEnd(piece));
        if (ovEnd <= ovStart) continue;
        start ??= piece.srcA + (ovStart - piece.tlA) / piece.scale;
        end = piece.srcA + (ovEnd - piece.tlA) / piece.scale;
      }
      if (start !== null) {
        spans.push({ start, end, sourceId: clip.source_id ?? recordSourceId });
      }
    }
  }
  return spans;
}

function projectSpanOntoClips(
  spans: ReadonlyArray<{ start: number; end: number; sourceId: string | null }>,
  clips: readonly ClipRow[],
  nearSec: number | null,
): {
  timelineStart: number;
  timelineEnd: number;
  sourceStart: number;
  sourceEnd: number;
} | null {
  if (spans.length === 0 || clips.length === 0) return null;
  const index = clipIndex(clips);
  let best: {
    timelineStart: number;
    timelineEnd: number;
    sourceStart: number;
    sourceEnd: number;
  } | null = null;
  let bestDist = Number.POSITIVE_INFINITY;
  let bestSpanIdx = Number.POSITIVE_INFINITY;
  let bestOrder = Number.POSITIVE_INFINITY;

  for (let spanIdx = 0; spanIdx < spans.length; spanIdx += 1) {
    const span = spans[spanIdx]!;
    if (span.end - span.start <= MUTE_EDGE_EPS_SEC) {
      continue;
    }
    const hits = index.overlappingSource(span.start, span.end);
    for (const { clip, order } of hits) {
      if (
        span.sourceId != null &&
        clip.source_id != null &&
        clip.source_id !== span.sourceId
      ) {
        continue;
      }
      const loSrc = Math.max(clip.source_start, span.start);
      const hiSrc = Math.min(clip.source_end, span.end);
      if (hiSrc - loSrc <= MUTE_EDGE_EPS_SEC) {
        continue;
      }
      const tlStart = sourceSecInClipToTimeline(clip, loSrc);
      const tlEnd = sourceSecInClipToTimeline(clip, hiSrc);
      if (tlStart == null || tlEnd == null || tlEnd <= tlStart) {
        continue;
      }
      const dist = nearSec == null ? 0 : Math.abs(tlStart - nearSec);
      if (
        best === null ||
        dist < bestDist ||
        (dist === bestDist &&
          (spanIdx < bestSpanIdx ||
            (spanIdx === bestSpanIdx && order < bestOrder)))
      ) {
        bestDist = dist;
        bestSpanIdx = spanIdx;
        bestOrder = order;
        best = {
          timelineStart: tlStart,
          timelineEnd: tlEnd,
          sourceStart: loSrc,
          sourceEnd: hiSrc,
        };
      }
    }
  }
  return best;
}

/**
 * Project individually restorable automatic mutes for `trackId` onto its current
 * clips so later ripples keep each target at its post-edit timeline position.
 */
export function appliedMutesOnTrack(
  records: readonly AppliedEditRecord[],
  trackId: string,
  clips: readonly ClipRow[],
): AppliedMuteTarget[] {
  const out: AppliedMuteTarget[] = [];
  for (const record of records) {
    if (
      !record.track_ids.includes(trackId) ||
      !isRestorableMuteRecord(record)
    ) {
      continue;
    }
    const spans = sourceSpansForMute(record, trackId);
    const projected = projectSpanOntoClips(spans, clips, record.timeline_start);
    if (!projected) {
      continue;
    }
    out.push({
      record,
      trackId,
      timelineStart: projected.timelineStart,
      timelineEnd: projected.timelineEnd,
      sourceStart: projected.sourceStart,
      sourceEnd: projected.sourceEnd,
    });
  }
  return out;
}

/** Project one `AppliedEditRecord` onto `trackId`'s current clips (or its stored timeline span). */
export function appliedMuteTimelineSpan(
  record: AppliedEditRecord,
  trackId: string,
  clips: readonly ClipRow[],
): { start: number; end: number } | null {
  const spans = sourceSpansForMute(record, trackId);
  const projected = projectSpanOntoClips(spans, clips, record.timeline_start);
  if (projected) {
    return { start: projected.timelineStart, end: projected.timelineEnd };
  }
  if (
    record.timeline_start != null &&
    record.timeline_end != null &&
    record.timeline_end >= record.timeline_start
  ) {
    return { start: record.timeline_start, end: record.timeline_end };
  }
  return null;
}

export function appliedMuteRestorePlan(
  record: AppliedEditRecord,
  audience: "host" | "guest",
): AppliedMuteRestorePlan {
  if (!isMuteRecord(record) || record.restore?.state === "history_only") {
    return audience === "guest"
      ? { kind: "disabled", reason: GUEST_HISTORY_ONLY, openHistory: false }
      : { kind: "disabled", reason: UNDO_IN_HISTORY, openHistory: true };
  }
  if (record.restore?.state === "blocked") {
    return {
      kind: "disabled",
      reason: record.restore.message,
      openHistory: false,
    };
  }
  const srcPair =
    record.source_start != null && record.source_end != null
      ? record.source_end - record.source_start
      : 0;
  const tlPair =
    record.timeline_start != null && record.timeline_end != null
      ? record.timeline_end - record.timeline_start
      : 0;
  const durationSec = Math.max(0, srcPair > 0 ? srcPair : tlPair);
  return {
    kind: "restore",
    id: record.id,
    durationSec,
    trackCount: Math.max(1, record.track_ids.length),
  };
}

export function appliedMuteLabel(mute: AppliedMuteTarget): string {
  const title = appliedEditTitle(mute.record);
  const at = formatRulerTime(mute.timelineStart, 0.1);
  return `Automatic ${title.toLowerCase()} at ${at}`;
}
