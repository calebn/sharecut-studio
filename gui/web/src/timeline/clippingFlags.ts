import type { ClipRow, TrackView } from "../types/project";
import { sourceSecInClipToTimeline } from "../utils/timebase";

/** One timeline flag for a clipping span of a clip. */
export type ClippingFlag = {
  id: string;
  trackId: string;
  /** Track name shown in the flag's label. */
  label: string;
  start: number;
  end: number;
  /** Last flag of a clip whose recording hit the region cap. */
  truncated?: boolean;
};

type CachedTrackFlags = {
  trackId: string;
  label: string;
  flags: readonly ClippingFlag[];
};

const trackFlagsCache = new WeakMap<readonly ClipRow[], CachedTrackFlags>();

function computeTrackClippingFlags(
  trackId: string,
  clips: readonly ClipRow[],
  label: string,
): readonly ClippingFlag[] {
  const cached = trackFlagsCache.get(clips);
  if (cached && cached.trackId === trackId && cached.label === label) {
    return cached.flags;
  }
  const built: ClippingFlag[] = [];
  for (const clip of clips) {
    const before = built.length;
    (clip.clipping_regions ?? []).forEach((region, i) => {
      const start = sourceSecInClipToTimeline(clip, region.start_s);
      const end = sourceSecInClipToTimeline(clip, region.end_s);
      if (start === null || end === null || end <= start) return;
      built.push({
        id: `${clip.id}:${i}`,
        trackId,
        label,
        start,
        end,
      });
    });
    const last = built[built.length - 1];
    if (clip.clipping_truncated && built.length > before && last)
      last.truncated = true;
  }
  trackFlagsCache.set(clips, { trackId, label, flags: built });
  return built;
}

/** Clipping flags for every clip, sorted by timeline start. */
export function clippingFlags(
  clipTracks: Record<string, ClipRow[]>,
  tracks: readonly Pick<TrackView, "id" | "label">[],
): ClippingFlag[] {
  const labels = new Map(tracks.map((t) => [t.id, t.label]));
  const flags: ClippingFlag[] = [];
  for (const [trackId, clips] of Object.entries(clipTracks)) {
    const label = labels.get(trackId) ?? trackId;
    for (const flag of computeTrackClippingFlags(trackId, clips, label)) {
      flags.push(flag);
    }
  }
  return flags.sort((a, b) => a.start - b.start || a.id.localeCompare(b.id));
}
