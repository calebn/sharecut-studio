import { TIME_EPS_SEC } from "../types/limits.generated";
import type {
  AppliedEditRecord,
  ClipRow,
  ExactRangeTarget,
} from "../types/project";
import {
  appliedEditTitle,
  isMuteRecord,
  sourcePairFor,
} from "../utils/appliedRecords";
import { clipIndex, type IndexedClip } from "../utils/clipIndex";
import { clipTimelineEnd } from "../utils/clipTiming";
import { lowerBound, upperBound } from "../utils/math";
import { sourceSecInClipToTimeline } from "../utils/timebase";
import type { LaneViewportWindow } from "./useLaneViewportWindow";

export { appliedEditTitle, sourcePairFor };

/** Source-clock slack when matching a record's edge to a clip edge. */
export const APPLIED_EDGE_EPS_SEC = 1e-3;
const SEARCH_ULP_PAD_SEC = 1e-9;

type AppliedTickKind = "seam" | "edge";

export interface AppliedTick {
  key: string;
  recordId: string;
  mute: boolean;
  sec: number;
}

type AnchorSide = "end" | "start" | "inside";

interface Anchor {
  sourceSec: number;
  side: AnchorSide;
  /** Timeline second the record stored for this edge; breaks ties between clips sharing a source clock. */
  nearSec: number | null;
}

interface RecordAnchors {
  kind: AppliedTickKind;
  anchors: Anchor[];
  clipIds?: string[];
  timelineSecs?: number[];
}

/** ``params.split_source_by_track[trackId]``, the left clip's source_end at the split. */
export function splitSourceFor(
  record: AppliedEditRecord,
  trackId: string,
): number | null {
  const bySource = record.params?.split_source_by_track;
  if (bySource && typeof bySource === "object") {
    const value = (bySource as Record<string, unknown>)[trackId];
    if (typeof value === "number") {
      return value;
    }
  }
  return null;
}

/** Seam anchors (left clip's end, right clip's start) for a removal record. */
function seamAnchors(
  record: AppliedEditRecord,
  trackId: string,
): RecordAnchors {
  const pair = sourcePairFor(record, trackId);
  if (!pair) return { kind: "seam", anchors: [] };
  return {
    kind: "seam",
    anchors: [
      { sourceSec: pair[0], side: "end", nearSec: record.timeline_start },
      { sourceSec: pair[1], side: "start", nearSec: record.timeline_end },
    ],
  };
}

/**
 * Source-clock anchors a record implies for one track, before projection through clips.
 *
 * Every ``operation`` the server writes to ``editorial.edit_log`` has its own ``case``;
 * ``tests/test_gui_readiness.py`` fails when a new one is added without one.
 */
export function recordAnchors(
  record: AppliedEditRecord,
  trackId: string,
): RecordAnchors {
  if (isMuteRecord(record) && record.operation !== "edit_selected_range") {
    const pair = sourcePairFor(record, trackId);
    if (!pair) return { kind: "edge", anchors: [] };
    return {
      kind: "edge",
      anchors: [
        { sourceSec: pair[0], side: "inside", nearSec: record.timeline_start },
        { sourceSec: pair[1], side: "inside", nearSec: record.timeline_end },
      ],
    };
  }
  switch (record.operation) {
    case "edit_selected_range": {
      const target = record.params?.exact_range as ExactRangeTarget | undefined;
      const muted = isMuteRecord(record);
      const timelineSecs: number[] = [];
      if (
        target?.kind === "exact_range" &&
        Array.isArray(target.clips) &&
        Array.isArray(target.intervals)
      ) {
        for (const clip of target.clips) {
          if (clip.track_id !== trackId) continue;
          const clipEnd = clipTimelineEnd(clip);
          for (const interval of target.intervals) {
            const start = Math.max(interval.start, clip.timeline_start);
            const end = Math.min(interval.end, clipEnd);
            if (end <= start) continue;
            timelineSecs.push(start, end);
          }
        }
      }
      return { kind: muted ? "edge" : "seam", anchors: [], timelineSecs };
    }
    case "trim_clip_edge": {
      const edge = record.params?.edge;
      if (edge === "in" && record.source_start != null) {
        return {
          kind: "edge",
          anchors: [
            {
              sourceSec: record.source_start,
              side: "start",
              nearSec: record.timeline_start,
            },
          ],
        };
      }
      if (edge === "out" && record.source_end != null) {
        return {
          kind: "edge",
          anchors: [
            {
              sourceSec: record.source_end,
              side: "end",
              nearSec: record.timeline_end,
            },
          ],
        };
      }
      return { kind: "edge", anchors: [] };
    }
    case "split_clips_at":
    case "approve_split": {
      const s = splitSourceFor(record, trackId);
      if (s == null) return { kind: "edge", anchors: [] };
      return {
        kind: "edge",
        anchors: [
          { sourceSec: s, side: "end", nearSec: record.timeline_start },
          { sourceSec: s, side: "start", nearSec: record.timeline_start },
        ],
      };
    }
    case "roll_clip_join": {
      if (record.source_start == null || record.source_end == null) {
        return { kind: "edge", anchors: [] };
      }
      return {
        kind: "edge",
        anchors: [
          {
            sourceSec: record.source_start,
            side: "end",
            nearSec: record.timeline_start,
          },
          {
            sourceSec: record.source_end,
            side: "start",
            nearSec: record.timeline_end,
          },
        ],
      };
    }
    case "fill_with_room_tone":
    case "move_clips": {
      const clips = record.params?.clips;
      const clipIds = Array.isArray(clips)
        ? clips
            .filter(
              (c): c is { clip_id: string; track_id: string } =>
                !!c &&
                typeof c === "object" &&
                (c as Record<string, unknown>).track_id === trackId &&
                typeof (c as Record<string, unknown>).clip_id === "string",
            )
            .map((c) => c.clip_id)
        : [];
      return { kind: "edge", anchors: [], clipIds };
    }
    case "ripple_delete":
    case "punch_delete":
    case "approve_edits":
    case "apply_prefix_edits":
      return seamAnchors(record, trackId);
    case "ripple_delete_clips":
    case "delete_clips":
      // Recorded by clip id with no source clocks: no tick, and no list shows it since #2293.
      return { kind: "seam", anchors: [] };
    case "balance_levels":
    case "debleed_tracks":
    case "extract_room_tone_beds":
    case "fill_gate_holes":
      // Track-wide pipeline auto-edits have no point seam tick.
      return { kind: "edge", anchors: [] };
    default:
      // Unknown or legacy operation: best effort from its source clocks.
      return seamAnchors(record, trackId);
  }
}

/** Timeline second an indexed hit list maps to nearest `nearSec` (ties broken by clip order). */
function nearestIndexedSec(
  hits: readonly IndexedClip[],
  secOf: (clip: ClipRow) => number | null,
  nearSec: number | null,
): number | null {
  let bestSec: number | null = null;
  let bestDist = Number.POSITIVE_INFINITY;
  let bestOrder = Number.POSITIVE_INFINITY;
  for (const { clip, order } of hits) {
    const sec = secOf(clip);
    if (sec == null) continue;
    if (nearSec == null) {
      if (order < bestOrder) {
        bestOrder = order;
        bestSec = sec;
      }
      continue;
    }
    const dist = Math.abs(sec - nearSec);
    if (dist < bestDist || (dist === bestDist && order < bestOrder)) {
      bestDist = dist;
      bestOrder = order;
      bestSec = sec;
    }
  }
  return bestSec;
}

/** Timeline second an anchor maps to via `clips`, or null when it no longer matches any clip. */
export function anchorToTimeline(
  anchor: Anchor,
  clips: readonly ClipRow[],
): number | null {
  const index = clipIndex(clips);
  if (anchor.side === "end") {
    const hits = index.sourceEndBetween(
      anchor.sourceSec - APPLIED_EDGE_EPS_SEC - SEARCH_ULP_PAD_SEC,
      anchor.sourceSec + APPLIED_EDGE_EPS_SEC + SEARCH_ULP_PAD_SEC,
    );
    return nearestIndexedSec(
      hits,
      (c) =>
        Math.abs(c.source_end - anchor.sourceSec) <= APPLIED_EDGE_EPS_SEC
          ? c.timeline_end
          : null,
      anchor.nearSec,
    );
  }
  if (anchor.side === "start") {
    const hits = index.sourceStartBetween(
      anchor.sourceSec - APPLIED_EDGE_EPS_SEC - SEARCH_ULP_PAD_SEC,
      anchor.sourceSec + APPLIED_EDGE_EPS_SEC + SEARCH_ULP_PAD_SEC,
    );
    return nearestIndexedSec(
      hits,
      (c) =>
        Math.abs(c.source_start - anchor.sourceSec) <= APPLIED_EDGE_EPS_SEC
          ? c.timeline_start
          : null,
      anchor.nearSec,
    );
  }
  const hits = index.overlappingSource(
    anchor.sourceSec - TIME_EPS_SEC - SEARCH_ULP_PAD_SEC,
    anchor.sourceSec + TIME_EPS_SEC + SEARCH_ULP_PAD_SEC,
  );
  return nearestIndexedSec(
    hits,
    (c) => sourceSecInClipToTimeline(c, anchor.sourceSec),
    anchor.nearSec,
  );
}

function edgeSecs(
  record: AppliedEditRecord,
  trackId: string,
  clips: readonly ClipRow[],
): number[] {
  const { kind, anchors, clipIds, timelineSecs } = recordAnchors(
    record,
    trackId,
  );
  if (kind !== "edge") return [];
  if (timelineSecs) return timelineSecs;
  const secs: number[] = [];
  for (const anchor of anchors) {
    const sec = anchorToTimeline(anchor, clips);
    if (sec != null) {
      secs.push(sec);
    }
  }
  if (clipIds && clipIds.length > 0) {
    const { byId } = clipIndex(clips);
    for (const clipId of clipIds) {
      const clip = byId.get(clipId);
      if (clip) {
        secs.push(clip.timeline_start);
      }
    }
  }
  return secs;
}

export function appliedEditTicks(
  records: readonly AppliedEditRecord[],
  trackId: string,
  clips: readonly ClipRow[],
): AppliedTick[] {
  const out: AppliedTick[] = [];
  for (const record of records) {
    if (!record.track_ids.includes(trackId)) {
      continue;
    }
    const secs = edgeSecs(record, trackId, clips);
    const mute = isMuteRecord(record);
    const deduped: number[] = [];
    for (const sec of secs) {
      if (!deduped.some((s) => Math.abs(s - sec) <= APPLIED_EDGE_EPS_SEC)) {
        deduped.push(sec);
      }
    }
    deduped.forEach((sec, i) => {
      out.push({
        key: `${record.id}:${i}`,
        recordId: record.id,
        mute,
        sec,
      });
    });
  }
  return out;
}

export const SEAM_MATCH_SEC = 0.02;

/** Binary-search visible slice of timeline-sorted `ticks` inside `viewWindow`. */
export function visibleAppliedTicks(
  ticks: readonly AppliedTick[],
  secs: readonly number[],
  zoomPxPerSec: number,
  viewWindow: LaneViewportWindow | null,
): readonly AppliedTick[] {
  if (!viewWindow || zoomPxPerSec <= 0 || ticks.length === 0) {
    return ticks;
  }
  if (
    !Number.isFinite(zoomPxPerSec) ||
    !Number.isFinite(viewWindow.leftPx) ||
    !Number.isFinite(viewWindow.rightPx)
  ) {
    return ticks.filter((tick) => {
      const xPx = tick.sec * zoomPxPerSec;
      return xPx >= viewWindow.leftPx && xPx <= viewWindow.rightPx;
    });
  }
  const leftSec = viewWindow.leftPx / zoomPxPerSec;
  const rightSec = viewWindow.rightPx / zoomPxPerSec;
  const leftEps = Math.max(1e-9, Math.abs(leftSec) * 1e-12);
  const rightEps = Math.max(1e-9, Math.abs(rightSec) * 1e-12);
  let start = lowerBound(secs, leftSec - leftEps);
  let end = upperBound(secs, rightSec + rightEps);
  while (start < end && ticks[start]!.sec * zoomPxPerSec < viewWindow.leftPx) {
    start += 1;
  }
  while (
    end > start &&
    ticks[end - 1]!.sec * zoomPxPerSec > viewWindow.rightPx
  ) {
    end -= 1;
  }
  return ticks.slice(start, end);
}
