/**
 * Ripple during a trim (#1135, #1154). A ripple trim closes or opens time on
 * every track `rippleTrackIds` names, so speakers stay in sync. A drag draws
 * that on every one of those lanes (arrows to where later clips go, the span
 * a lane loses), and a held nudge previews it in the project
 * (`trimDraft`). A gap trim moves nothing else.
 *
 * This mirrors `edits/ripple.py` (`ripple_track_ids`, `plan_trim`,
 * `apply_trim_geometry`); `contracts/ripple-scope.json` pins both sides. The
 * limits a peer's edge moves within come from `trimEdgeLimits`
 * (`contracts/trim-edge-limits.json`).
 */

import {
  TIME_EPS_SEC as EPS,
  RIPPLE_EDGE_EPS_SEC,
} from "../types/limits.generated";
import type { ClipRow, ProjectView, TrackView } from "../types/project";
import type { EditMode, TrimEdge } from "./clipEdgePreview";
import {
  clipTimelineEnd,
  clipTimeScale,
  clipTimingDelta,
  clipVirtualPieces,
  pieceTimelineEnd,
  stepsWithin,
} from "./clipTiming";
import {
  endAfterInsert,
  remapIntervalForCut,
  remapProgramForCut,
  shiftProgramForInsert,
  startAfterInsert,
} from "./programRemap";
import { clampToTrimLimits, hasTrimRange, trimEdgeLimits } from "./trimLimits";

export type Span = { start: number; end: number };

/** A ripple trim being previewed: the trimmed clip as saved and its change in length. */
export interface RippleTrim {
  clipId: string;
  /** The trimmed clip's lane. */
  trackId: string;
  edge: TrimEdge;
  /** The trimmed clip's saved timeline start and end (s). */
  startSec: number;
  endSec: number;
  /** Its change in length (s): negative closes time, positive opens it. */
  deltaSec: number;
}

export type LaneRipple =
  | {
      kind: "edge";
      anchor: { clipId: string; edge: TrimEdge };
      deltaSec: number;
      cut: Span | null;
    }
  | { kind: "splice"; fromSec: number; deltaSec: number; cut: Span | null };

/** One downstream move a ripple preview draws: a clip, or the part of one, from `fromSec` to `toSec`. */
export interface RippleMove {
  key: string;
  fromSec: number;
  toSec: number;
}

/** Tracks a ripple moves: every dialogue track, then any edited track that is not one. */
export function rippleTrackIds(
  tracks: readonly Pick<TrackView, "id" | "role">[],
  editedTrackIds: Iterable<string>,
): string[] {
  const scope = tracks.filter((t) => t.role === "dialogue").map((t) => t.id);
  for (const id of new Set(editedTrackIds)) {
    if (!scope.includes(id) && tracks.some((t) => t.id === id)) scope.push(id);
  }
  return scope;
}

/** The ripple of trimming `clip` to `trimmed`, or null when nothing else moves. */
export function rippleTrimOf(
  clip: ClipRow,
  trimmed: { edge: TrimEdge; sourceStart: number; sourceEnd: number },
  mode: EditMode,
): RippleTrim | null {
  // `plan_trim`: the timeline moves by the source change at the clip's rate.
  const deltaSec =
    (trimmed.sourceEnd -
      trimmed.sourceStart -
      (clip.source_end - clip.source_start)) *
    clipTimeScale(clip);
  if (mode === "gap" || Math.abs(deltaSec) < EPS) return null;
  return {
    clipId: clip.id,
    trackId: clip.track_id,
    edge: trimmed.edge,
    startSec: clip.timeline_start,
    endSec: clip.timeline_end,
    deltaSec,
  };
}

/**
 * The clip on another lane whose `edge` sits at `instant` and can move as far
 * as the trimmed one (`plan_trim`'s peer): it moves its own edge by `deltaSec`
 * instead of the lane splitting around it. Its limits are the ones the server
 * applies to it (`trimEdgeLimits`).
 */
function movingPeer(
  lane: readonly ClipRow[],
  edge: TrimEdge,
  instant: number,
  deltaSec: number,
): ClipRow | null {
  const i = lane.findIndex(
    (c) =>
      Math.abs((edge === "in" ? c.timeline_start : c.timeline_end) - instant) <=
      RIPPLE_EDGE_EPS_SEC,
  );
  const peer = lane[i];
  if (!peer) return null;
  const sourceDelta = deltaSec / clipTimeScale(peer);
  const target =
    edge === "in"
      ? peer.source_start - sourceDelta
      : peer.source_end + sourceDelta;
  // An inverted pair (no legal range) holds no target, so no peer moves.
  const { lo, hi } = trimEdgeLimits(lane, i, edge, "ripple");
  return target >= lo - EPS && target <= hi + EPS ? peer : null;
}

/** The timeline time that `trim` closes or opens at. */
const rippleInstant = ({ edge, startSec, endSec }: RippleTrim): number =>
  edge === "in" ? startSec : endSec;

/** The span that a shortening `trim` takes out of the timeline. */
function rippleCut(trim: RippleTrim): Span | null {
  const { deltaSec, edge } = trim;
  if (deltaSec >= 0) return null;
  const instant = rippleInstant(trim);
  return edge === "out"
    ? { start: instant + deltaSec, end: instant }
    : { start: instant, end: instant - deltaSec };
}

/** What `trim` does to the lane of `track` (its clips `lane`), or null when it is outside `scope`. */
export function laneRipple(
  trim: RippleTrim,
  track: Pick<TrackView, "id">,
  lane: readonly ClipRow[],
  scope: readonly string[],
): LaneRipple | null {
  if (!scope.includes(track.id)) return null;
  const { deltaSec, edge } = trim;
  if (track.id === trim.trackId) {
    return {
      kind: "edge",
      anchor: { clipId: trim.clipId, edge },
      deltaSec,
      cut: null,
    };
  }
  const instant = rippleInstant(trim);
  const found = movingPeer(lane, edge, instant, deltaSec);
  const cut = rippleCut(trim);
  if (found) {
    return {
      kind: "edge",
      anchor: { clipId: found.id, edge },
      deltaSec,
      cut,
    };
  }
  if (cut) return { kind: "splice", fromSec: cut.end, deltaSec, cut };
  return { kind: "splice", fromSec: instant, deltaSec, cut: null };
}

function followsEdge(anchor: ClipRow, other: ClipRow): boolean {
  return (
    other.timeline_start >= anchor.timeline_end - EPS ||
    (other.timeline_start > anchor.timeline_start + EPS &&
      other.timeline_end > anchor.timeline_end + EPS)
  );
}

/** The downstream moves `ripple` draws on `lane`: each later clip, and the tail of a clip it splits. */
export function rippleMoves(
  lane: readonly ClipRow[],
  ripple: LaneRipple | null,
): RippleMove[] {
  if (!ripple) return [];
  if (ripple.kind === "edge") {
    const anchor = lane.find((clip) => clip.id === ripple.anchor.clipId);
    if (!anchor) return [];
    return lane
      .filter((clip) => clip.id !== anchor.id && followsEdge(anchor, clip))
      .map((clip) => ({
        key: clip.id,
        fromSec: clip.timeline_start,
        toSec: clip.timeline_start + ripple.deltaSec,
      }));
  }
  const { fromSec, deltaSec } = ripple;
  const moves: RippleMove[] = [];
  for (const c of lane) {
    if (c.timeline_start >= fromSec - EPS) {
      moves.push({
        key: c.id,
        fromSec: c.timeline_start,
        toSec: c.timeline_start + deltaSec,
      });
    } else if (c.timeline_end > fromSec + EPS) {
      moves.push({
        key: `${c.id}:tail`,
        fromSec,
        toSec: fromSec + deltaSec,
      });
    }
  }
  return moves;
}

function timedSplitBoundary(clip: ClipRow, timelineSec: number) {
  for (const part of clipVirtualPieces(clip)) {
    if (timelineSec < part.tlA) {
      return { source: part.srcA, timeline: part.tlA };
    }
    if (timelineSec < pieceTimelineEnd(part)) {
      return {
        source: part.srcA + (timelineSec - part.tlA) / part.scale,
        timeline: timelineSec,
      };
    }
  }
  return { source: clip.source_end, timeline: clip.timeline_end };
}

/** Python's `f"{x:.0f}"`: the nearest integer, a tie to the even one. */
function roundHalfEven(x: number): number {
  const floor = Math.floor(x);
  const diff = x - floor;
  if (diff !== 0.5) return Math.round(x);
  return floor % 2 === 0 ? floor : floor + 1;
}

/** `clip`'s audio between timeline seconds `start` and `end`, moved by `shift`. */
function piece(
  clip: ClipRow,
  id: string,
  start: number,
  end: number,
  shift = 0,
): ClipRow {
  if (clip.timing?.steps.length || clip.timing?.drift_ppm) {
    const first = timedSplitBoundary(clip, start);
    const last = timedSplitBoundary(clip, end);
    const steps = stepsWithin(clip.timing, first.source, last.source);
    const drift = clip.timing.drift_ppm ?? 0;
    const largestMs = Math.round(
      Math.max(0, ...steps.map((step) => Math.abs(step.delta_sec))) * 1000,
    );
    const slice = {
      ...clip,
      id,
      source_start: first.source,
      source_end: last.source,
      timeline_start: first.timeline + shift,
      timing: steps.length || drift ? { ...clip.timing, steps } : undefined,
      timing_steps: steps.length || (drift ? 0 : undefined),
      // `ClipTiming.summary`: the corrections, then the clock drift.
      timing_summary:
        [
          steps.length > 1
            ? `${steps.length} corrections, largest ${Math.max(1, largestMs)} ms`
            : steps.length === 1
              ? "1 correction"
              : "",
          drift
            ? `clock drift ${drift > 0 ? "+" : ""}${roundHalfEven(drift)} ppm`
            : "",
        ]
          .filter(Boolean)
          .join(", ") || undefined,
    };
    return { ...slice, timeline_end: clipTimelineEnd(slice) };
  }
  return {
    ...clip,
    id,
    source_start: clip.source_start + (start - clip.timeline_start),
    source_end: clip.source_start + (end - clip.timeline_start),
    timeline_start: start + shift,
    timeline_end: end + shift,
  };
}

const TRIM_BEFORE_TIMELINE_ERROR =
  "This trim would move a following clip before the timeline starts. Try a smaller trim.";

/** `lane` as `ripple` leaves it (`remove_timeline_range_from_clips`, `ripple_insert_clips`). */
function rippledLane(lane: readonly ClipRow[], ripple: LaneRipple): ClipRow[] {
  if (ripple.kind === "edge") {
    const anchor = lane.find((clip) => clip.id === ripple.anchor.clipId);
    if (!anchor) return [...lane];
    return lane
      .map((clip) => {
        if (clip.id === anchor.id) {
          return ripple.anchor.edge === "in"
            ? {
                ...clip,
                source_start:
                  clip.source_start - ripple.deltaSec / clipTimeScale(clip),
                timeline_end: clip.timeline_end + ripple.deltaSec,
              }
            : {
                ...clip,
                source_end:
                  clip.source_end + ripple.deltaSec / clipTimeScale(clip),
                timeline_end: clip.timeline_end + ripple.deltaSec,
              };
        }
        if (!followsEdge(anchor, clip)) return clip;
        const start = clip.timeline_start + ripple.deltaSec;
        if (clip.timeline_start >= -EPS && start < -EPS) {
          throw new Error(TRIM_BEFORE_TIMELINE_ERROR);
        }
        return {
          ...clip,
          timeline_start: start,
          timeline_end: clip.timeline_end + ripple.deltaSec,
        };
      })
      .sort((a, b) => a.timeline_start - b.timeline_start);
  }
  const { fromSec, deltaSec, cut } = ripple;
  const out: ClipRow[] = [];
  for (const c of lane) {
    const start = c.timeline_start;
    const end = c.timeline_end;
    if (start >= fromSec - EPS) {
      out.push({
        ...c,
        timeline_start: start + deltaSec,
        timeline_end: end + deltaSec,
      });
    } else if (cut && end > cut.start + EPS) {
      const head = start < cut.start - EPS;
      if (head) out.push(piece(c, c.id, start, cut.start));
      if (end > cut.end + EPS) {
        out.push(
          piece(c, head ? `${c.id}:tail` : c.id, cut.end, end, deltaSec),
        );
      }
    } else if (!cut && end > fromSec + EPS) {
      out.push(piece(c, c.id, start, fromSec));
      out.push(piece(c, `${c.id}:tail`, fromSec, end, deltaSec));
    } else {
      out.push(c);
    }
  }
  return out;
}

/**
 * Rejects a trim whose ripple would pull any following clip before timeline
 * zero, without cloning or sorting lanes. Parity with `trimDraft`'s error path.
 */
export function assertTrimWithinTimeline(
  project: ProjectView,
  trackId: string,
  clipId: string,
  edge: TrimEdge,
  sourceSec: number,
  mode: EditMode,
): void {
  const clip = project.clips.tracks[trackId]?.find((c) => c.id === clipId);
  if (!clip) return;
  const sourceStart = edge === "in" ? sourceSec : clip.source_start;
  const sourceEnd = edge === "out" ? sourceSec : clip.source_end;
  const trim = rippleTrimOf(clip, { edge, sourceStart, sourceEnd }, mode);
  if (!trim || trim.deltaSec >= 0) return;
  const scope = rippleTrackIds(project.tracks, [trackId]);
  for (const track of project.tracks) {
    const lane = project.clips.tracks[track.id] ?? [];
    const ripple = laneRipple(trim, track, lane, scope);
    if (!ripple || ripple.kind !== "edge" || ripple.deltaSec >= 0) continue;
    const anchor = lane.find((c) => c.id === ripple.anchor.clipId);
    if (!anchor) continue;
    for (const c of lane) {
      if (c.id === anchor.id || !followsEdge(anchor, c)) continue;
      if (
        c.timeline_start >= -EPS &&
        c.timeline_start + ripple.deltaSec < -EPS
      ) {
        throw new Error(TRIM_BEFORE_TIMELINE_ERROR);
      }
    }
  }
}

/** The shots and overlays as `trim` leaves them (`move_project_program`). */
function rippledVideo(
  video: ProjectView["video"],
  trim: RippleTrim,
): ProjectView["video"] {
  if (!video) return video;
  const cut = rippleCut(trim);
  const { program } = cut
    ? remapProgramForCut(video, cut.start, cut.end)
    : shiftProgramForInsert(video, rippleInstant(trim), trim.deltaSec);
  return { ...video, ...program };
}

/**
 * `project` with `clipId`'s `edge` trimmed to `sourceSec` in `mode`, as the
 * saved trim will leave it: a held nudge previews this.
 */
export function trimDraft(
  project: ProjectView,
  trackId: string,
  clipId: string,
  edge: TrimEdge,
  sourceSec: number,
  mode: EditMode,
): ProjectView {
  const clip = project.clips.tracks[trackId]?.find((c) => c.id === clipId);
  if (!clip) return project;
  const sourceStart = edge === "in" ? sourceSec : clip.source_start;
  const sourceEnd = edge === "out" ? sourceSec : clip.source_end;
  const timelineStart =
    mode === "gap" && edge === "in"
      ? clip.timeline_start +
        (sourceStart - clip.source_start) * clipTimeScale(clip)
      : clip.timeline_start;
  const placed = {
    ...clip,
    source_start: sourceStart,
    source_end: sourceEnd,
    timeline_start: timelineStart,
  };
  // A row that names steps it does not carry keeps its own extra length.
  const trimmed: ClipRow = {
    ...placed,
    timeline_end: clip.timing
      ? clipTimelineEnd(placed)
      : timelineStart + (sourceEnd - sourceStart) + clipTimingDelta(clip),
  };
  const tracks = { ...project.clips.tracks };
  const trim = rippleTrimOf(clip, { edge, sourceStart, sourceEnd }, mode);
  if (trim) {
    const scope = rippleTrackIds(project.tracks, [trackId]);
    for (const track of project.tracks) {
      const lane = tracks[track.id] ?? [];
      const ripple = laneRipple(trim, track, lane, scope);
      if (ripple) tracks[track.id] = rippledLane(lane, ripple);
    }
  }
  tracks[trackId] = (tracks[trackId] ?? []).map((c) =>
    c.id === clipId ? trimmed : c,
  );
  return {
    ...project,
    clips: { ...project.clips, tracks },
    ...(trim ? { video: rippledVideo(project.video, trim) } : {}),
  };
}

export type PendingRippleStep =
  | { readonly kind: "cut"; readonly start: number; readonly end: number }
  | { readonly kind: "insert"; readonly at: number; readonly duration: number };

function rippleStepOf(trim: RippleTrim | null): PendingRippleStep | null {
  if (!trim) return null;
  const cut = rippleCut(trim);
  return cut
    ? { kind: "cut", start: cut.start, end: cut.end }
    : { kind: "insert", at: rippleInstant(trim), duration: trim.deltaSec };
}

/**
 * Apply `patchClipTrim` and also return the `PendingRippleStep` it produced
 * when `mode === "ripple"` shifted the timeline.
 */
export function patchClipTrimWithStep(
  project: ProjectView,
  clipId: string,
  edge: TrimEdge,
  sourceSec: number,
  mode: EditMode,
): { readonly project: ProjectView; readonly step: PendingRippleStep | null } {
  for (const [trackId, lane] of Object.entries(project.clips.tracks)) {
    const index = lane.findIndex((c) => c.id === clipId);
    if (index < 0) continue;
    const clip = lane[index]!;
    const limits = trimEdgeLimits(lane, index, edge, mode);
    // No legal range: the server refuses this trim, so nothing is previewed.
    if (!hasTrimRange(limits)) return { project, step: null };
    const target = clampToTrimLimits(sourceSec, limits);
    if (
      Math.abs(target - (edge === "in" ? clip.source_start : clip.source_end)) <
      1e-12
    )
      return { project, step: null };
    const sourceStart = edge === "in" ? target : clip.source_start;
    const sourceEnd = edge === "out" ? target : clip.source_end;
    const step = rippleStepOf(
      rippleTrimOf(clip, { edge, sourceStart, sourceEnd }, mode),
    );
    try {
      const trimmed = trimDraft(project, trackId, clipId, edge, target, mode);
      // `update_timeline_duration`: the saved trim ends the timeline at its last clip.
      let end = 0;
      for (const clips of Object.values(trimmed.clips.tracks)) {
        for (const c of clips) {
          if (c.timeline_end > end) end = c.timeline_end;
        }
      }
      return {
        project: end > 0 ? { ...trimmed, timeline_duration_sec: end } : trimmed,
        step,
      };
    } catch {
      return { project, step: null };
    }
  }
  return { project, step: null };
}

/**
 * `project` with a queued `TrimClipEdge` laid over it: `trimDraft` at the
 * place `plan_trim` clamps `sourceSec` to. It reads the clip's edge from
 * `project`, so a project that already holds the trim comes back unchanged
 * (the draft is invisible once the server's answer lands), and it ends the
 * timeline at its last clip as the saved trim does. A trim the server
 * would refuse (an unknown clip, a ripple that moves a clip before zero)
 * shows nothing; the command's own failure says why.
 */
export function patchClipTrim(
  project: ProjectView,
  clipId: string,
  edge: TrimEdge,
  sourceSec: number,
  mode: EditMode,
): ProjectView {
  return patchClipTrimWithStep(project, clipId, edge, sourceSec, mode).project;
}

export type TimedOverlaySpan = {
  readonly start?: number | null;
  readonly end?: number | null;
  readonly spanStart?: number;
  readonly spanEnd?: number;
  readonly originStart?: number;
  readonly originEnd?: number;
  readonly keepsLength?: boolean;
};

function undoInsertBound(
  bound: "start" | "end",
  value: number,
  step: Extract<PendingRippleStep, { kind: "insert" }>,
  effectiveStart: number | null | undefined,
): number | null {
  const cutEnd = step.at + step.duration;
  if (bound === "start") {
    if (value < step.at - EPS) return value;
    if (value >= cutEnd - EPS) return Math.max(0, value - step.duration);
    return null;
  }
  if (value < step.at - EPS) return value;
  if (
    value <= step.at + EPS &&
    effectiveStart != null &&
    effectiveStart < step.at - EPS
  ) {
    return value;
  }
  if (
    value > cutEnd + EPS ||
    (value >= cutEnd - EPS &&
      effectiveStart != null &&
      effectiveStart >= cutEnd - EPS)
  ) {
    return Math.max(0, value - step.duration);
  }
  return null;
}

function spansSeam(
  start: number | null | undefined,
  end: number | null | undefined,
  seam: number,
): boolean {
  return start != null && end != null && start < seam - EPS && end > seam + EPS;
}

function overlapsOpenSpan(
  start: number | null | undefined,
  end: number | null | undefined,
  rangeStart: number,
  rangeEnd: number,
): boolean {
  return (
    start != null &&
    end != null &&
    start < rangeEnd - EPS &&
    end > rangeStart + EPS
  );
}

function undoOneRippleStep(
  step: PendingRippleStep,
  span: TimedOverlaySpan,
): { readonly start?: number | null; readonly end?: number | null } | null {
  const {
    start,
    end,
    spanStart,
    spanEnd,
    originStart,
    originEnd,
    keepsLength,
  } = span;
  if (step.kind === "cut") {
    if (
      keepsLength &&
      (spansSeam(originStart, originEnd, step.start) ||
        spansSeam(spanStart, spanEnd, step.start))
    ) {
      return null;
    }
    const duration = step.end - step.start;
    const nextStart =
      start == null ? start : startAfterInsert(start, step.start, duration);
    const effectiveStart = spanStart ?? start ?? (end != null ? end - 1 : 0);
    const nextEnd =
      end == null
        ? end
        : endAfterInsert(effectiveStart, end, step.start, duration);
    return {
      ...(start !== undefined ? { start: nextStart } : {}),
      ...(end !== undefined ? { end: nextEnd } : {}),
    };
  }
  const cutEnd = step.at + step.duration;
  if (
    keepsLength &&
    (overlapsOpenSpan(originStart, originEnd, step.at, cutEnd) ||
      overlapsOpenSpan(spanStart, spanEnd, step.at, cutEnd))
  ) {
    return null;
  }
  const effectiveStart = spanStart ?? start;
  const nextStart =
    start == null ? start : undoInsertBound("start", start, step, start);
  if (start != null && nextStart == null) return null;
  const nextEnd =
    end == null ? end : undoInsertBound("end", end, step, effectiveStart);
  if (end != null && nextEnd == null) return null;
  if (nextStart != null && nextEnd != null && nextEnd <= nextStart + EPS) {
    return null;
  }
  return {
    ...(start !== undefined ? { start: nextStart } : {}),
    ...(end !== undefined ? { end: nextEnd } : {}),
  };
}

function stepBackPair(
  step: PendingRippleStep,
  start: number | undefined,
  end: number | undefined,
): readonly [number, number] | null {
  if (start == null || end == null) return null;
  const next = undoOneRippleStep(step, { start, end });
  if (
    !next ||
    next.start == null ||
    next.end == null ||
    next.end <= next.start + EPS
  ) {
    return null;
  }
  return [next.start, next.end];
}

/**
 * Undo pending ripple trim `steps` (in forward queue order) on optimistic
 * overlay times so they match the pre-trim `savedHead()`. Returns null if an
 * overlay touches newly extended audio or straddles a move-length seam.
 */
export function undoPendingRippleTimes(
  steps: readonly PendingRippleStep[],
  span: TimedOverlaySpan,
): { readonly start?: number | null; readonly end?: number | null } | null {
  let start = span.start;
  let end = span.end;
  let spanStart = span.spanStart;
  let spanEnd = span.spanEnd;
  let originStart = span.originStart;
  let originEnd = span.originEnd;
  for (let i = steps.length - 1; i >= 0; i--) {
    const step = steps[i]!;
    const next = undoOneRippleStep(step, {
      start,
      end,
      spanStart,
      spanEnd,
      originStart,
      originEnd,
      keepsLength: span.keepsLength,
    });
    if (!next) return null;
    if (spanStart != null && spanEnd != null) {
      const nextSpan = stepBackPair(step, spanStart, spanEnd);
      if (!nextSpan) return null;
      [spanStart, spanEnd] = nextSpan;
    }
    if (originStart != null && originEnd != null) {
      const nextOrigin = stepBackPair(step, originStart, originEnd);
      if (!nextOrigin) return null;
      [originStart, originEnd] = nextOrigin;
    }
    start = next.start;
    end = next.end;
  }
  return {
    ...(span.start !== undefined ? { start } : {}),
    ...(span.end !== undefined ? { end } : {}),
  };
}

/**
 * Forward-map a single timeline instant across pending ripple trim `steps`.
 * An instant inside a cut collapses to the cut seam.
 */
export function redoPendingRipplePoint(
  steps: readonly PendingRippleStep[],
  point: number,
): number {
  let sec = point;
  for (const step of steps) {
    if (step.kind === "cut") {
      if (sec > step.end) sec -= step.end - step.start;
      else if (sec > step.start) sec = step.start;
    } else {
      sec = startAfterInsert(sec, step.at, step.duration);
    }
  }
  return sec;
}

/**
 * Forward-map `[start, end]` across pending ripple trim `steps` (in queue order)
 * to the optimistic post-trim timeline. Returns null if the span is cut away.
 */
export function redoPendingRippleSpan(
  steps: readonly PendingRippleStep[],
  start: number,
  end: number,
): Span | null {
  let lo = start;
  let hi = end;
  for (const step of steps) {
    if (step.kind === "cut") {
      const moved = remapIntervalForCut(lo, hi, step.start, step.end);
      if (!moved || moved.end === null) return null;
      lo = moved.start;
      hi = moved.end;
    } else {
      const nextLo = startAfterInsert(lo, step.at, step.duration);
      const nextHi = endAfterInsert(lo, hi, step.at, step.duration);
      lo = nextLo;
      hi = nextHi;
      if (hi <= lo + EPS) return null;
    }
  }
  return { start: lo, end: hi };
}

/** "later −6.7 s": how far a ripple moves the later clips. */
export function rippleDetail(deltaSec: number): string {
  const sign = deltaSec < 0 ? "−" : "+";
  return `later ${sign}${Math.abs(deltaSec).toFixed(1)} s`;
}
