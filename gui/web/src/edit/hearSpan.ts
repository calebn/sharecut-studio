import type { ProjectView, Selection } from "../types/project";

const TRACK_HEAR_SEC = 6;

export function trackHearSpan(
  project: ProjectView | null,
  trackIds: readonly string[],
  playheadSec: number,
): { start: number; end: number } | null {
  const clips = trackIds.flatMap((id) => project?.clips.tracks[id] ?? []);
  if (clips.length === 0) return null;
  const first = Math.min(...clips.map((clip) => clip.timeline_start));
  const last = Math.max(...clips.map((clip) => clip.timeline_end));
  const start =
    playheadSec >= first && playheadSec < last ? playheadSec : first;
  return { start, end: Math.min(last, start + TRACK_HEAR_SEC) };
}

export function envelopePointTime(
  project: ProjectView | null,
  selection: Selection,
): number | null {
  if (selection?.kind !== "envelopePoint") return null;
  const { trackId, pointId } = selection;
  const point = project?.envelopes
    .find((e) => e.track_id === trackId)
    ?.points.find((p) => p.id === pointId);
  return point ? point.time : null;
}
