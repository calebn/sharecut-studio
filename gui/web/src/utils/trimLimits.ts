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

/** Below this length, a direct linear scan beats allocating a cached lookup. */
const DIRECT_SCAN_LIMIT = 16;

type SecEntry = { readonly sec: number; readonly index: number };

type GapLookup = {
  readonly length: number;
  readonly first: ClipRow | undefined;
  readonly last: ClipRow | undefined;
  readonly byStart: readonly SecEntry[] | null;
  readonly byEnd: readonly SecEntry[] | null;
};

const gapCache = new WeakMap<readonly ClipRow[], GapLookup>();

function buildSortedEntries(
  lane: readonly ClipRow[],
  valueOf: (clip: ClipRow) => number,
): SecEntry[] {
  const entries: SecEntry[] = [];
  for (let i = 0; i < lane.length; i += 1) {
    const clip = lane[i];
    if (!clip) continue;
    const sec = valueOf(clip);
    if (!Number.isNaN(sec)) entries.push({ sec, index: i });
  }
  entries.sort((a, b) => (a.sec < b.sec ? -1 : a.sec > b.sec ? 1 : 0));
  return entries;
}

function getGapLookup(lane: readonly ClipRow[]): GapLookup {
  const n = lane.length;
  const cached = gapCache.get(lane);
  if (
    cached &&
    cached.length === n &&
    cached.first === lane[0] &&
    cached.last === lane[n - 1]
  ) {
    return cached;
  }
  let startSorted = true;
  let endSorted = true;
  let prevStart = Number.NEGATIVE_INFINITY;
  let prevEnd = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < n; i += 1) {
    const c = lane[i];
    if (!c) {
      startSorted = false;
      endSorted = false;
      break;
    }
    const s = c.timeline_start;
    const e = c.timeline_end;
    if (Number.isNaN(s) || s < prevStart) startSorted = false;
    else prevStart = s;
    if (Number.isNaN(e) || e < prevEnd) endSorted = false;
    else prevEnd = e;
    if (!startSorted && !endSorted) break;
  }
  const built: GapLookup = {
    length: n,
    first: lane[0],
    last: lane[n - 1],
    byStart: startSorted
      ? null
      : buildSortedEntries(lane, (c) => c.timeline_start),
    byEnd: endSorted ? null : buildSortedEntries(lane, (c) => c.timeline_end),
  };
  gapCache.set(lane, built);
  return built;
}

function findMinFollowing(
  lane: readonly ClipRow[],
  index: number,
  threshold: number,
): number | null {
  if (Number.isNaN(threshold)) return null;
  if (lane.length <= DIRECT_SCAN_LIMIT) {
    let minFollowing = Number.POSITIVE_INFINITY;
    let hasFollowing = false;
    for (let i = 0; i < lane.length; i += 1) {
      if (i === index) continue;
      const c = lane[i];
      if (!c) continue;
      if (c.timeline_start >= threshold) {
        if (!hasFollowing || c.timeline_start < minFollowing) {
          minFollowing = c.timeline_start;
          hasFollowing = true;
        }
      }
    }
    return hasFollowing ? minFollowing : null;
  }
  const { byStart } = getGapLookup(lane);
  if (byStart === null) {
    let lo = 0;
    let hi = lane.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (lane[mid]!.timeline_start < threshold) lo = mid + 1;
      else hi = mid;
    }
    if (lo === index) lo += 1;
    return lo < lane.length ? lane[lo]!.timeline_start : null;
  }
  let lo = 0;
  let hi = byStart.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (byStart[mid]!.sec < threshold) lo = mid + 1;
    else hi = mid;
  }
  if (lo < byStart.length && byStart[lo]!.index === index) lo += 1;
  return lo < byStart.length ? byStart[lo]!.sec : null;
}

function findMaxPreceding(
  lane: readonly ClipRow[],
  index: number,
  threshold: number,
): number {
  if (Number.isNaN(threshold)) return 0;
  if (lane.length <= DIRECT_SCAN_LIMIT) {
    let maxPreceding = 0;
    for (let i = 0; i < lane.length; i += 1) {
      if (i === index) continue;
      const c = lane[i];
      if (!c) continue;
      if (c.timeline_end <= threshold && c.timeline_end > maxPreceding) {
        maxPreceding = c.timeline_end;
      }
    }
    return maxPreceding;
  }
  const { byEnd } = getGapLookup(lane);
  if (byEnd === null) {
    let lo = 0;
    let hi = lane.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (lane[mid]!.timeline_end <= threshold) lo = mid + 1;
      else hi = mid;
    }
    let pos = lo - 1;
    if (pos === index) pos -= 1;
    if (pos < 0) return 0;
    const end = lane[pos]!.timeline_end;
    return end > 0 ? end : 0;
  }
  let lo = 0;
  let hi = byEnd.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (byEnd[mid]!.sec <= threshold) lo = mid + 1;
    else hi = mid;
  }
  let pos = lo - 1;
  if (pos >= 0 && byEnd[pos]!.index === index) pos -= 1;
  if (pos < 0) return 0;
  const end = byEnd[pos]!.sec;
  return end > 0 ? end : 0;
}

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
      const minFollowing = findMinFollowing(
        lane,
        index,
        clip.timeline_end - EPS,
      );
      if (minFollowing !== null) {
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
    const maxPreceding = findMaxPreceding(
      lane,
      index,
      clip.timeline_start + EPS,
    );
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
