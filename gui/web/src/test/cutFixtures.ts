import type { ClipRow, ProjectView } from "../types/project";
import { minimalProject, sampleTrack } from "./fixtures";

/** A show that plays these parts of one recording after each other, from *from* on. */
export function cutShow(
  parts: readonly (readonly [start: number, end: number])[],
  { from = 0, ...rest }: Partial<ProjectView> & { readonly from?: number } = {},
): ProjectView {
  let at = from;
  const host = parts.map(([source_start, source_end], index): ClipRow => {
    const timeline_start = at;
    at += source_end - source_start;
    return {
      id: `c${String(index)}-${String(source_start)}`,
      track_id: "host",
      source_start,
      source_end,
      timeline_start,
      timeline_end: at,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      source_id: "src-host",
      source_duration_sec: 900,
      recording_key: "rk-host",
    };
  });
  return minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    timeline_duration_sec: at,
    clips: { tracks: { host }, clip_count: host.length },
    ...rest,
  });
}
