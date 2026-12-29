import { TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow, ProjectView } from "../types/project";
import {
  clipTimelineToSource,
  clipTimingSteps,
  clipVirtualPieces,
  pieceTimelineEnd,
} from "./clipTiming";
import { originTrackId, sourceSecInClipToTimeline } from "./timebase";

const ANCHOR_EPS_SEC = 0.001;

function timingStepsEqual(a: ClipRow["timing"], b: ClipRow["timing"]): boolean {
  if ((a?.drift_ppm ?? 0) !== (b?.drift_ppm ?? 0)) return false;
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
  next: ProjectView,
  prevTracks: Record<string, ClipRow[]>,
  nextTracks: Record<string, ClipRow[]>,
): string[] {
  const hasClips = (trackId: string): boolean =>
    (prevTracks[trackId]?.length ?? 0) > 0 ||
    (nextTracks[trackId]?.length ?? 0) > 0;

  const seenDialogue = new Set<string>();
  const dialogue: string[] = [];
  for (const track of [...prev.tracks, ...next.tracks]) {
    if (
      track.role === "dialogue" &&
      hasClips(track.id) &&
      !seenDialogue.has(track.id)
    ) {
      seenDialogue.add(track.id);
      dialogue.push(track.id);
    }
  }
  if (dialogue.length > 0) return dialogue;

  const seen = new Set<string>();
  const all: string[] = [];
  for (const track of [...prev.tracks, ...next.tracks]) {
    if (hasClips(track.id) && !seen.has(track.id)) {
      seen.add(track.id);
      all.push(track.id);
    }
  }
  for (const trackId of [
    ...Object.keys(prevTracks),
    ...Object.keys(nextTracks),
  ]) {
    if (hasClips(trackId) && !seen.has(trackId)) {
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

function clipHoleAt(
  clip: ClipRow,
  timelineSec: number,
): { sourceSec: number; offsetSec: number } | null {
  if (!clip.timing) return null;
  const t = Math.min(
    Math.max(timelineSec, clip.timeline_start),
    clip.timeline_end,
  );
  const pieces = clipVirtualPieces(clip);
  for (let i = 0; i + 1 < pieces.length; i += 1) {
    const before = pieces[i]!;
    const after = pieces[i + 1]!;
    const holeStart = pieceTimelineEnd(before);
    const holeEnd = after.tlA;
    if (
      holeEnd > holeStart + TIME_EPS_SEC &&
      t >= holeStart - TIME_EPS_SEC &&
      t < holeEnd - TIME_EPS_SEC
    ) {
      return {
        sourceSec: after.srcA,
        offsetSec: Math.max(0, t - holeStart),
      };
    }
  }
  return null;
}

function clipSourceAt(clip: ClipRow, timelineSec: number): number {
  const t = Math.min(
    Math.max(timelineSec, clip.timeline_start),
    clip.timeline_end,
  );
  if (clip.timing) {
    if (t >= clip.timeline_end - TIME_EPS_SEC) return clip.source_end;
    const mapped = clipTimelineToSource(clip, t);
    if (mapped !== null) return mapped;
    const hole = clipHoleAt(clip, t);
    if (hole !== null) return hole.sourceSec;
    const nudged = clipTimelineToSource(clip, t + TIME_EPS_SEC);
    if (nudged !== null) return nudged;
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

function clipTimelineAtHole(
  clip: ClipRow,
  hole: { sourceSec: number; offsetSec: number },
): number {
  if (clip.timing) {
    const pieces = clipVirtualPieces(clip);
    for (let i = 0; i + 1 < pieces.length; i += 1) {
      const before = pieces[i]!;
      const after = pieces[i + 1]!;
      const holeStart = pieceTimelineEnd(before);
      const holeEnd = after.tlA;
      if (
        holeEnd > holeStart + TIME_EPS_SEC &&
        Math.abs(after.srcA - hole.sourceSec) <= TIME_EPS_SEC
      ) {
        return Math.min(holeStart + hole.offsetSec, holeEnd);
      }
    }
  }
  return clipTimelineAt(clip, hole.sourceSec);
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

function isUnmergedOtherPrevClip(
  clip: ClipRow,
  candidate: ClipRow,
  prevTrackClips: readonly ClipRow[],
): boolean {
  if (candidate.id === clip.id) return false;
  const prevOther = prevTrackClips.find((other) => other.id === candidate.id);
  if (!prevOther) return false;
  // Separate occurrences from `prev` (e.g., cold-open teasers or outro recaps) stay
  // within their prior source bounds. Allow a clip that expanded outside its prior
  // bounds to absorb `clip`'s source range (e.g., Undo / heal-join merges).
  const expandedIntoClip =
    overlapsSource(clip, candidate) &&
    (candidate.source_start < prevOther.source_start - TIME_EPS_SEC ||
      candidate.source_end > prevOther.source_end + TIME_EPS_SEC);
  return !expandedIntoClip;
}

function directAnchorFromCoveringClip(
  clip: ClipRow,
  prevTrackClips: readonly ClipRow[],
  nextClips: readonly ClipRow[],
  playheadSec: number,
): number | null {
  const matching = nextClips.filter(
    (candidate) =>
      sameClipSource(clip, candidate) &&
      !isUnmergedOtherPrevClip(clip, candidate, prevTrackClips),
  );
  if (matching.length === 0) return null;

  const hole = clipHoleAt(clip, playheadSec);
  const sourceSec = hole ? hole.sourceSec : clipSourceAt(clip, playheadSec);
  const mapIn = (candidate: ClipRow): number =>
    hole
      ? clipTimelineAtHole(candidate, hole)
      : clipTimelineAt(candidate, sourceSec);

  const byId = matching.find(
    (n) =>
      n.id === clip.id &&
      n.source_start - TIME_EPS_SEC <= sourceSec &&
      sourceSec <= n.source_end + TIME_EPS_SEC,
  );
  if (byId) {
    return mapIn(byId);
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

  let bestTimeline = mapIn(directPool[0]!);
  let bestDist = Math.abs(bestTimeline - playheadSec);
  for (let i = 1; i < directPool.length; i += 1) {
    const timeline = mapIn(directPool[i]!);
    const dist = Math.abs(timeline - playheadSec);
    if (dist < bestDist) {
      bestTimeline = timeline;
      bestDist = dist;
    }
  }
  return bestTimeline;
}

function overlapsSource(a: ClipRow, b: ClipRow): boolean {
  return (
    b.source_start < a.source_end - TIME_EPS_SEC &&
    b.source_end > a.source_start + TIME_EPS_SEC
  );
}

function cutBoundsFromCoveringClip(
  clip: ClipRow,
  prevTrackClips: readonly ClipRow[],
  nextClips: readonly ClipRow[],
  playheadSec: number,
): { beforeEnd: number | null; afterStart: number | null } {
  const matching = nextClips.filter(
    (candidate) =>
      sameClipSource(clip, candidate) &&
      !isUnmergedOtherPrevClip(clip, candidate, prevTrackClips),
  );
  if (matching.length === 0) return { beforeEnd: null, afterStart: null };

  const sourceSec = clipSourceAt(clip, playheadSec);
  let before: ClipRow | null = null;
  let after: ClipRow | null = null;
  for (const candidate of matching) {
    if (
      candidate.source_start >= clip.source_start - TIME_EPS_SEC &&
      candidate.source_end <= sourceSec + TIME_EPS_SEC
    ) {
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
    if (
      candidate.source_start >= sourceSec - TIME_EPS_SEC &&
      candidate.source_end <= clip.source_end + TIME_EPS_SEC
    ) {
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

function survivingTimelineEndForClip(
  prevClip: ClipRow,
  prevTrackClips: readonly ClipRow[],
  nextClips: readonly ClipRow[],
): number | null {
  const matching = nextClips.filter(
    (candidate) =>
      sameClipSource(prevClip, candidate) &&
      !isUnmergedOtherPrevClip(prevClip, candidate, prevTrackClips) &&
      overlapsSource(prevClip, candidate),
  );
  if (matching.length === 0) return null;

  const endIn = (candidate: ClipRow): number =>
    clipTimelineAt(
      candidate,
      Math.min(candidate.source_end, prevClip.source_end),
    );

  const byId = matching.find((candidate) => candidate.id === prevClip.id);
  if (byId) return endIn(byId);

  let bestBeforeEnd: ClipRow | null = null;
  for (const candidate of matching) {
    if (candidate.source_end <= prevClip.source_end + TIME_EPS_SEC) {
      if (
        bestBeforeEnd === null ||
        candidate.source_end > bestBeforeEnd.source_end + TIME_EPS_SEC ||
        (Math.abs(candidate.source_end - bestBeforeEnd.source_end) <=
          TIME_EPS_SEC &&
          Math.abs(endIn(candidate) - prevClip.timeline_end) <
            Math.abs(endIn(bestBeforeEnd) - prevClip.timeline_end))
      ) {
        bestBeforeEnd = candidate;
      }
    }
  }
  if (bestBeforeEnd) return endIn(bestBeforeEnd);

  let fallback: ClipRow | null = null;
  for (const candidate of matching) {
    if (
      fallback === null ||
      Math.abs(endIn(candidate) - prevClip.timeline_end) <
        Math.abs(endIn(fallback) - prevClip.timeline_end)
    ) {
      fallback = candidate;
    }
  }
  return fallback ? endIn(fallback) : null;
}

/**
 * Where the music that plays at `playheadSec` went, when nobody speaks there, as in an intro. While
 * talk follows, it counts only when that talk went along: a bed slid on its own takes no listener.
 */
function followedMusic(
  prev: ProjectView,
  prevTracks: Record<string, ClipRow[]>,
  nextTracks: Record<string, ClipRow[]>,
  playheadSec: number,
): number | null {
  const movedTo = (clip: ClipRow, sec: number) =>
    directAnchorFromCoveringClip(
      clip,
      prevTracks[clip.track_id] ?? [],
      nextTracks[clip.track_id] ?? [],
      sec,
    );
  const talk = prev.tracks
    .filter((track) => track.role === "dialogue")
    .flatMap((track) => prevTracks[track.id] ?? [])
    .filter((clip) => clip.timeline_start >= playheadSec)
    .sort((a, b) => a.timeline_start - b.timeline_start)[0];
  const talkAt = talk && movedTo(talk, talk.timeline_start);
  if (talkAt === null) return null;
  for (const lane of Object.values(prevTracks)) {
    const music = coveringClipOnTrack(lane, playheadSec);
    const at = music && movedTo(music, playheadSec);
    if (at == null) continue;
    const together =
      !talk ||
      talkAt === undefined ||
      Math.abs(at - playheadSec - (talkAt - talk.timeline_start)) <=
        ANCHOR_EPS_SEC;
    if (together) return at;
  }
  return null;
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

  const trackIds = preferredTrackIds(prev, next, prevTracks, nextTracks);
  const cutCoverings: Array<{ trackId: string; clip: ClipRow }> = [];

  // Pass 1a: if any covering clip's source moment survived directly on its own track,
  // stay anchored to that surviving speech before falling back to cross-track moves or cut bounds.
  for (const trackId of trackIds) {
    const covering = coveringClipOnTrack(
      prevTracks[trackId] ?? [],
      playheadSec,
    );
    if (!covering) continue;
    const direct = directAnchorFromCoveringClip(
      covering,
      prevTracks[trackId] ?? [],
      nextTracks[trackId] ?? [],
      playheadSec,
    );
    if (direct !== null) {
      return finalize(direct);
    }
    cutCoverings.push({ trackId, clip: covering });
  }

  if (cutCoverings.length === 0) {
    const followed = finalize(
      followedMusic(prev, prevTracks, nextTracks, playheadSec) ?? playheadSec,
    );
    if (followed !== null) return followed;
  }

  // Pass 1b: if a covering clip was moved to another track (e.g. MoveClips / "Move range to speaker"),
  // follow its surviving source moment onto the destination track.
  for (const { trackId, clip } of cutCoverings) {
    for (const otherTrackId of trackIds) {
      if (otherTrackId === trackId) continue;
      const moved = directAnchorFromCoveringClip(
        clip,
        prevTracks[otherTrackId] ?? [],
        nextTracks[otherTrackId] ?? [],
        playheadSec,
      );
      if (moved !== null) {
        return finalize(moved);
      }
    }
  }

  let bestPreceding: {
    prevClip: ClipRow;
    survivingEnd: number;
  } | null = null;
  let maxPrecedingSurvivingEnd = 0;

  for (const trackId of trackIds) {
    const prevTrackClips = prevTracks[trackId] ?? [];
    const nextTrackClips = nextTracks[trackId] ?? [];
    for (const clip of prevTrackClips) {
      if (clip.timeline_end > playheadSec + TIME_EPS_SEC) continue;
      const survivingEnd = survivingTimelineEndForClip(
        clip,
        prevTrackClips,
        nextTrackClips,
      );
      if (survivingEnd === null) continue;
      if (survivingEnd > maxPrecedingSurvivingEnd) {
        maxPrecedingSurvivingEnd = survivingEnd;
      }
      if (
        bestPreceding === null ||
        clip.timeline_end > bestPreceding.prevClip.timeline_end
      ) {
        bestPreceding = { prevClip: clip, survivingEnd };
      }
    }
  }

  // Pass 2: every covering clip at `playheadSec` was cut or deleted. Jump forward to
  // the earliest surviving audio after the cut across all tracks rather than rewinding
  // into a silent hole or already-played clip; fall back to `afterFloor` only when no
  // later surviving audio exists.
  if (cutCoverings.length > 0) {
    let afterFloor = maxPrecedingSurvivingEnd;
    const cutAfterStarts: number[] = [];

    for (const { trackId, clip } of cutCoverings) {
      const { beforeEnd, afterStart } = cutBoundsFromCoveringClip(
        clip,
        prevTracks[trackId] ?? [],
        nextTracks[trackId] ?? [],
        playheadSec,
      );
      if (beforeEnd !== null && beforeEnd > afterFloor) {
        afterFloor = beforeEnd;
      }
      if (afterStart !== null) {
        cutAfterStarts.push(afterStart);
      }
    }

    let nextSurvivingStart: number | null = null;
    for (const afterStart of cutAfterStarts) {
      if (afterStart < afterFloor - TIME_EPS_SEC) continue;
      if (nextSurvivingStart === null || afterStart < nextSurvivingStart) {
        nextSurvivingStart = afterStart;
      }
    }

    for (const trackId of trackIds) {
      for (const clip of nextTracks[trackId] ?? []) {
        if (
          clip.timeline_start < afterFloor - TIME_EPS_SEC &&
          afterFloor < clip.timeline_end - TIME_EPS_SEC
        ) {
          if (nextSurvivingStart === null || afterFloor < nextSurvivingStart) {
            nextSurvivingStart = afterFloor;
          }
          continue;
        }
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
    return finalize(bestPreceding.survivingEnd + offset);
  }

  if (playheadSec > nextDuration) {
    return finalize(nextDuration);
  }

  return null;
}
