import { TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow, ProjectView } from "../types/project";
import { clipTimelineToSource, clipTimingSteps } from "./clipTiming";
import { originTrackId, sourceSecInClipToTimeline } from "./timebase";

const ANCHOR_EPS_SEC = 0.001;

function timingStepsEqual(a: ClipRow["timing"], b: ClipRow["timing"]): boolean {
  const stepsA = clipTimingSteps({ timing: a });
  const stepsB = clipTimingSteps({ timing: b });
  if (stepsA.length !== stepsB.length) return false;
  for (let i = 0; i < stepsA.length; i += 1) {
    if (
      stepsA[i]?.at !== stepsB[i]?.at ||
      stepsA[i]?.delta_sec !== stepsB[i]?.delta_sec
    ) {
      return false;
    }
  }
  return true;
}

function clipsEqual(a: ClipRow, b: ClipRow): boolean {
  return (
    a.id === b.id &&
    a.track_id === b.track_id &&
    a.source_start === b.source_start &&
    a.source_end === b.source_end &&
    a.timeline_start === b.timeline_start &&
    a.timeline_end === b.timeline_end &&
    a.source_id === b.source_id &&
    a.recording_key === b.recording_key &&
    (a.origin_track_id ?? null) === (b.origin_track_id ?? null) &&
    timingStepsEqual(a.timing, b.timing)
  );
}

function clipsGeometryEqual(
  prevTracks: Record<string, ClipRow[]>,
  nextTracks: Record<string, ClipRow[]>,
): boolean {
  if (prevTracks === nextTracks) return true;
  const trackIds = new Set([
    ...Object.keys(prevTracks),
    ...Object.keys(nextTracks),
  ]);
  for (const trackId of trackIds) {
    const prevList = prevTracks[trackId] ?? [];
    const nextList = nextTracks[trackId] ?? [];
    if (prevList.length !== nextList.length) return false;
    for (let i = 0; i < prevList.length; i += 1) {
      if (!clipsEqual(prevList[i]!, nextList[i]!)) return false;
    }
  }
  return true;
}

function preferredTrackIds(
  prev: ProjectView,
  prevTracks: Record<string, ClipRow[]>,
): string[] {
  const dialogue = prev.tracks
    .filter((t) => t.role === "dialogue" && (prevTracks[t.id]?.length ?? 0) > 0)
    .map((t) => t.id);
  if (dialogue.length > 0) return dialogue;

  const seen = new Set<string>();
  const all: string[] = [];
  for (const track of prev.tracks) {
    if ((prevTracks[track.id]?.length ?? 0) > 0 && !seen.has(track.id)) {
      seen.add(track.id);
      all.push(track.id);
    }
  }
  for (const trackId of Object.keys(prevTracks)) {
    if ((prevTracks[trackId]?.length ?? 0) > 0 && !seen.has(trackId)) {
      seen.add(trackId);
      all.push(trackId);
    }
  }
  return all;
}

function sameClipSource(a: ClipRow, b: ClipRow): boolean {
  if (a.recording_key != null || b.recording_key != null) {
    return a.recording_key != null && a.recording_key === b.recording_key;
  }
  if (a.source_id != null || b.source_id != null) {
    return a.source_id != null && a.source_id === b.source_id;
  }
  return originTrackId(a) === originTrackId(b);
}

function clipSourceAt(clip: ClipRow, timelineSec: number): number {
  const t = Math.min(
    Math.max(timelineSec, clip.timeline_start),
    clip.timeline_end,
  );
  if (clip.timing) {
    if (t >= clip.timeline_end - TIME_EPS_SEC) return clip.source_end;
    const mapped =
      clipTimelineToSource(clip, t) ??
      clipTimelineToSource(clip, t + TIME_EPS_SEC);
    if (mapped !== null) return mapped;
  }
  return clip.source_start + (t - clip.timeline_start);
}

function clipTimelineAt(clip: ClipRow, sourceSec: number): number {
  if (clip.timing) {
    const mapped = sourceSecInClipToTimeline(clip, sourceSec);
    if (mapped !== null) return mapped;
  }
  const clamped = Math.min(
    Math.max(sourceSec, clip.source_start),
    clip.source_end,
  );
  return clip.timeline_start + (clamped - clip.source_start);
}

function coveringClipOnTrack(
  clips: readonly ClipRow[],
  playheadSec: number,
): ClipRow | null {
  let edgeMatch: ClipRow | null = null;
  for (const clip of clips) {
    if (
      clip.timeline_start - TIME_EPS_SEC <= playheadSec &&
      playheadSec < clip.timeline_end
    ) {
      return clip;
    }
    if (
      edgeMatch === null &&
      clip.timeline_start - TIME_EPS_SEC <= playheadSec &&
      playheadSec <= clip.timeline_end + TIME_EPS_SEC
    ) {
      edgeMatch = clip;
    }
  }
  return edgeMatch;
}

function directAnchorFromCoveringClip(
  clip: ClipRow,
  nextClips: readonly ClipRow[],
  playheadSec: number,
): number | null {
  const matching = nextClips.filter((candidate) =>
    sameClipSource(clip, candidate),
  );
  if (matching.length === 0) return null;

  const sourceSec = clipSourceAt(clip, playheadSec);
  const byId = matching.find(
    (n) =>
      n.id === clip.id &&
      n.source_start - TIME_EPS_SEC <= sourceSec &&
      sourceSec <= n.source_end + TIME_EPS_SEC,
  );
  if (byId) {
    return clipTimelineAt(byId, sourceSec);
  }

  const strictMatches = matching.filter(
    (n) =>
      n.source_start - TIME_EPS_SEC <= sourceSec && sourceSec < n.source_end,
  );
  const directPool =
    strictMatches.length > 0
      ? strictMatches
      : matching.filter(
          (n) =>
            n.source_start - TIME_EPS_SEC <= sourceSec &&
            sourceSec <= n.source_end + TIME_EPS_SEC,
        );
  if (directPool.length === 0) return null;

  let bestTimeline = clipTimelineAt(directPool[0]!, sourceSec);
  let bestDist = Math.abs(bestTimeline - playheadSec);
  for (let i = 1; i < directPool.length; i += 1) {
    const timeline = clipTimelineAt(directPool[i]!, sourceSec);
    const dist = Math.abs(timeline - playheadSec);
    if (dist < bestDist) {
      bestTimeline = timeline;
      bestDist = dist;
    }
  }
  return bestTimeline;
}

function cutBoundsFromCoveringClip(
  clip: ClipRow,
  nextClips: readonly ClipRow[],
  playheadSec: number,
): { beforeEnd: number | null; afterStart: number | null } {
  const matching = nextClips.filter((candidate) =>
    sameClipSource(clip, candidate),
  );
  if (matching.length === 0) return { beforeEnd: null, afterStart: null };

  const sourceSec = clipSourceAt(clip, playheadSec);
  let before: ClipRow | null = null;
  let after: ClipRow | null = null;
  for (const candidate of matching) {
    if (candidate.source_end <= sourceSec + TIME_EPS_SEC) {
      if (
        before === null ||
        candidate.source_end > before.source_end + TIME_EPS_SEC ||
        (Math.abs(candidate.source_end - before.source_end) <= TIME_EPS_SEC &&
          Math.abs(candidate.timeline_end - playheadSec) <
            Math.abs(before.timeline_end - playheadSec))
      ) {
        before = candidate;
      }
    }
    if (candidate.source_start >= sourceSec - TIME_EPS_SEC) {
      if (
        after === null ||
        candidate.source_start < after.source_start - TIME_EPS_SEC ||
        (Math.abs(candidate.source_start - after.source_start) <=
          TIME_EPS_SEC &&
          Math.abs(candidate.timeline_start - playheadSec) <
            Math.abs(after.timeline_start - playheadSec))
      ) {
        after = candidate;
      }
    }
  }
  return {
    beforeEnd: before ? before.timeline_end : null,
    afterStart: after ? after.timeline_start : null,
  };
}

function survivingClipForEnd(
  prevClip: ClipRow,
  nextClips: readonly ClipRow[],
): ClipRow | null {
  const matching = nextClips.filter((candidate) =>
    sameClipSource(prevClip, candidate),
  );
  if (matching.length === 0) return null;

  const byId = matching.find(
    (candidate) =>
      candidate.id === prevClip.id &&
      candidate.source_start <= prevClip.source_end + TIME_EPS_SEC,
  );
  if (byId) return byId;

  let bestBeforeEnd: ClipRow | null = null;
  for (const candidate of matching) {
    if (
      candidate.source_start < prevClip.source_end - TIME_EPS_SEC &&
      candidate.source_end <= prevClip.source_end + TIME_EPS_SEC
    ) {
      if (
        bestBeforeEnd === null ||
        candidate.source_end > bestBeforeEnd.source_end + TIME_EPS_SEC ||
        (Math.abs(candidate.source_end - bestBeforeEnd.source_end) <=
          TIME_EPS_SEC &&
          Math.abs(candidate.timeline_end - prevClip.timeline_end) <
            Math.abs(bestBeforeEnd.timeline_end - prevClip.timeline_end))
      ) {
        bestBeforeEnd = candidate;
      }
    }
  }
  if (bestBeforeEnd) return bestBeforeEnd;

  let fallback: ClipRow | null = null;
  for (const candidate of matching) {
    if (candidate.source_start <= prevClip.source_end + TIME_EPS_SEC) {
      if (
        fallback === null ||
        Math.abs(candidate.timeline_end - prevClip.timeline_end) <
          Math.abs(fallback.timeline_end - prevClip.timeline_end)
      ) {
        fallback = candidate;
      }
    }
  }
  return fallback;
}

/**
 * Compute the clip-anchored playhead position in `next` for a live listener
 * whose playhead was at `playheadSec` in `prev`, or `null` when no seek is needed.
 */
export function anchoredPlayheadAfterProject(
  prev: ProjectView | null,
  next: ProjectView | null,
  playheadSec: number,
): number | null {
  if (!prev || !next || !Number.isFinite(playheadSec) || playheadSec <= 0) {
    return null;
  }
  const prevTracks = prev.clips?.tracks ?? {};
  const nextTracks = next.clips?.tracks ?? {};
  const rawPrevDuration = prev.timeline_duration_sec;
  const prevDuration =
    typeof rawPrevDuration === "number" && Number.isFinite(rawPrevDuration)
      ? Math.max(0, rawPrevDuration)
      : 0;
  const rawDuration = next.timeline_duration_sec;
  const nextDuration =
    typeof rawDuration === "number" && Number.isFinite(rawDuration)
      ? Math.max(0, rawDuration)
      : 0;

  const finalize = (rawSec: number): number | null => {
    const clamped =
      nextDuration > 0 ? Math.min(Math.max(0, rawSec), nextDuration) : 0;
    if (
      !Number.isFinite(clamped) ||
      Math.abs(clamped - playheadSec) <= ANCHOR_EPS_SEC
    ) {
      return null;
    }
    return clamped;
  };

  if (clipsGeometryEqual(prevTracks, nextTracks)) {
    if (
      prevDuration > nextDuration &&
      playheadSec > nextDuration + ANCHOR_EPS_SEC
    ) {
      return finalize(nextDuration);
    }
    return null;
  }

  const trackIds = preferredTrackIds(prev, prevTracks);
  const cutCoverings: Array<{ trackId: string; clip: ClipRow }> = [];

  // Pass 1: if any covering clip's source moment survived directly on its track,
  // stay anchored to that surviving speech before falling back to cut bounds.
  for (const trackId of trackIds) {
    const covering = coveringClipOnTrack(
      prevTracks[trackId] ?? [],
      playheadSec,
    );
    if (!covering) continue;
    const direct = directAnchorFromCoveringClip(
      covering,
      nextTracks[trackId] ?? [],
      playheadSec,
    );
    if (direct !== null) {
      return finalize(direct);
    }
    cutCoverings.push({ trackId, clip: covering });
  }

  let bestPreceding: {
    prevClip: ClipRow;
    surviving: ClipRow;
  } | null = null;

  for (const trackId of trackIds) {
    for (const clip of prevTracks[trackId] ?? []) {
      if (clip.timeline_end > playheadSec + TIME_EPS_SEC) continue;
      if (
        bestPreceding !== null &&
        clip.timeline_end <= bestPreceding.prevClip.timeline_end
      ) {
        continue;
      }
      const surviving = survivingClipForEnd(clip, nextTracks[trackId] ?? []);
      if (surviving) {
        bestPreceding = { prevClip: clip, surviving };
      }
    }
  }

  // Pass 2: every covering clip at `playheadSec` was cut or deleted. Jump forward to
  // the earliest surviving audio after the cut across all tracks rather than rewinding
  // into a silent hole or already-played clip; fall back to `afterFloor` only when no
  // later surviving audio exists.
  if (cutCoverings.length > 0) {
    let afterFloor = bestPreceding ? bestPreceding.surviving.timeline_end : 0;
    let nextSurvivingStart: number | null = null;

    for (const { trackId, clip } of cutCoverings) {
      const { beforeEnd, afterStart } = cutBoundsFromCoveringClip(
        clip,
        nextTracks[trackId] ?? [],
        playheadSec,
      );
      if (beforeEnd !== null && beforeEnd > afterFloor) {
        afterFloor = beforeEnd;
      }
      if (
        afterStart !== null &&
        (nextSurvivingStart === null || afterStart < nextSurvivingStart)
      ) {
        nextSurvivingStart = afterStart;
      }
    }

    for (const trackId of trackIds) {
      for (const clip of nextTracks[trackId] ?? []) {
        if (clip.timeline_start < afterFloor - TIME_EPS_SEC) continue;
        if (
          nextSurvivingStart === null ||
          clip.timeline_start < nextSurvivingStart
        ) {
          nextSurvivingStart = clip.timeline_start;
        }
      }
    }

    return finalize(nextSurvivingStart ?? afterFloor);
  }

  if (bestPreceding) {
    const offset = Math.max(
      0,
      playheadSec - bestPreceding.prevClip.timeline_end,
    );
    return finalize(bestPreceding.surviving.timeline_end + offset);
  }

  if (playheadSec > nextDuration) {
    return finalize(nextDuration);
  }

  return null;
}
