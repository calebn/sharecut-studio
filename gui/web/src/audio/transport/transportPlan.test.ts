import { describe, expect, it } from "vitest";
import { dbToLinear } from "../../utils/audio";
import { effectiveGainAt, gainBreakpoints } from "../gainCurve";
import type { ClipEnvelope } from "../proxyMath";
import {
  compileEnvelope,
  frameToSec,
  resolveTrackGains,
  secToFrame,
} from "./transportPlan";

const SR = 48000;

function clipOf(over: Partial<ClipEnvelope> = {}): ClipEnvelope {
  return {
    volume: [],
    timelineStartSec: 0,
    timelineEndSec: 4,
    sourceStartSec: 0,
    mute: [],
    automaticMute: [],
    fadeInSec: 0,
    fadeOutSec: 0,
    fadeInCurve: "linear",
    fadeOutCurve: "linear",
    gainLinear: 1,
    ...over,
  };
}

function lerpEnv(env: Float64Array, frame: number): number {
  const n = env.length / 2;
  if (frame <= env[0]!) return env[1]!;
  for (let i = 1; i < n; i++) {
    const f1 = env[2 * i]!;
    if (frame < f1) {
      const f0 = env[2 * i - 2]!;
      const g0 = env[2 * i - 1]!;
      const g1 = env[2 * i + 1]!;
      return f1 === f0 ? g1 : g0 + ((frame - f0) * (g1 - g0)) / (f1 - f0);
    }
  }
  return env[2 * n - 1]!;
}

describe("transportPlan", () => {
  it("compileEnvelope includes both ends and matches effectiveGainAt at every breakpoint", () => {
    const clip = clipOf({
      volume: [
        { time: 0.5, value: 1 },
        { time: 1.5, value: 0.5 },
        { time: 1.5, value: 0.25 },
      ],
      mute: [
        { start: 2, end: 2.5, fadeOutSec: 0.005, fadeInSec: 0.005, gain: 0 },
      ],
      fadeInSec: 0.3,
      fadeOutSec: 0.4,
      gainLinear: 0.9,
    });
    const env = compileEnvelope(clip, 0.1, 3.9, SR);
    const times = [0.1, ...gainBreakpoints(clip.volume, clip, 0.1, 3.9), 3.9];
    expect(env).toBeInstanceOf(Float64Array);
    expect(env.length).toBe(times.length * 2);
    expect(env[0]).toBe(0.1 * SR);
    expect(env[env.length - 2]).toBe(3.9 * SR);
    times.forEach((t, i) => {
      expect(env[2 * i]).toBe(t * SR);
      expect(env[2 * i + 1]).toBe(effectiveGainAt(clip.volume, clip, t));
    });
    for (let i = 1; i < times.length; i++)
      expect(env[2 * i]!).toBeGreaterThanOrEqual(env[2 * i - 2]!);
  });

  it("compileEnvelope lerp stays within the gainBreakpoints tolerance between points", () => {
    const clip = clipOf({
      fadeInSec: 1,
      fadeOutSec: 0.5,
      fadeInCurve: "s",
      fadeOutCurve: "equal_power",
    });
    const env = compileEnvelope(clip, 0, 4, SR);
    let worst = 0;
    for (let ms = 0; ms <= 4000; ms++) {
      const sec = ms / 1000;
      const err = Math.abs(
        lerpEnv(env, sec * SR) - effectiveGainAt(clip.volume, clip, sec),
      );
      worst = Math.max(worst, err);
    }
    expect(worst).toBeLessThan(1e-3);
  });

  it("resolveTrackGains: saved mute, viewer mute, solo implies mute, fader plus staging dB", () => {
    const tracks = [
      { id: "a", gain_db: 0, muted: true },
      { id: "b", gain_db: 0, muted: false },
      { id: "c", gain_db: 2, fader_db: -6, muted: false },
      { id: "d", gain_db: 0, muted: false },
    ];
    expect(resolveTrackGains(tracks, { b: true }, {})).toEqual([
      0,
      0,
      dbToLinear(-4),
      1,
    ]);
    expect(resolveTrackGains(tracks, {}, { c: true })).toEqual([
      0,
      0,
      dbToLinear(-4),
      0,
    ]);
    expect(resolveTrackGains(tracks, {}, { a: true })).toEqual([0, 0, 0, 0]);
  });

  it("secToFrame and frameToSec round-trip without rounding", () => {
    expect(secToFrame(1.2345, 44100)).toBe(1.2345 * 44100);
    expect(Number.isInteger(secToFrame(1.2345, 44100))).toBe(false);
    expect(frameToSec(48000.5, SR)).toBe(48000.5 / SR);
    for (const sec of [0, 0.001, 1 / 3, 12.3456789, 3600.25]) {
      expect(frameToSec(secToFrame(sec, SR), SR)).toBeCloseTo(sec, 12);
    }
  });
});
