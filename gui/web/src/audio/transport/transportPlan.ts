import {
  dbToLinear,
  trackIsAudible,
  trackOutputGainDb,
} from "../../utils/audio";
import { effectiveGainAt, gainBreakpoints } from "../gainCurve";
import type { ClipEnvelope } from "../proxyMath";

export interface TransportTrackGainInput {
  id: string;
  gain_db: number;
  fader_db?: number;
  muted: boolean;
}

export function secToFrame(sec: number, sampleRate: number): number {
  return sec * sampleRate;
}

export function frameToSec(frame: number, sampleRate: number): number {
  return frame / sampleRate;
}

export function compileEnvelope(
  clip: ClipEnvelope,
  fromSec: number,
  toSec: number,
  sampleRate: number,
): Float64Array {
  const times = [
    fromSec,
    ...gainBreakpoints(clip.volume, clip, fromSec, toSec),
    toSec,
  ];
  const env = new Float64Array(times.length * 2);
  times.forEach((sec, i) => {
    env[2 * i] = secToFrame(sec, sampleRate);
    env[2 * i + 1] = effectiveGainAt(clip.volume, clip, sec);
  });
  return env;
}

export function resolveTrackGains(
  tracks: readonly TransportTrackGainInput[],
  viewerMute: Record<string, boolean>,
  soloTracks: Record<string, boolean>,
): number[] {
  return tracks.map((t) =>
    trackIsAudible(t.id, t.muted, viewerMute, soloTracks)
      ? dbToLinear(trackOutputGainDb(t))
      : 0,
  );
}
