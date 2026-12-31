import type { FadeCurve } from "../types/project";

export interface VolumePoint {
  readonly time: number;
  readonly value: number;
}

export interface ClipFade {
  readonly timelineStartSec: number;
  readonly timelineEndSec: number;
  readonly fadeInSec: number;
  readonly fadeOutSec: number;
  readonly fadeInCurve?: FadeCurve;
  readonly fadeOutCurve?: FadeCurve;
  /** The fade is a crossfade's ramp, which takes no room from the other edge's fade. */
  readonly blendsIn?: boolean;
  readonly blendsOut?: boolean;
  /** Source second the clip starts at; with `mute`, places the mutes on the timeline. */
  readonly sourceStartSec?: number;
  readonly mute?: readonly MuteSpan[];
  /** Off-speaker (automatic) mute spans in source seconds; see `automaticGainAt`. */
  readonly automaticMute?: readonly AutomaticMuteSpan[];
  readonly gainLinear?: number;
  /** Timeline seconds per source second of a drifting clip (#5589); absent at rate 1. */
  readonly timeScale?: number;
}

/** The source second under timeline `sec` of `clip`, at its rate. */
function sourceSecAt(clip: ClipFade, sec: number): number {
  const scale = clip.timeScale ?? 1;
  return scale === 1
    ? (clip.sourceStartSec ?? 0) + sec - clip.timelineStartSec
    : (clip.sourceStartSec ?? 0) + (sec - clip.timelineStartSec) / scale;
}

/** The timeline second `clip` plays source second `at` at. */
function timelineSecOf(clip: ClipFade, at: number): number {
  const scale = clip.timeScale ?? 1;
  return scale === 1
    ? at + (clip.timelineStartSec - (clip.sourceStartSec ?? 0))
    : clip.timelineStartSec + (at - (clip.sourceStartSec ?? 0)) * scale;
}

/** One automatic off-speaker mute in source seconds: `SourceMuteEnvelope` in `engines/audio.py`. */
export interface AutomaticMuteSpan {
  readonly start: number;
  readonly end: number;
  readonly fadeOutSec: number;
  readonly fadeInSec: number;
}

export interface AutomaticMuteRegionLike {
  readonly start_s: number;
  readonly end_s: number;
  readonly fade_out_ms?: number;
  readonly fade_in_ms?: number;
}

/** One mute-in-place span in source seconds: `MuteEnvelope` in `engines/audio.py`. */
export interface MuteSpan {
  readonly start: number;
  readonly end: number;
  readonly fadeOutSec: number;
  readonly fadeInSec: number;
  /** Linear: 0 for a mute, 10**(dB/20) for a lowered span. */
  readonly gain: number;
  /** The gain its fades come from and go to, 1 unless another span is beside it. */
  readonly before: number;
  readonly after: number;
}

export interface MuteRegionLike {
  readonly start_s: number;
  readonly end_s: number;
  readonly fade_out_ms?: number;
  readonly fade_in_ms?: number;
  readonly gain_db?: number | null;
}

/** The server's default `MUTE_FADE_MS`. */
const MUTE_FADE_MS = 5;
/** `REGION_TOUCH_SEC`: spans this near have nothing between them. */
const TOUCH_SEC = 1e-6;

/**
 * A clip's mute regions as the render's spans, which never overlap (`_envelopes` in
 * `engines/mute_regions.py`): the quietest region counts, regions of one gain that touch are
 * one span, and between two gains only the quieter one fades, from gain to gain.
 */
export function muteSpansOf(
  regions: readonly MuteRegionLike[] | undefined,
): MuteSpan[] {
  if (!regions?.length) return [];
  const sorted = [...regions]
    .sort((a, b) => a.start_s - b.start_s || a.end_s - b.end_s)
    .map((region) => ({
      start: region.start_s,
      end: region.end_s,
      fadeOutSec: (region.fade_out_ms ?? MUTE_FADE_MS) / 1000,
      fadeInSec: (region.fade_in_ms ?? MUTE_FADE_MS) / 1000,
      gain: region.gain_db == null ? 0 : Math.pow(10, region.gain_db / 20),
    }));
  const startsAs = new Map<string, number>();
  const endsAs = new Map<string, number>();
  for (const { start, end, fadeOutSec, fadeInSec, gain } of sorted) {
    if (!startsAs.has(`${start} ${gain}`))
      startsAs.set(`${start} ${gain}`, fadeOutSec);
    if (!endsAs.has(`${end} ${gain}`)) endsAs.set(`${end} ${gain}`, fadeInSec);
  }
  const edges = [
    ...new Set(sorted.flatMap(({ start, end }) => [start, end])),
  ].sort((a, b) => a - b);
  const held: { start: number; end: number; gain: number }[] = [];
  let active: typeof sorted = [];
  let begun = 0;
  for (const [index, start] of edges.entries()) {
    const end = edges[index + 1];
    if (end === undefined) break;
    while (begun < sorted.length && sorted[begun]!.start <= start)
      active.push(sorted[begun++]!);
    active = active.filter((region) => region.end > start);
    if (!active.length) continue;
    const gain = Math.min(...active.map((region) => region.gain));
    const last = held.at(-1);
    if (last?.gain === gain && start - last.end <= TOUCH_SEC) last.end = end;
    else held.push({ start, end, gain });
  }
  return held.map((span, index) => {
    const { start, end, gain } = span;
    const left = held[index - 1];
    const right = held[index + 1];
    const before = left && start - left.end <= TOUCH_SEC ? left.gain : 1;
    const after = right && right.start - end <= TOUCH_SEC ? right.gain : 1;
    return {
      ...span,
      before,
      after,
      fadeOutSec: before > gain ? (startsAs.get(`${start} ${gain}`) ?? 0) : 0,
      fadeInSec: after > gain ? (endsAs.get(`${end} ${gain}`) ?? 0) : 0,
    };
  });
}

/** A clip's off-speaker regions as spans (the model's fades default to `MUTE_FADE_MS`). */
export function automaticSpansOf(
  regions: readonly AutomaticMuteRegionLike[] | undefined,
): AutomaticMuteSpan[] {
  if (!regions?.length) return [];
  return regions.map((region) => ({
    start: region.start_s,
    end: region.end_s,
    fadeOutSec: (region.fade_out_ms ?? MUTE_FADE_MS) / 1000,
    fadeInSec: (region.fade_in_ms ?? MUTE_FADE_MS) / 1000,
  }));
}

/**
 * The off-speaker gain at source second `sec`: `automatic_gain_expression` in `engines/ffmpeg/`.
 * Each region ramps down over its first fade and up over its last, silent between; fades that
 * overlap make a hard mute across the region. Regions combine by `min`, and are independent of
 * the ordinary mute spans (the render multiplies the two).
 */
export function automaticGainAt(
  spans: readonly AutomaticMuteSpan[],
  sec: number,
): number {
  let gain = 1;
  for (const { start, end, fadeOutSec, fadeInSec } of spans) {
    let fall = start + fadeOutSec;
    let rise = end - fadeInSec;
    if (fall > rise) {
      fall = start;
      rise = end;
    }
    let value = 1;
    if (sec >= start && sec < end) {
      if (sec < fall) value = (fall - sec) / (fall - start);
      else if (sec < rise) value = 0;
      else value = (sec - rise) / (end - rise);
    }
    gain = Math.min(gain, value);
  }
  return gain;
}

/**
 * The mute gain at source second `sec`: what `mute_gain_expression` renders. Its interval tree
 * reads only the latest span that has started, so where spans abut the later one wins.
 */
export function muteGainAt(spans: readonly MuteSpan[], sec: number): number {
  let span: MuteSpan | undefined;
  for (const candidate of spans) if (candidate.start <= sec) span = candidate;
  if (!span || sec > span.end) return 1;
  const { start, end, fadeOutSec, fadeInSec, before, after } = span;
  const floor = span.gain;
  // Sample counts in the render, so a fade as long as the span still ramps.
  if (fadeOutSec + fadeInSec > end - start + 1e-6) return sec < end ? floor : 1;
  if (fadeOutSec > 0 && sec <= start + fadeOutSec)
    return before - ((before - floor) * (sec - start)) / fadeOutSec;
  if (sec <= end - fadeInSec) return floor;
  return fadeInSec > 0
    ? floor + ((after - floor) * (sec - (end - fadeInSec))) / fadeInSec
    : 1;
}

/** The mute at timeline `sec` of a clip that carries spans. */
function clipMuteGainAt(clip: ClipFade, sec: number): number {
  if (!clip.mute?.length) return 1;
  return muteGainAt(clip.mute, sourceSecAt(clip, sec));
}

/** The off-speaker gain at timeline `sec` of a clip that carries regions. */
function clipAutomaticGainAt(clip: ClipFade, sec: number): number {
  if (!clip.automaticMute?.length) return 1;
  return automaticGainAt(clip.automaticMute, sourceSecAt(clip, sec));
}

/**
 * What `edge_fades` in `engines/audio.py` renders: each fade at its full length, except that two
 * that would run into each other share the clip, at least half of it each.
 */
export function edgeFadesSec(
  clipSec: number,
  inSec: number,
  outSec: number,
): [number, number] {
  const half = Math.max(clipSec * 0.5, 0.001);
  return [
    Math.min(inSec, Math.max(half, clipSec - Math.max(outSec, 0))),
    Math.min(outSec, Math.max(half, clipSec - Math.max(inSec, 0))),
  ];
}

/** The lengths `clip`'s two edge ramps play. */
function clipFadesSec(clip: ClipFade): [number, number] {
  const length = clip.timelineEndSec - clip.timelineStartSec;
  const { fadeInSec, fadeOutSec } = clip;
  return [
    edgeFadesSec(length, fadeInSec, clip.blendsOut ? 0 : fadeOutSec)[0],
    edgeFadesSec(length, clip.blendsIn ? 0 : fadeInSec, fadeOutSec)[1],
  ];
}

const sortedPointsCache = new WeakMap<readonly VolumePoint[], boolean>();

function isSortedPoints(points: readonly VolumePoint[]): boolean {
  const cached = sortedPointsCache.get(points);
  if (cached !== undefined) return cached;
  let sorted = points.length === 0 || Number.isFinite(points[0]!.time);
  if (sorted) {
    for (let i = 1; i < points.length; i += 1) {
      const curr = points[i]!.time;
      if (!Number.isFinite(curr) || !(curr >= points[i - 1]!.time)) {
        sorted = false;
        break;
      }
    }
  }
  sortedPointsCache.set(points, sorted);
  return sorted;
}

/** First index in sorted `points` with `points[i].time > sec`. */
function firstPointAfter(points: readonly VolumePoint[], sec: number): number {
  let lo = 0;
  let hi = points.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (points[mid]!.time <= sec) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** The volume envelope at `sec`, the line `FFmpegEngine._volume_expression` renders. */
export function envelopeGainAt(
  points: readonly VolumePoint[],
  sec: number,
): number {
  const first = points[0];
  if (!first) return 1;
  if (points.length === 1 || sec < first.time) return first.value;
  if (points.length > 8 && Number.isFinite(sec) && isSortedPoints(points)) {
    const at = firstPointAfter(points, sec);
    if (at === 0) return first.value;
    if (at >= points.length) return points[points.length - 1]!.value;
    const left = points[at - 1]!;
    const right = points[at]!;
    return (
      left.value +
      ((sec - left.time) * (right.value - left.value)) /
        (right.time - left.time)
    );
  }
  for (let index = 1; index < points.length; index++) {
    const left = points[index - 1]!;
    const right = points[index]!;
    if (right.time === left.time || sec >= right.time) continue;
    return (
      left.value +
      ((sec - left.time) * (right.value - left.value)) /
        (right.time - left.time)
    );
  }
  return points[points.length - 1]!.value;
}

function edgeGain(curve: FadeCurve | undefined, x: number): number {
  switch (curve) {
    case "equal_power":
      return Math.sin((Math.PI * x) / 2);
    case "s":
      return (1 - Math.cos(Math.PI * x)) / 2;
    default:
      return x;
  }
}

const unit = (x: number) => Math.min(1, Math.max(0, x));

/** The clip's edge fades at `sec`: the two ramps `afade` renders, in and out. */
export function fadeGainAt(clip: ClipFade, sec: number): number {
  const [fadeIn, fadeOut] = clipFadesSec(clip);
  return (
    (fadeIn > 0
      ? edgeGain(clip.fadeInCurve, unit((sec - clip.timelineStartSec) / fadeIn))
      : 1) *
    (fadeOut > 0
      ? edgeGain(clip.fadeOutCurve, unit((clip.timelineEndSec - sec) / fadeOut))
      : 1)
  );
}

/** One track's gain at `sec`: the envelope times the clip's edge fade (fades ride the envelope). */
export function effectiveGainAt(
  points: readonly VolumePoint[],
  clip: ClipFade,
  sec: number,
): number {
  return (
    envelopeGainAt(points, sec) *
    fadeGainAt(clip, sec) *
    clipMuteGainAt(clip, sec) *
    clipAutomaticGainAt(clip, sec) *
    (clip.gainLinear ?? 1)
  );
}

/** A step in the envelope holds its old level to this long before it jumps. */
const STEP_HOLD_SEC = 1e-6;

/** Inside a fade the product of two lines is a curve; a ramp every step follows it. */
const FADE_STEP_SEC = 0.01;

/**
 * The times in `(fromSec, toSec)` where the effective gain changes slope or steps, so linear ramps
 * between them (and the two ends) follow it exactly.
 */
export function gainBreakpoints(
  points: readonly VolumePoint[],
  clip: ClipFade,
  fromSec: number,
  toSec: number,
): number[] {
  const [fadeIn, fadeOut] = clipFadesSec(clip);
  const times = [clip.timelineStartSec + fadeIn, clip.timelineEndSec - fadeOut];
  if (
    points.length > 16 &&
    Number.isFinite(fromSec) &&
    Number.isFinite(toSec) &&
    isSortedPoints(points)
  ) {
    let i = firstPointAfter(points, fromSec);
    const limit = toSec + STEP_HOLD_SEC;
    for (; i < points.length && points[i]!.time <= limit; i += 1) {
      const point = points[i]!;
      if (point.time > fromSec && point.time < toSec) times.push(point.time);
      if (points[i + 1]?.time === point.time) {
        const hold = point.time - STEP_HOLD_SEC;
        if (hold > fromSec && hold < toSec) times.push(hold);
      }
    }
  } else {
    for (let i = 0; i < points.length; i += 1) {
      const point = points[i]!;
      if (point.time > fromSec && point.time < toSec) times.push(point.time);
      if (points[i + 1]?.time === point.time) {
        const hold = point.time - STEP_HOLD_SEC;
        if (hold > fromSec && hold < toSec) times.push(hold);
      }
    }
  }
  const curved = (curve: FadeCurve | undefined) =>
    curve !== undefined && curve !== "linear";
  const edgeStep = (fadeSec: number, curve: FadeCurve | undefined) =>
    curved(curve) ? Math.min(FADE_STEP_SEC, fadeSec / 8) : FADE_STEP_SEC;
  const ramps: (readonly [number, number, number?])[] = [
    [
      clip.timelineStartSec,
      clip.timelineStartSec + fadeIn,
      edgeStep(fadeIn, clip.fadeInCurve),
    ],
    [
      clip.timelineEndSec - fadeOut,
      clip.timelineEndSec,
      edgeStep(fadeOut, clip.fadeOutCurve),
    ],
  ];
  for (const span of clip.mute ?? []) {
    const edges = [
      span.start,
      span.start + span.fadeOutSec,
      span.end - span.fadeInSec,
      span.end,
    ].map((at) => timelineSecOf(clip, at));
    times.push(
      ...edges,
      edges[0]! - STEP_HOLD_SEC,
      edges[3]! - STEP_HOLD_SEC,
      edges[3]! + STEP_HOLD_SEC,
    );
    ramps.push([edges[0]!, edges[1]!], [edges[2]!, edges[3]!]);
  }
  for (const span of clip.automaticMute ?? []) {
    const edges = [
      span.start,
      span.start + span.fadeOutSec,
      span.end - span.fadeInSec,
      span.end,
    ].map((at) => timelineSecOf(clip, at));
    times.push(
      ...edges,
      edges[0]! - STEP_HOLD_SEC,
      edges[3]! - STEP_HOLD_SEC,
      edges[3]! + STEP_HOLD_SEC,
    );
    ramps.push([edges[0]!, edges[1]!], [edges[2]!, edges[3]!]);
  }
  for (const [from, to, step = FADE_STEP_SEC] of ramps)
    for (let at = from + step; at < to; at += step) times.push(at);
  if (
    fadeIn > 0 &&
    fadeOut > 0 &&
    !curved(clip.fadeInCurve) &&
    !curved(clip.fadeOutCurve)
  )
    times.push(
      (fadeIn * clip.timelineEndSec + fadeOut * clip.timelineStartSec) /
        (fadeIn + fadeOut),
    );
  return times
    .filter((time) => time > fromSec && time < toSec)
    .sort((a, b) => a - b);
}
