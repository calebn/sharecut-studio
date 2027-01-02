import type { ClipRow, TrackView } from "../types/project";
import { capitalize } from "./format";
import { formatDurationLabel, formatTime } from "./time";

export function clipIdentityTrack({
  clip,
  tracks,
}: {
  clip: Pick<ClipRow, "origin_track_id" | "track_id">;
  tracks: readonly TrackView[];
}): TrackView | undefined {
  return (
    tracks.find((track) => track.id === clip.origin_track_id) ??
    tracks.find((track) => track.id === clip.track_id)
  );
}

export type NamedTrack = Pick<TrackView, "id" | "label"> &
  Partial<Pick<TrackView, "speaker">>;

/** The person on a voice track, or its name while no person was picked. */
export function personOf(track: NamedTrack | undefined, id: string): string {
  return track?.speaker?.trim() || track?.label.trim() || id;
}

type ClipSpeakerIdentity = {
  trackSpeaker?: string | null;
  trackLabel?: string | null;
  role: string;
};

export function clipSpeakerLabel({
  trackSpeaker,
  trackLabel,
  role,
}: ClipSpeakerIdentity): string {
  return (
    trackSpeaker?.trim() ||
    trackLabel?.trim() ||
    capitalize(role.trim()) ||
    "Audio"
  );
}

export function clipSelectLabels({
  clip,
  trackSpeaker,
  trackLabel,
  role,
}: {
  clip: Pick<
    ClipRow,
    "source_start" | "source_end" | "timeline_start" | "timeline_end"
  > &
    Partial<Pick<ClipRow, "timing" | "timing_steps">>;
} & ClipSpeakerIdentity) {
  const speaker = clipSpeakerLabel({ trackSpeaker, trackLabel, role });
  const start = formatTime(clip.timeline_start);
  const duration = formatDurationLabel(
    clip.timing || clip.timing_steps != null
      ? clip.timeline_end - clip.timeline_start
      : clip.source_end - clip.source_start,
  );
  return {
    speaker,
    start,
    duration,
    select: `Select ${speaker} clip at ${start}, ${duration}`,
  };
}

export function clipLabels(opts: Parameters<typeof clipSelectLabels>[0]) {
  const base = clipSelectLabels(opts);
  const end = formatTime(opts.clip.timeline_end);
  return {
    ...base,
    end,
    heading: `${base.speaker} clip, ${base.start} to ${end}`,
  };
}
