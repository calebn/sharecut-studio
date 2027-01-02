/**
 * Which tracks a ripple moves. This mirrors `ripple_track_ids` in `edits/ripple.py`;
 * `contracts/ripple-scope.json` pins both sides.
 */

import { RIPPLE_EDGE_EPS_SEC } from "../types/limits.generated";
import type { ClipRow, TrackView } from "../types/project";
import { lowerBound } from "./math";

type RippleScopeProject = {
  tracks: readonly Pick<
    TrackView,
    "id" | "role" | "duration_sec" | "has_source_audio" | "timeline_empty"
  >[];
  clips: { tracks: Readonly<Record<string, readonly ScopeClip[]>> };
};
type ScopeClip = Pick<ClipRow, "source_id" | "timeline_start" | "timeline_end">;

/** A source copied in with a library segment (`util/tracks.py`). */
const fromTheLibrary = (clip: ScopeClip) =>
  clip.source_id?.startsWith("seg_") ?? false;

/**
 * Lanes that hold only inserted segments (an intro, ad or outro) with no speaker over
 * them: they keep their place between the talk (`segment_lanes`).
 */
function segmentLanesBesideTheTalk({
  tracks,
  clips,
}: RippleScopeProject): string[] {
  const lanes = tracks
    .filter((t) => t.role !== "dialogue")
    .map((t) => ({ id: t.id, clips: clips.tracks[t.id] ?? [] }))
    .filter(
      (lane) => lane.clips.length > 0 && lane.clips.every(fromTheLibrary),
    );
  if (lanes.length === 0) return [];
  const talk: { start: number; end: number }[] = [];
  let talkHasNaN = false;
  for (const t of tracks) {
    if (t.role !== "dialogue") continue;
    const lane = clips.tracks[t.id] ?? [];
    if (lane.length === 0 && t.has_source_audio && !t.timeline_empty) {
      const end = t.duration_sec ?? Infinity;
      if (Number.isNaN(end)) talkHasNaN = true;
      talk.push({ start: 0, end }); // never cut yet
      continue;
    }
    for (const clip of lane) {
      if (fromTheLibrary(clip)) continue;
      if (
        Number.isNaN(clip.timeline_start) ||
        Number.isNaN(clip.timeline_end)
      ) {
        talkHasNaN = true;
      }
      talk.push({ start: clip.timeline_start, end: clip.timeline_end });
    }
  }
  if (talk.length === 0) return lanes.map((lane) => lane.id);
  const byStart = talkHasNaN
    ? null
    : [...talk].sort((a, b) => a.start - b.start);
  const starts: number[] = byStart ? new Array(byStart.length) : [];
  const prefixMaxEnds: number[] = byStart ? new Array(byStart.length) : [];
  if (byStart) {
    let maxEnd = -Infinity;
    for (let i = 0; i < byStart.length; i++) {
      const span = byStart[i]!;
      starts[i] = span.start;
      if (span.end > maxEnd) maxEnd = span.end;
      prefixMaxEnds[i] = maxEnd;
    }
  }
  const clearOfTalk = (clip: ScopeClip) => {
    const lo = clip.timeline_start + RIPPLE_EDGE_EPS_SEC;
    const hi = clip.timeline_end - RIPPLE_EDGE_EPS_SEC;
    if (byStart === null || Number.isNaN(lo) || Number.isNaN(hi)) {
      return talk.every((said) => said.end <= lo || said.start >= hi);
    }
    const count = lowerBound(starts, hi);
    return count === 0 || prefixMaxEnds[count - 1]! <= lo;
  };
  return lanes
    .filter((lane) => lane.clips.every(clearOfTalk))
    .map((lane) => lane.id);
}

/** Tracks a ripple moves: every dialogue track, inserted segments beside the talk, edited tracks. */
export function rippleTrackIds(
  project: RippleScopeProject,
  editedTrackIds: Iterable<string>,
): string[] {
  const { tracks } = project;
  const dialogueIds: string[] = [];
  const trackIds = new Set<string>();
  for (const t of tracks) {
    trackIds.add(t.id);
    if (t.role === "dialogue") dialogueIds.push(t.id);
  }
  const scope = [...dialogueIds, ...segmentLanesBesideTheTalk(project)];
  const seen = new Set(scope);
  for (const id of editedTrackIds) {
    if (!seen.has(id) && trackIds.has(id)) {
      seen.add(id);
      scope.push(id);
    }
  }
  return scope;
}
