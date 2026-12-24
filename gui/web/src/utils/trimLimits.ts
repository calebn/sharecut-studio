/**
 * Where a clip's trim edge may go: the one client mirror of
 * `engines/clips_ops.trim_edge_limits`. A held nudge, a handle drag and the
 * peer a ripple preview moves all clamp here, so none of them previews a place
 * the save would refuse. `contracts/trim-edge-limits.json` pins it to the server.
 * A clip with a timing map also stops at its own corrections, as the server does
 * (`utils/stepClearance.ts`). The pair is returned as the server computes it, so
 * `lo > hi` is possible: that means no legal range (`hasTrimRange`).
 */

import { MIN_EDGE_SPAN_SEC, TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import { type EditMode, type TrimEdge } from "./clipEdgePreview";
import { clipTimeScale } from "./clipTiming";
import { sameRecording } from "./recordingIdentity";
import { firstStepClearance, lastStepClearance } from "./stepClearance";

/** `trim_edge_limits`' own tolerance when it looks for the next or previous clip in time. */
const EPS = TIME_EPS_SEC;

/** Source seconds a trim edge may move to. */
export interface TrimLimits {
  lo: number;
  hi: number;
}

/**
 * The range `lane[index]`'s `edge` may move to (`lane` in timeline order).
 * Expansion stops at the neighbour's source when it is the same recording, and at
 * the clip's own recording's end when that is known. A gap trim moves only this
 * edge, so it also stops at the next clip in time (out) or the previous one (in).
 * That room is timeline time, which a drifting recorder plays at its own rate.
 */
export function trimEdgeLimits(
  lane: readonly ClipRow[],
  index: number,
  edge: TrimEdge,
  mode: EditMode,
): TrimLimits {
  const clip = lane[index];
  if (!clip) throw new Error(`no clip at lane index ${index}`);
  const prev = lane[index - 1];
  const next = lane[index + 1];
  if (edge === "out") {
    let hi = clip.source_duration_sec ?? clip.source_end;
    if (next && sameRecording(clip, next)) hi = Math.min(hi, next.source_start);
    if (mode === "gap") {
      let minFollowing = Number.POSITIVE_INFINITY;
      let hasFollowing = false;
      for (let i = 0; i < lane.length; i += 1) {
        if (i === index) continue;
        const c = lane[i];
        if (!c) continue;
        if (c.timeline_start >= clip.timeline_end - EPS) {
          if (!hasFollowing || c.timeline_start < minFollowing) {
            minFollowing = c.timeline_start;
            hasFollowing = true;
          }
        }
      }
      if (hasFollowing) {
        const room = minFollowing - clip.timeline_end;
        hi = Math.min(
          hi,
          clip.source_end + Math.max(0, room) / clipTimeScale(clip),
        );
      }
    }
    return {
      lo: Math.max(
        clip.source_start + MIN_EDGE_SPAN_SEC,
        lastStepClearance(clip),
      ),
      hi,
    };
  }
  let lo = prev && sameRecording(clip, prev) ? Math.max(0, prev.source_end) : 0;
  if (mode === "gap") {
    let maxPreceding = 0;
    for (let i = 0; i < lane.length; i += 1) {
      if (i === index) continue;
      const c = lane[i];
      if (!c) continue;
      if (
        c.timeline_end <= clip.timeline_start + EPS &&
        c.timeline_end > maxPreceding
      ) {
        maxPreceding = c.timeline_end;
      }
    }
    const room = clip.timeline_start - maxPreceding;
    lo = Math.max(
      lo,
      clip.source_start - Math.max(0, room) / clipTimeScale(clip),
    );
  }
  return {
    lo,
    hi: Math.min(clip.source_end - MIN_EDGE_SPAN_SEC, firstStepClearance(clip)),
  };
}

/**
 * Whether `limits` leave an edge anywhere to go (strictly as the server: it
 * refuses on `lo > hi`, `ripple.py` and `boundary.py`). `trim_edge_limits` can return
 * `lo > hi` (a neighbour or the media end is past a timing correction); the
 * server then refuses the trim (`trim_no_legal_range`), so a caller must not
 * move, preview or save that edge rather than clamp into the inverted pair.
 */
export function hasTrimRange(limits: TrimLimits): boolean {
  return limits.lo <= limits.hi;
}

/** `value` moved inside `limits`, as `plan_trim` clamps the edge it is asked for. */
export function clampToTrimLimits(value: number, limits: TrimLimits): number {
  return Math.min(Math.max(value, limits.lo), limits.hi);
}

/**
 * What a handle drag clamps to: the `in` edge's lowest and the `out` edge's
 * highest source second of `lane[index]`. The span the clip keeps comes from
 * the clip itself (`clampTrimSourceSec`).
 */
export function trimNeighborBounds(
  lane: readonly ClipRow[],
  index: number,
  mode: EditMode,
): { neighborLo: number; neighborHi: number } {
  return {
    neighborLo: trimEdgeLimits(lane, index, "in", mode).lo,
    neighborHi: trimEdgeLimits(lane, index, "out", mode).hi,
  };
}
