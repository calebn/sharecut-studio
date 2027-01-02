import {
  type ClipFade,
  cachedAutomaticSpans,
  cachedMuteSpans,
  edgeFadesSec,
  evaluateGainAtTimes,
  gainBreakpoints,
  type MuteSpan,
  type VolumePoint,
} from "../audio/gainCurve";
import { expandTimedRows, type TimedShells } from "../audio/timedShells";
import {
  blendsIn,
  clipIdsBeforeBlend,
  clipIdsBeforeCut,
  gapEdgeFadeSec,
  isCutJoin,
  shellGapEdges,
} from "../edit/joinRender";
import { SPLIT_MICRO_FADE_MS } from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import { clipTimeScale } from "../utils/clipTiming";
import { windowedIntervals } from "./intervalWindow";

export interface ClipGainPoint {
  readonly time: number;
  readonly gain: number;
}

export interface ClipGainDip {
  readonly clipId: string;
  readonly points: readonly ClipGainPoint[];
}

function dipOver(
  volume: readonly VolumePoint[],
  fade: ClipFade,
  clipId: string,
  from: number,
  to: number,
): ClipGainDip | null {
  if (to <= from) return null;
  const times = [from, ...gainBreakpoints(volume, fade, from, to), to];
  const gains = evaluateGainAtTimes(volume, fade, times);
  const points = new Array<ClipGainPoint>(times.length);
  for (let i = 0; i < times.length; i += 1) {
    points[i] = { time: times[i]!, gain: gains[i]! };
  }
  return { clipId, points };
}

interface ClipGainPrep {
  readonly shells: TimedShells;
  readonly gapIn: ReadonlySet<string>;
  readonly gapOut: ReadonlySet<string>;
  readonly microFadeMsOf: ReadonlyMap<string, number>;
  readonly beforeCut: ReadonlySet<string>;
  readonly blendedLeft: ReadonlySet<string>;
}

const prepCache = new WeakMap<readonly ClipRow[], ClipGainPrep>();
const clipStartOf = (clip: ClipRow): number => clip.timeline_start;
const clipEndOf = (clip: ClipRow): number => clip.timeline_end;

function firstMuteAtOrAfter(
  spans: readonly MuteSpan[],
  srcLimit: number,
): number {
  let lo = 0;
  let hi = spans.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (spans[mid]!.end < srcLimit) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function getClipGainPrep(clips: readonly ClipRow[]): ClipGainPrep {
  const cached = prepCache.get(clips);
  if (cached) return cached;
  const shells = expandTimedRows(clips);
  const { gapIn, gapOut, microFadeMsOf } = shellGapEdges(clips, shells);
  const beforeCut = clipIdsBeforeCut(shells.rows);
  const blendedLeft = clipIdsBeforeBlend(shells.rows);
  const prep: ClipGainPrep = {
    shells,
    gapIn,
    gapOut,
    microFadeMsOf,
    beforeCut,
    blendedLeft,
  };
  prepCache.set(clips, prep);
  return prep;
}

function appendShellDips(
  clip: ClipRow,
  prep: ClipGainPrep,
  volume: readonly VolumePoint[],
  out: ClipGainDip[],
  windowStart?: number,
  windowEnd?: number,
): void {
  const { shells, gapIn, gapOut, microFadeMsOf, beforeCut, blendedLeft } = prep;
  const clipId = shells.parentOf.get(clip.id) ?? clip.id;
  const microFadeMs = microFadeMsOf.get(clip.track_id) ?? SPLIT_MICRO_FADE_MS;
  // A drifting clip plays its fades and mutes on its own clock (#5589).
  const scale = clipTimeScale(clip);
  const fadeInSec = gapIn.has(clip.id)
    ? gapEdgeFadeSec(clip, clip.fade_in_ms, microFadeMs) * scale
    : isCutJoin(clip) || blendsIn(clip)
      ? 0
      : (Math.max(0, clip.fade_in_ms) / 1000) * scale;
  const fadeOutSec = gapOut.has(clip.id)
    ? gapEdgeFadeSec(clip, clip.fade_out_ms, microFadeMs) * scale
    : beforeCut.has(clip.id) || blendedLeft.has(clip.id)
      ? 0
      : (Math.max(0, clip.fade_out_ms) / 1000) * scale;
  const mute = cachedMuteSpans(clip.mute_regions, clip.ignored_word_regions);
  const automaticMute = cachedAutomaticSpans(clip.off_speaker_mute_regions);
  const start = clip.timeline_start;
  const end = clip.timeline_end;
  const fade: ClipFade = {
    timelineStartSec: start,
    timelineEndSec: end,
    fadeInSec,
    fadeOutSec,
    fadeInCurve: clip.fade_in_curve,
    fadeOutCurve: clip.fade_out_curve,
    sourceStartSec: clip.source_start,
    mute,
    automaticMute,
    ...(scale !== 1 && { timeScale: scale }),
  };
  const [fadeIn, fadeOut] = edgeFadesSec(end - start, fadeInSec, fadeOutSec);
  const regions: [number, number][] = [];
  if (fadeIn > 0) regions.push([start, start + fadeIn]);
  if (fadeOut > 0) regions.push([end - fadeOut, end]);
  const hasWindow = windowStart !== undefined && windowEnd !== undefined;
  if (mute.length > 0 || automaticMute.length > 0) {
    const shift = start - clip.source_start;
    const at = (sec: number) =>
      scale === 1 ? sec + shift : start + (sec - clip.source_start) * scale;
    const canSliceWindow =
      hasWindow &&
      Number.isFinite(windowStart) &&
      Number.isFinite(windowEnd) &&
      scale > 0 &&
      Number.isFinite(scale);
    const rawLo = canSliceWindow
      ? clip.source_start + (windowStart - start) / scale
      : Number.NEGATIVE_INFINITY;
    const rawHi = canSliceWindow
      ? clip.source_start + (windowEnd - start) / scale
      : Number.POSITIVE_INFINITY;
    const srcSlack = canSliceWindow
      ? Math.max(1e-9, (Math.abs(rawLo) + Math.abs(rawHi)) * 1e-12)
      : 0;
    const srcLo = rawLo - srcSlack;
    const srcHi = rawHi + srcSlack;
    let muteStartIdx = 0;
    if (canSliceWindow && mute.length > 8) {
      muteStartIdx = firstMuteAtOrAfter(mute, srcLo);
    }
    for (let i = muteStartIdx; i < mute.length; i += 1) {
      const span = mute[i]!;
      if (canSliceWindow && span.start > srcHi) break;
      regions.push([
        Math.max(start, at(span.start)),
        Math.min(end, at(span.end)),
      ]);
    }
    for (let i = 0; i < automaticMute.length; i += 1) {
      const span = automaticMute[i]!;
      if (canSliceWindow && (span.end < srcLo || span.start > srcHi)) continue;
      regions.push([
        Math.max(start, at(span.start)),
        Math.min(end, at(span.end)),
      ]);
    }
  }
  for (const [from, to] of regions) {
    if (to <= from) continue;
    if (hasWindow && !(to >= windowStart && from <= windowEnd)) continue;
    const dip = dipOver(volume, fade, clipId, from, to);
    if (dip) out.push(dip);
  }
}

export function clipGainDips(
  clips: readonly ClipRow[],
  volume: readonly VolumePoint[],
): ClipGainDip[] {
  if (clips.length === 0) return [];
  const prep = getClipGainPrep(clips);
  const out: ClipGainDip[] = [];
  for (const clip of prep.shells.rows) {
    appendShellDips(clip, prep, volume, out);
  }
  return out;
}

/** Dips for `clips` intersecting `[windowStart, windowEnd]` via WeakMap-cached shell metadata. */
export function clipGainDipsInWindow(
  clips: readonly ClipRow[],
  volume: readonly VolumePoint[],
  windowStart: number,
  windowEnd: number,
): ClipGainDip[] {
  if (clips.length === 0) return [];
  const prep = getClipGainPrep(clips);
  const visibleRows = windowedIntervals(
    prep.shells.rows,
    clipStartOf,
    clipEndOf,
    windowStart,
    windowEnd,
    (clip) =>
      clip.timeline_end >= windowStart && clip.timeline_start <= windowEnd,
  );
  if (visibleRows.length === 0) return [];
  const out: ClipGainDip[] = [];
  for (const clip of visibleRows) {
    appendShellDips(clip, prep, volume, out, windowStart, windowEnd);
  }
  return out;
}
