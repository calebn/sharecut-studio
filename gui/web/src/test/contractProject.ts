import type { ClipRow, TrackView } from "../types/project";
import { clipTimelineEnd } from "../utils/clipTiming";
import { clipRow, sampleTrack } from "./fixtures";

/**
 * The project a `contracts/*.json` trim case describes, as the DAW receives it.
 * `tests/contract_project_helpers.py` builds the same project for the server side.
 */
export interface ContractTrack {
  id: string;
  role: string;
  muted?: boolean;
  /** Defaults to `raw/<id>.wav`. */
  media_path?: string;
  duration_sec?: number | null;
}

export interface ContractSource {
  id: string;
  path: string;
  duration_sec: number | null;
}

/** `[id, timeline_start, source_start, source_end, source_id?, timing_steps?, drift_ppm?]`, each step `[at, delta_sec]`. */
export type ContractClip = [
  string,
  number,
  number,
  number,
  (string | null)?,
  ([number, number][] | null)?,
  number?,
];

export function contractTrack(track: ContractTrack): TrackView {
  return sampleTrack({
    ...track,
    media_path: track.media_path ?? `raw/${track.id}.wav`,
    duration_sec: track.duration_sec ?? null,
  });
}

/**
 * A `list_clips` row: what the clip plays is its source's file and length, or
 * the track's media when it names none (`engines/clips_ops.recording_key`,
 * `source_duration_sec`; `tests/test_list_clips_recording.py` pins them). The key is
 * opaque, so the fixture derives one from the file path: equal files, equal keys.
 */
export function contractClipRow(
  track: ContractTrack,
  sources: readonly ContractSource[],
  [
    id,
    timelineStart,
    sourceStart,
    sourceEnd,
    sourceId = null,
    steps,
    driftPpm = 0,
  ]: ContractClip,
): ClipRow {
  const source = sourceId ? sources.find((s) => s.id === sourceId) : undefined;
  const media = contractTrack(track);
  const timing =
    steps || driftPpm
      ? {
          steps: (steps ?? []).map(([at, delta_sec]) => ({ at, delta_sec })),
          method: "bleed_lag",
          micro_fade_ms: 0,
          ...(driftPpm ? { drift_ppm: driftPpm } : {}),
        }
      : undefined;
  return clipRow({
    id,
    track_id: track.id,
    source_id: sourceId,
    timeline_start: timelineStart,
    timeline_end: timing
      ? clipTimelineEnd({
          source_start: sourceStart,
          source_end: sourceEnd,
          timeline_start: timelineStart,
          timing,
        })
      : timelineStart + (sourceEnd - sourceStart),
    source_start: sourceStart,
    source_end: sourceEnd,
    source_duration_sec: source ? source.duration_sec : media.duration_sec,
    recording_key: `rec_${source ? source.path : media.media_path}`,
    ...(timing && { timing }),
  });
}
