import { describe, expect, it } from "vitest";
import {
  frameRms,
  frameStep,
  goertzelPower,
  isAscending,
  isDescending,
  loudestRms,
  stepRuns,
} from "./toneAnalysis";
import { toneStepHz } from "./toneWav";

const SR = 48000;
const STEPS = 10;

function sine(hz: number, amp = 0.5, n = 2048): Float32Array {
  const out = new Float32Array(n);
  for (let i = 0; i < n; i += 1)
    out[i] = Math.sin((2 * Math.PI * hz * i) / SR) * amp;
  return out;
}

describe("tone analysis", () => {
  it("measures rms", () => {
    expect(frameRms(new Float32Array(0))).toBe(0);
    expect(frameRms(sine(1000, 0.5))).toBeCloseTo(0.5 / Math.SQRT2, 2);
  });

  it("finds power at the tone frequency only", () => {
    const frame = sine(toneStepHz(4));
    expect(goertzelPower(frame, SR, toneStepHz(4))).toBeGreaterThan(
      20 * goertzelPower(frame, SR, toneStepHz(6)),
    );
  });

  it("names the step of every frequency", () => {
    for (let step = 0; step < STEPS; step += 1)
      expect(frameStep(sine(toneStepHz(step)), SR, STEPS)).toBe(step);
  });

  it("ignores quiet, silent and mixed frames", () => {
    expect(frameStep(sine(toneStepHz(2), 0.01), SR, STEPS)).toBeNull();
    expect(frameStep(new Float32Array(2048), SR, STEPS)).toBeNull();
    const a = sine(toneStepHz(2));
    const b = sine(toneStepHz(7));
    const mixed = a.map((v, i) => v + b[i]!);
    expect(frameStep(mixed, SR, STEPS)).toBeNull();
  });

  it("collapses frames into runs in time order", () => {
    const frames = [2, 2, 3, 3, 3, 4].map((s) => sine(toneStepHz(s)));
    frames.splice(2, 0, new Float32Array(2048));
    expect(stepRuns(frames, SR, STEPS)).toEqual([2, 3, 4]);
  });

  it("tells ascending from descending", () => {
    expect(isAscending([2, 3, 4])).toBe(true);
    expect(isAscending([4, 3])).toBe(false);
    expect(isDescending([6, 5, 3])).toBe(true);
    expect(isDescending([5, 6])).toBe(false);
    expect(isAscending([])).toBe(true);
  });

  it("reports the loudest frame", () => {
    expect(loudestRms([sine(900, 0.1), sine(900, 0.8)])).toBeGreaterThan(0.5);
    expect(loudestRms([sine(900, 0.8), sine(900, 0.1)])).toBeGreaterThan(0.5);
    expect(
      loudestRms([sine(900, 0.8), sine(900, 0.1), sine(900, 0.4)]),
    ).toBeGreaterThan(0.5);
    expect(loudestRms([])).toBe(0);
  });
});
