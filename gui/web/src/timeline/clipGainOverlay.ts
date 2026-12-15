import {
  automaticSpansOf,
  type ClipFade,
  effectiveGainAt,
  gainBreakpoints,
  muteSpansOf,
  renderedFadeSec,
  type VolumePoint,
} from "../audio/gainCurve";
import { expandTimedRows } from "../audio/timedShells";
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

export function clipGainDips(
  clips: readonly ClipRow[],
  volume: readonly VolumePoint[],
): ClipGainDip[] {
  const shells = expandTimedRows(clips);
  const { gapIn, gapOut, microFadeMsOf } = shellGapEdges(clips, shells);
  const beforeCut = clipIdsBeforeCut(shells.rows);
  const blendedLeft = clipIdsBeforeBlend(shells.rows);
  const out: ClipGainDip[] = [];
  for (const clip of shells.rows) {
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
    const mute = muteSpansOf([
      ...(clip.mute_regions ?? []),
      ...(clip.ignored_word_regions ?? []),
    ]);
    const automaticMute = automaticSpansOf(clip.off_speaker_mute_regions);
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
    const length = end - start;
    const regions: [number, number][] = [];
    if (fadeInSec > 0)
      regions.push([start, start + renderedFadeSec(length, fadeInSec)]);
    if (fadeOutSec > 0)
      regions.push([end - renderedFadeSec(length, fadeOutSec), end]);
    const shift = start - clip.source_start;
    const at = (sec: number) =>
      scale === 1 ? sec + shift : start + (sec - clip.source_start) * scale;
    for (const span of [...mute, ...automaticMute])
      regions.push([
        Math.max(start, at(span.start)),
        Math.min(end, at(span.end)),
      ]);
    for (const [from, to] of regions) {
      const dip = dipOver(volume, fade, clipId, from, to);
      if (dip) out.push(dip);
    }
  }
  return out;
}
