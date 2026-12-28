/**
 * Which tracks a ripple moves. This mirrors `ripple_track_ids` in `edits/ripple.py`;
 * `contracts/ripple-scope.json` pins both sides.
 */

import { RIPPLE_EDGE_EPS_SEC } from "../types/limits.generated";
import type { ClipRow, TrackView } from "../types/project";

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
  const talk = tracks
    .filter((t) => t.role === "dialogue")
    .flatMap((t) => {
      const lane = clips.tracks[t.id] ?? [];
      if (lane.length === 0 && t.has_source_audio && !t.timeline_empty)
        return [{ start: 0, end: t.duration_sec ?? Infinity }]; // never cut yet
      return lane
        .filter((clip) => !fromTheLibrary(clip))
        .map((clip) => ({
          start: clip.timeline_start,
          end: clip.timeline_end,
        }));
    });
  return lanes
    .filter((lane) =>
      lane.clips.every((clip) =>
        talk.every(
          (said) =>
            said.end <= clip.timeline_start + RIPPLE_EDGE_EPS_SEC ||
            said.start >= clip.timeline_end - RIPPLE_EDGE_EPS_SEC,
        ),
      ),
    )
    .map((lane) => lane.id);
}

/** Tracks a ripple moves: every dialogue track, inserted segments beside the talk, edited tracks. */
export function rippleTrackIds(
  project: RippleScopeProject,
  editedTrackIds: Iterable<string>,
): string[] {
  const { tracks } = project;
  const scope = tracks.filter((t) => t.role === "dialogue").map((t) => t.id);
  scope.push(...segmentLanesBesideTheTalk(project));
  for (const id of new Set(editedTrackIds)) {
    if (!scope.includes(id) && tracks.some((t) => t.id === id)) scope.push(id);
  }
  return scope;
}
