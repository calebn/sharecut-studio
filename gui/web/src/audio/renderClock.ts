import type { ClipRow } from "../types/project";

const JOIN_EPSILON_SEC = 1e-6;

function borrowSec(left: ClipRow, right: ClipRow): number {
  if (
    right.join_in_mode !== "crossfade" ||
    right.join_left_clip_id !== left.id ||
    right.join_crossfade_blocked
  )
    return 0;
  if (left.source_duration_sec === null || right.source_duration_sec === null)
    return 0;
  const room = Math.min(
    right.join_borrow_sec ?? 0,
    right.source_start,
    (left.source_end - left.source_start) * 0.25,
    (right.source_end - right.source_start) * 0.25,
    left.source_duration_sec - left.source_end,
  );
  return Math.max(0, room);
}

/**
 * Place each lane's clips as render does. A blending crossfade centres on the
 * seam: the left clip plays on past its end and the right clip starts before
 * its start, each by `borrowOut` / `borrowIn` seconds of its recording, so the
 * join adds and removes no time. Every other clip plays where the timeline puts
 * it, so a gap renders as silence however short it is and no clip shifts the
 * lane (#2496). `placed` clips start where their own audio
 * starts on the render clock; `overlapIn` / `overlapOut` are the blend lengths
 * that replace the edge fades: twice the borrow, plus the span the two clips
 * share on the timeline when the right clip starts before the left one ends, whose
 * body then starts at its borrowed head so the lane keeps its clock (#4885).
 */
export function placeLikeRender(clips: readonly ClipRow[]): {
  readonly placed: readonly ClipRow[];
  readonly overlapIn: ReadonlyMap<string, number>;
  readonly overlapOut: ReadonlyMap<string, number>;
  readonly borrowIn: ReadonlyMap<string, number>;
  readonly borrowOut: ReadonlyMap<string, number>;
  /** Clock shift once `clip` is placed: always 0, since no gap moves a lane (#2496). */
  readonly shiftAfter: ReadonlyMap<string, number>;
} {
  const overlapIn = new Map<string, number>();
  const overlapOut = new Map<string, number>();
  const borrowIn = new Map<string, number>();
  const borrowOut = new Map<string, number>();
  const placedStart = new Map<string, number>();
  const shiftAfter = new Map<string, number>();
  const byTrack = new Map<string, ClipRow[]>();
  for (const clip of clips) {
    const lane = byTrack.get(clip.track_id);
    if (lane) lane.push(clip);
    else byTrack.set(clip.track_id, [clip]);
  }
  for (const lane of byTrack.values()) {
    const ordered = [...lane].sort(
      (a, b) => a.timeline_start - b.timeline_start,
    );
    ordered.forEach((clip, index) => {
      const prev = ordered[index - 1];
      const h = prev ? borrowSec(prev, clip) : 0;
      if (prev && h > 0) {
        borrowIn.set(clip.id, h);
        borrowOut.set(prev.id, h);
      }
    });
    let prev: ClipRow | undefined;
    let componentEnd = Number.NaN;
    let declaredEnd = Number.NaN;
    for (const clip of ordered) {
      const hIn = borrowIn.get(clip.id) ?? 0;
      const hOut = borrowOut.get(clip.id) ?? 0;
      const body =
        Math.max(0, clip.timeline_end - clip.timeline_start) + hIn + hOut;
      let start: number;
      if (prev && hIn > 0) {
        const shared = Math.max(0, declaredEnd - clip.timeline_start);
        const overlap = 2 * hIn + (shared > JOIN_EPSILON_SEC ? shared : 0);
        overlapIn.set(clip.id, overlap);
        overlapOut.set(prev.id, overlap);
        start = componentEnd - overlap;
        componentEnd += body - overlap;
        declaredEnd = Math.max(declaredEnd, clip.timeline_end);
      } else {
        // Every clip plays at its timeline start: no gap moves the lane (#2496).
        start = Math.max(0, clip.timeline_start);
        componentEnd =
          prev && Math.abs(start - componentEnd) <= 1e-6
            ? componentEnd + body
            : start + body;
        declaredEnd = clip.timeline_end;
      }
      placedStart.set(clip.id, start + hIn);
      shiftAfter.set(clip.id, 0);
      prev = clip;
    }
  }
  const placed = clips.map((clip) => {
    const start = placedStart.get(clip.id) ?? clip.timeline_start;
    return start === clip.timeline_start
      ? clip
      : {
          ...clip,
          timeline_start: start,
          timeline_end: start + (clip.timeline_end - clip.timeline_start),
        };
  });
  return {
    placed,
    overlapIn,
    overlapOut,
    borrowIn,
    borrowOut,
    shiftAfter,
  };
}

/** Float noise from `start + (end - start)` is not a shift. */
const IDENTITY_EPS_SEC = 1e-9;

interface LaneEntry {
  readonly id: string;
  readonly authoredStart: number;
  readonly authoredEnd: number;
  readonly placedStart: number;
  readonly placedEnd: number;
  readonly shiftAfter: number;
}

/**
 * The render's clock, per lane (#1888). A project keeps authored clip times;
 * `timeline_render._place_clips` plays each lane on a clock that only a closed
 * join gap moves (a blending crossfade borrows instead). A clip's offset is its placed
 * start less its authored start (0 or negative). The two clips of a blending
 * join overlap on the render clock, so a lane's authored-to-rendered map is
 * not one-to-one there: pass the clip you mean as `clipId`.
 */
export interface RenderClock {
  /** True when no lane is shifted, so every conversion is the identity. */
  readonly identity: boolean;
  /** Seconds the clip's start moves on the render clock (0 when unshifted). */
  offsetOf(clipId: string): number;
  /** Authored second to render-clock second on `trackId`, through `clipId` when given. */
  renderedAt(trackId: string, authoredSec: number, clipId?: string): number;
  /** Render-clock second back to authored; in a join's overlap the clip named by `clipId`, else the later one. */
  authoredAt(trackId: string, renderedSec: number, clipId?: string): number;
}

export function buildRenderClock(clips: readonly ClipRow[]): RenderClock {
  const { placed, shiftAfter } = placeLikeRender(clips);
  const lanes = new Map<string, LaneEntry[]>();
  const byId = new Map<string, LaneEntry>();
  let identity = true;
  clips.forEach((clip, index) => {
    const at = placed[index];
    if (!at) return;
    const entry: LaneEntry = {
      id: clip.id,
      authoredStart: clip.timeline_start,
      authoredEnd: clip.timeline_end,
      placedStart: at.timeline_start,
      placedEnd: at.timeline_end,
      shiftAfter: shiftAfter.get(clip.id) ?? 0,
    };
    if (
      Math.abs(entry.placedStart - entry.authoredStart) > IDENTITY_EPS_SEC ||
      Math.abs(entry.shiftAfter) > IDENTITY_EPS_SEC
    )
      identity = false;
    byId.set(clip.id, entry);
    const lane = lanes.get(clip.track_id);
    if (lane) lane.push(entry);
    else lanes.set(clip.track_id, [entry]);
  });
  for (const lane of lanes.values()) {
    lane.sort((a, b) => a.authoredStart - b.authoredStart);
  }
  const offset = (entry: LaneEntry) => entry.placedStart - entry.authoredStart;
  return {
    identity,
    offsetOf: (clipId) => {
      const entry = byId.get(clipId);
      return entry ? offset(entry) : 0;
    },
    renderedAt: (trackId, authoredSec, clipId) => {
      if (identity) return authoredSec;
      const hinted = clipId == null ? undefined : byId.get(clipId);
      if (hinted) return authoredSec + offset(hinted);
      const lane = lanes.get(trackId) ?? [];
      let started: LaneEntry | undefined;
      let containing: LaneEntry | undefined;
      for (const entry of lane) {
        if (entry.authoredStart > authoredSec) break;
        started = entry;
        if (authoredSec < entry.authoredEnd) containing = entry;
      }
      if (containing) return authoredSec + offset(containing);
      return started ? authoredSec - started.shiftAfter : authoredSec;
    },
    authoredAt: (trackId, renderedSec, clipId) => {
      if (identity) return renderedSec;
      const hinted = clipId == null ? undefined : byId.get(clipId);
      if (hinted) return renderedSec - offset(hinted);
      const lane = lanes.get(trackId) ?? [];
      let containing: LaneEntry | undefined;
      let ended: LaneEntry | undefined;
      for (const entry of lane) {
        if (renderedSec >= entry.placedStart && renderedSec < entry.placedEnd)
          containing = entry;
        if (entry.placedEnd <= renderedSec) ended = entry;
      }
      if (containing) return renderedSec - offset(containing);
      return ended ? renderedSec + ended.shiftAfter : renderedSec;
    },
  };
}
