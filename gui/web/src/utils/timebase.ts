import { TIME_EPS_SEC as EPS } from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import {
  clipSourceToTimeline,
  clipSourceToTimelineNearest,
  clipTimelineToSource,
  clipVirtualPieces,
  pieceTimelineEnd,
} from "./clipTiming";
import { EMPTY_ARR } from "./empty";

export function coversTimelineSec(clip: ClipRow, timelineSec: number): boolean {
  return (
    timelineSec + EPS >= clip.timeline_start &&
    timelineSec + EPS < clip.timeline_end
  );
}

export function coversSourceSec(clip: ClipRow, sourceSec: number): boolean {
  return (
    sourceSec + EPS >= clip.source_start && sourceSec + EPS < clip.source_end
  );
}

/**
 * Map a timeline second to source media time via clip dual clocks.
 * Mirrors ``clip_timeline_point_to_source`` / SessionTimeline.timeline_to_source.
 */
export function timelinePointToSource(
  clips: ClipRow[],
  timelineSec: number,
): number | null {
  // Half-open [timeline_start, timeline_end) so joins land on the next clip.
  for (const clip of clips) {
    if (coversTimelineSec(clip, timelineSec)) {
      if (clip.timing) {
        const source =
          clipTimelineToSource(clip, timelineSec) ??
          clipTimelineToSource(clip, timelineSec + EPS);
        if (source === null) continue;
        return source;
      }
      return clip.source_start + (timelineSec - clip.timeline_start);
    }
  }
  return null;
}

export function originalSourceSec(
  clips: ClipRow[],
  timelineSec: number,
  allowTimingHole: boolean,
): number | null {
  const mapped = timelinePointToSource(clips, timelineSec);
  if (mapped !== null || !allowTimingHole) return mapped;

  const covering = clips.filter((clip) => coversTimelineSec(clip, timelineSec));
  const [clip] = covering;
  if (covering.length !== 1 || clip?.source_id !== null || !clip.timing) {
    return null;
  }

  const pieces = clipVirtualPieces(clip);
  for (let i = 1; i < pieces.length; i += 1) {
    const before = pieces[i - 1]!;
    const after = pieces[i]!;
    if (timelineSec >= pieceTimelineEnd(before) && timelineSec < after.tlA) {
      const mappedSourceEnd = Math.min(after.srcB, clip.source_end - EPS);
      const reused = clips.some(
        (other) =>
          other !== clip &&
          after.srcA < other.source_end - EPS &&
          other.source_start - EPS < mappedSourceEnd,
      );
      return reused ? null : after.srcA;
    }
  }
  return null;
}

/**
 * Map a source media second to timeline time via clip dual clocks.
 * Mirrors SessionTimeline.source_to_timeline (first covering clip).
 */
export function sourcePointToTimeline(
  clips: ClipRow[],
  sourceSec: number,
): number | null {
  let best: number | null = null;
  for (const clip of clips) {
    if (coversSourceSec(clip, sourceSec)) {
      const tl = clip.timing
        ? (clipSourceToTimeline(clip, sourceSec) ??
          clipSourceToTimeline(clip, sourceSec + EPS))
        : clip.timeline_start + (sourceSec - clip.source_start);
      if (tl === null) continue;
      if (best === null || tl < best) {
        best = tl;
      }
    }
  }
  return best;
}

export function originTrackId(clip: ClipRow): string {
  return clip.origin_track_id ?? clip.track_id;
}

type ClipsByTrack = Record<string, ClipRow[]>;

const originClips = new WeakMap<
  ClipsByTrack,
  ReadonlyMap<string, readonly ClipRow[]>
>();

/**
 * Clips whose audio originates on this track (pinned source or current lane).
 * Sorted out once per `clipsByTrack`, because every suggestion on the timeline
 * asks and a long episode has thousands of clips.
 */
export function clipsForOriginTrack(
  clipsByTrack: ClipsByTrack | undefined,
  trackId: string,
): readonly ClipRow[] {
  if (!clipsByTrack) {
    return EMPTY_ARR;
  }
  let byOrigin = originClips.get(clipsByTrack);
  if (!byOrigin) {
    const lists = new Map<string, ClipRow[]>();
    for (const list of Object.values(clipsByTrack)) {
      for (const clip of list) {
        const origin = originTrackId(clip);
        const own = lists.get(origin);
        if (own) own.push(clip);
        else lists.set(origin, [clip]);
      }
    }
    byOrigin = lists;
    originClips.set(clipsByTrack, byOrigin);
  }
  return byOrigin.get(trackId) ?? EMPTY_ARR;
}

/** Map a source second on one clip to timeline (no half-open / null). */
export function sourceSecOnClipToTimeline(
  clip: Pick<ClipRow, "source_start" | "source_end" | "timeline_start"> &
    Partial<Pick<ClipRow, "timing">>,
  sourceSec: number,
): number {
  if (clip.timing) {
    return clipSourceToTimelineNearest(clip, sourceSec);
  }
  return clip.timeline_start + (sourceSec - clip.source_start);
}

/**
 * Timeline second for source second `sourceSec` inside `clip`, or null when
 * the clip does not show it. Unlike `sourcePointToTimeline`, both ends are
 * inclusive (a span may end on the clip's out point) and the result is clamped
 * to the clip.
 */
export function sourceSecInClipToTimeline(
  clip: Pick<
    ClipRow,
    "source_start" | "source_end" | "timeline_start" | "timeline_end"
  > &
    Partial<Pick<ClipRow, "timing">>,
  sourceSec: number,
): number | null {
  if (
    sourceSec < clip.source_start - EPS ||
    sourceSec > clip.source_end + EPS
  ) {
    return null;
  }
  const t = sourceSecOnClipToTimeline(clip, sourceSec);
  return Math.min(Math.max(t, clip.timeline_start), clip.timeline_end);
}

export type SourceTimelinePoint = {
  clip: ClipRow;
  trackId: string;
  timelineSec: number;
};

/** First clip (any track) of `sourceId` that shows source second `sourceSec`. */
export function sourceIdPointToTimeline(
  clipTracks: Record<string, ClipRow[]>,
  sourceId: string,
  sourceSec: number,
): SourceTimelinePoint | null {
  for (const [trackId, clips] of Object.entries(clipTracks)) {
    for (const clip of clips) {
      if (clip.source_id !== sourceId) continue;
      const timelineSec = sourceSecInClipToTimeline(clip, sourceSec);
      if (timelineSec !== null) return { clip, trackId, timelineSec };
    }
  }
  return null;
}
