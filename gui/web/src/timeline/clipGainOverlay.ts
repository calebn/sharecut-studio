import {
  type AutomaticMuteSpan,
  automaticSpansOf,
  type ClipFade,
  edgeFadesSec,
  effectiveGainAt,
  gainBreakpoints,
  type MuteSpan,
  muteSpansOf,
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
  return {
    clipId,
    points: times.map((time) => ({
      time,
      gain: effectiveGainAt(volume, fade, time),
    })),
  };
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
const EMPTY_MUTES: readonly MuteSpan[] = [];
const EMPTY_AUTO_MUTES: readonly AutomaticMuteSpan[] = [];
const clipStartOf = (clip: ClipRow): number => clip.timeline_start;
const clipEndOf = (clip: ClipRow): number => clip.timeline_end;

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
  const manualRegions = clip.mute_regions;
  const ignoredRegions = clip.ignored_word_regions;
  const mute =
    manualRegions?.length && ignoredRegions?.length
      ? muteSpansOf([...manualRegions, ...ignoredRegions])
      : manualRegions?.length
        ? muteSpansOf(manualRegions)
        : ignoredRegions?.length
          ? muteSpansOf(ignoredRegions)
          : EMPTY_MUTES;
  const automaticMute = clip.off_speaker_mute_regions?.length
    ? automaticSpansOf(clip.off_speaker_mute_regions)
    : EMPTY_AUTO_MUTES;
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
  if (mute.length > 0 || automaticMute.length > 0) {
    const shift = start - clip.source_start;
    const at = (sec: number) =>
      scale === 1 ? sec + shift : start + (sec - clip.source_start) * scale;
    for (const span of mute) {
      regions.push([
        Math.max(start, at(span.start)),
        Math.min(end, at(span.end)),
      ]);
    }
    for (const span of automaticMute) {
      regions.push([
        Math.max(start, at(span.start)),
        Math.min(end, at(span.end)),
      ]);
    }
  }
  const hasWindow = windowStart !== undefined && windowEnd !== undefined;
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
