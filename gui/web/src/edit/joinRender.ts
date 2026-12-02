import type { TimedShells } from "../audio/timedShells";
import {
  JOIN_GAP_TOLERANCE_SEC,
  TIME_EPS_SEC,
} from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import { joinKind, joinModeOf } from "../utils/editMarkerRegistry";
import { joinLengthMaxMs } from "./fadeLimits";

const BLOCKED_REASON: Record<string, string> = {
  not_abutting: "the clips do not touch",
  no_fade_out: "the left clip has no fade-out",
  no_fade_in: "this clip has no fade-in",
  no_headroom: "the recordings have no room past the cut to overlap",
};

/** True when render treats this clip's incoming join as a hard cut (a track's first clip has no join). */
export function isCutJoin(
  clip: Pick<ClipRow, "join_in_mode" | "join_left_clip_id">,
): boolean {
  return clip.join_left_clip_id != null && clip.join_in_mode === "cut";
}

export function blendsIn(clip: ClipRow): boolean {
  return (
    clip.join_left_clip_id != null &&
    clip.join_in_mode === "crossfade" &&
    clip.join_crossfade_blocked == null &&
    (clip.join_crossfade_ms ?? 0) > 0
  );
}

/** True when this clip's incoming join is set to crossfade (it may still be blocked). */
export function isCrossfadeJoin(clip: Pick<ClipRow, "join_in_mode">): boolean {
  return clip.join_in_mode === "crossfade";
}

type JoinClip = Pick<
  ClipRow,
  "id" | "timeline_start" | "timeline_end" | "join_left_clip_id"
>;

/** `clips_ops.clips_abut`: `right` starts within the join tolerance of `left`'s end (overlaps count). */
export function clipsAbut(
  left: Pick<ClipRow, "timeline_end">,
  right: Pick<ClipRow, "timeline_start">,
): boolean {
  return right.timeline_start - left.timeline_end <= JOIN_GAP_TOLERANCE_SEC;
}

/** `clips_ops.clips_touch`: rolls and blends cannot span a timeline gap. */
export function clipsTouch(
  left: Pick<ClipRow, "timeline_end">,
  right: Pick<ClipRow, "timeline_start">,
): boolean {
  return right.timeline_start - left.timeline_end <= TIME_EPS_SEC;
}

/** True when the timeline draws the join `left` → `right`: abutting neighbours whose join names `left` (older servers omit the id). */
export function isJoin(
  left: JoinClip | null | undefined,
  right: JoinClip,
): boolean {
  if (left == null) {
    return false;
  }
  if (
    right.join_left_clip_id !== undefined &&
    right.join_left_clip_id !== left.id
  ) {
    return false;
  }
  return clipsAbut(left, right);
}

/** Seconds of context either side of the seam when auditioning a join (inspector footer and popover). */
export const JOIN_AUDITION_PAD_SEC = 0.75;

/**
 * The join's current length (ms) for the popover slider: the overlap the two edge
 * fades ask for (`clips_ops.crossfade_ms_at_join`) while the crossfade blends,
 * else the longer of the two edge fades. It is the authored length, not the
 * overlap render settles on (`join_crossfade_ms`), so a short room or the 5 ms
 * steps never shrink the stored fades when the popover saves.
 */
export function joinLengthMs(
  left: Pick<ClipRow, "fade_out_ms">,
  right: Pick<ClipRow, "fade_in_ms" | "join_in_mode" | "join_crossfade_ms">,
): number {
  if (isCrossfadeJoin(right) && (right.join_crossfade_ms ?? 0) > 0) {
    const shorter = Math.min(left.fade_out_ms, right.fade_in_ms);
    const longer = Math.max(left.fade_out_ms, right.fade_in_ms);
    return Math.max(shorter, Math.floor(longer / 2));
  }
  return Math.max(left.fade_out_ms, right.fade_in_ms);
}

/** The length the join holds now and the range the server accepts for it, so the popover slider and the inspector field show the same applied value. */
export function appliedJoinLength(
  left: ClipRow,
  right: ClipRow,
): { min: number; max: number; saved: number } {
  const max = joinLengthMaxMs(
    {
      durationSec: left.source_end - left.source_start,
      fadeInMs: left.fade_in_ms,
    },
    { durationSec: right.source_end - right.source_start },
  );
  const min = joinModeOf(right) === "crossfade" ? 1 : 0;
  return {
    min,
    max,
    saved: Math.min(max, Math.max(min, joinLengthMs(left, right))),
  };
}

/** Ids of clips whose outgoing join is a cut (render drops their fade-out). */
export function clipIdsBeforeCut(
  clips: readonly Pick<ClipRow, "join_in_mode" | "join_left_clip_id">[],
): Set<string> {
  const ids = new Set<string>();
  for (const c of clips) {
    if (isCutJoin(c) && c.join_left_clip_id) {
      ids.add(c.join_left_clip_id);
    }
  }
  return ids;
}

/**
 * `timeline_render.edges_facing_gaps`, per lane: the clips whose start or end
 * meets a short gap rather than another clip. Render plays a gap as silence
 * (#2496), and a gap within the join tolerance used to be closed, so such an
 * edge gets at least the declick fade whatever its join says. An edge faces a
 * gap when no earlier clip on the lane reaches the clip's start; the edge
 * facing it from the left is the end of the clip that reached furthest. A
 * longer gap keeps each edge's own fade.
 */
export function edgesFacingGaps(
  clips: readonly Pick<
    ClipRow,
    "id" | "track_id" | "timeline_start" | "timeline_end"
  >[],
): { readonly gapIn: Set<string>; readonly gapOut: Set<string> } {
  const gapIn = new Set<string>();
  const gapOut = new Set<string>();
  const reach = new Map<string, { id: string; end: number }>();
  const ordered = [...clips].sort(
    (a, b) => a.timeline_start - b.timeline_start,
  );
  for (const clip of ordered) {
    const furthest = reach.get(clip.track_id);
    const gap = furthest ? clip.timeline_start - furthest.end : 0;
    if (
      furthest &&
      furthest.id !== clip.id &&
      gap > TIME_EPS_SEC &&
      gap <= JOIN_GAP_TOLERANCE_SEC + TIME_EPS_SEC
    ) {
      gapIn.add(clip.id);
      gapOut.add(furthest.id);
    }
    if (!furthest || clip.timeline_end > furthest.end)
      reach.set(clip.track_id, { id: clip.id, end: clip.timeline_end });
  }
  return { gapIn, gapOut };
}

/** Map gaps between authored clips to their external shells. An internal timing hole keeps its own ramps. */
export function shellGapEdges(clips: readonly ClipRow[], shells: TimedShells) {
  const edges = edgesFacingGaps(clips);
  const microFadeMsOf = new Map<string, number>();
  for (const row of clips) {
    if (row.timing && !microFadeMsOf.has(row.track_id))
      microFadeMsOf.set(row.track_id, row.timing.micro_fade_ms);
  }
  return {
    gapIn: new Set([...edges.gapIn].map((id) => shells.firstOf.get(id) ?? id)),
    gapOut: new Set([...edges.gapOut].map((id) => shells.lastOf.get(id) ?? id)),
    microFadeMsOf,
  };
}

/** Mirror timeline_render._gap_edge_fade; preserve a longer authored fade. */
export function gapEdgeFadeSec(
  clip: ClipRow,
  storedMs: number,
  microFadeMs: number,
): number {
  const declick = Math.min(
    microFadeMs / 1000,
    (clip.timeline_end - clip.timeline_start) / 2,
  );
  return Math.max(Math.max(0, storedMs) / 1000, declick);
}

export function clipIdsBeforeBlend(clips: readonly ClipRow[]): Set<string> {
  const ids = new Set<string>();
  for (const c of clips) {
    if (blendsIn(c) && c.join_left_clip_id) ids.add(c.join_left_clip_id);
  }
  return ids;
}

export function curveIgnoredReason(
  edge: "in" | "out",
  cut: boolean,
  blended: boolean,
): string | null {
  if (cut) {
    return edge === "in"
      ? "Shape ignored: the join into this clip is a cut"
      : "Shape ignored: the join after this clip is a cut";
  }
  if (blended) {
    return edge === "in"
      ? "Shape ignored: the crossfade into this clip replaces its fade-in"
      : "Shape ignored: the crossfade after this clip replaces its fade-out";
  }
  return null;
}

/** Why inspector fade inputs are ignored at cut joins, or null. */
export function cutFadeHint(cutIn: boolean, cutOut: boolean): string | null {
  if (cutIn && cutOut) {
    return "Ignored: both joins are cuts";
  }
  if (cutIn) {
    return "Fade in ignored: the join into this clip is a cut";
  }
  if (cutOut) {
    return "Fade out ignored: the join after this clip is a cut";
  }
  return null;
}

/** One line on what render does at this clip's incoming join. */
export function joinRenderNote(
  clip: ClipRow,
  chosenMs?: number,
): string | null {
  if (clip.join_left_clip_id == null) {
    return null;
  }
  if (isCutJoin(clip)) {
    return "Renders as a hard cut: the fades at this join are ignored.";
  }
  if (isCrossfadeJoin(clip)) {
    if (clip.join_crossfade_blocked) {
      const why =
        BLOCKED_REASON[clip.join_crossfade_blocked] ??
        clip.join_crossfade_blocked;
      return `Crossfade will not blend: ${why}. It renders as a plain join.`;
    }
    const overlap = clip.join_crossfade_ms ?? 0;
    const chosen = Math.round(chosenMs ?? Number.NaN);
    if (chosen > overlap) {
      const why =
        chosen - overlap < 10
          ? "the overlap moves in 10 ms steps"
          : "the recordings leave less room than that";
      return `Renders as a ${overlap} ms crossfade overlap: the ${chosen} ms you set plays as ${overlap} ms because ${why}.`;
    }
    return `Renders as a ${overlap} ms crossfade overlap.`;
  }
  return "Renders as a fade at the join: each clip fades at its edge.";
}

export type JoinVisual =
  | { kind: "ordinary" }
  | { kind: "blocked"; reason: string }
  | { kind: "blend"; lengthMs: number; leftPx: number; widthPx: number };

export function joinVisual(
  right: Pick<
    ClipRow,
    | "join_in_mode"
    | "join_crossfade_blocked"
    | "join_crossfade_ms"
    | "timeline_start"
  >,
  zoomPxPerSec: number,
): JoinVisual {
  if (joinKind(right) !== "join-crossfade") return { kind: "ordinary" };
  if (right.join_crossfade_blocked != null)
    return { kind: "blocked", reason: right.join_crossfade_blocked };
  const lengthMs = right.join_crossfade_ms;
  if (lengthMs == null || !Number.isFinite(lengthMs) || lengthMs <= 0)
    return { kind: "ordinary" };
  const widthPx = (lengthMs * zoomPxPerSec) / 1000;
  return {
    kind: "blend",
    lengthMs,
    widthPx,
    leftPx: right.timeline_start * zoomPxPerSec - widthPx / 2,
  };
}

/** Narrower than this, the crossfade X would be a smear: only the waves draw. */
export const NARROW_OVERLAP_PX = 8;
/** Wider than this, the overlap is drawn in full detail and the glyph is a corner tag. */
export const WIDE_OVERLAP_PX = 24;

export type JoinTier = "narrow" | "middle" | "wide";

/** How much of a join the timeline draws at its drawn overlap width (px). */
export function joinTier(drawnPx: number): JoinTier {
  if (drawnPx < NARROW_OVERLAP_PX) return "narrow";
  return drawnPx > WIDE_OVERLAP_PX ? "wide" : "middle";
}

export function drawnOverlapPx(visual: JoinVisual): number {
  return visual.kind === "blend" ? visual.widthPx : 0;
}

export const MIN_JOIN_WAVE_CSS_PX = 1;

export type JoinWaveSpans = {
  leftMediaStartSec: number;
  rightMediaStartSec: number;
  raster: boolean;
};

export function joinWaveSpans(
  left: Pick<ClipRow, "source_end">,
  right: Pick<ClipRow, "source_start">,
  visual: JoinVisual,
): JoinWaveSpans | null {
  if (visual.kind !== "blend") return null;
  const borrowSec = visual.lengthMs / 2000;
  return {
    leftMediaStartSec: left.source_end - borrowSec,
    rightMediaStartSec: right.source_start - borrowSec,
    raster: visual.widthPx >= MIN_JOIN_WAVE_CSS_PX,
  };
}

const BORROW_STEP_SEC = 0.005;
const MIN_BLEND_SEC = 0.02;
const BLEND_SLACK_SEC = 1e-9;
/** `clips_ops.SPLICE_SOURCE_EPS_SEC`: a source gap under this is a contiguous split. */
const SPLICE_SOURCE_EPS_SEC = 1e-4;

type DraftPick = Pick<
  ClipRow,
  "source_start" | "source_end" | "source_duration_sec"
> &
  Partial<Pick<ClipRow, "recording_key">>;

/**
 * `clips_ops._gap_room`: half the removed source span between two clips of one recording, else Infinity.
 * Draft-only difference: a null `recording_key` is uncapped here, whereas Python
 * treats two clips with the same (or both None) source id as one recording; the
 * browser has no server field to tell those apart.
 */
function gapRoom(left: DraftPick, right: DraftPick): number {
  if (left.recording_key == null || left.recording_key !== right.recording_key)
    return Infinity;
  const rawGap = right.source_start - left.source_end;
  // The raw comparison `is_splice` makes, before the 6 dp rounding.
  if (rawGap < SPLICE_SOURCE_EPS_SEC) return Infinity;
  return Math.round(rawGap * 1e6) / 1e6 / 2;
}

/**
 * The overlap (ms) render settles on for a draft length `ms`: the same room
 * and 5 ms steps as `clips_ops.crossfade_borrow_sec` / `renderClock.borrowSec`
 * (the recordings beyond both edges, a quarter of either clip, half the
 * removed source span between two clips of one recording), 0 when too
 * little room is left to blend or either recording is unmeasured.
 */
export function joinDraftOverlapMs(
  left: DraftPick,
  right: DraftPick,
  ms: number,
): number {
  if (left.source_duration_sec === null || right.source_duration_sec === null)
    return 0;
  const room = Math.min(
    right.source_start,
    (left.source_end - left.source_start) * 0.25,
    (right.source_end - right.source_start) * 0.25,
    left.source_duration_sec - left.source_end,
    gapRoom(left, right),
  );
  if (
    !(ms > 0) ||
    2 * room + BLEND_SLACK_SEC < Math.min(ms / 1000, MIN_BLEND_SEC)
  )
    return 0;
  const steps = Math.floor(
    Math.min(Math.max(ms / 2000, BORROW_STEP_SEC), room) / BORROW_STEP_SEC +
      1e-9,
  );
  return steps >= 1 ? Math.round(steps * BORROW_STEP_SEC * 2000) : 0;
}

export function projectJoinDraft(
  left: DraftPick,
  right: ClipRow,
  ms: number,
): ClipRow {
  if (joinKind(right) !== "join-crossfade") return right;
  // The browser cannot see mutes, so a saved no_headroom is kept for the drag.
  // It is length-curable only for a mute 5-10 ms past the edge (needs a ~20 ms
  // or shorter drag); a source gap under 20 ms is not curable by length.
  // Release re-reads the server row.
  if (
    right.join_crossfade_blocked === "no_headroom" ||
    right.join_crossfade_blocked === "not_abutting"
  )
    return right;
  return {
    ...right,
    join_crossfade_ms: joinDraftOverlapMs(left, right, ms),
    join_crossfade_blocked: null,
  };
}
