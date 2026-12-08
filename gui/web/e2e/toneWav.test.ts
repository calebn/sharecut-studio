import { describe, expect, it } from "vitest";
import {
  TONE_SAMPLE_RATE,
  toneStepAt,
  toneStepCount,
  toneStepForHz,
  toneStepHz,
  toneWav,
} from "./toneWav";

function samples(buf: Buffer): Int16Array {
  const out = new Int16Array((buf.length - 44) / 2);
  for (let i = 0; i < out.length; i += 1) out[i] = buf.readInt16LE(44 + i * 2);
  return out;
}

function crossingsHz(pcm: Int16Array, from: number, to: number): number {
  let crossings = 0;
  for (let i = from + 1; i < to; i += 1)
    if (pcm[i - 1]! < 0 !== pcm[i]! < 0) crossings += 1;
  return crossings / 2 / ((to - from) / TONE_SAMPLE_RATE);
}

describe("tone fixture", () => {
  it("writes a mono 16-bit WAV of the requested length", () => {
    const buf = toneWav(3);
    expect(buf.toString("ascii", 0, 4)).toBe("RIFF");
    expect(buf.toString("ascii", 8, 12)).toBe("WAVE");
    expect(buf.readUInt16LE(22)).toBe(1);
    expect(buf.readUInt32LE(24)).toBe(TONE_SAMPLE_RATE);
    expect(buf.readUInt32LE(40)).toBe(3 * TONE_SAMPLE_RATE * 2);
    expect(buf.length).toBe(44 + 3 * TONE_SAMPLE_RATE * 2);
  });

  it("maps steps to ascending distinct frequencies and back", () => {
    for (let step = 0; step < 10; step += 1) {
      expect(toneStepForHz(toneStepHz(step), 10)).toBe(step);
      if (step > 0)
        expect(toneStepHz(step)).toBeGreaterThan(toneStepHz(step - 1));
    }
    expect(toneStepForHz(toneStepHz(3) + 100, 10)).toBeNull();
    expect(toneStepForHz(toneStepHz(10), 10)).toBeNull();
    expect(toneStepForHz(100, 10)).toBeNull();
  });

  it("maps media time to the step that sounds there", () => {
    expect(toneStepAt(0)).toBe(0);
    expect(toneStepAt(0.99)).toBe(0);
    expect(toneStepAt(1)).toBe(1);
    expect(toneStepAt(6.5)).toBe(6);
    expect(toneStepAt(-1)).toBe(0);
    expect(toneStepCount(10)).toBe(10);
  });

  it("plays each second at its step frequency", () => {
    const pcm = samples(toneWav(4));
    for (let step = 0; step < 4; step += 1) {
      const from = step * TONE_SAMPLE_RATE + 2000;
      const to = (step + 1) * TONE_SAMPLE_RATE - 2000;
      expect(
        Math.abs(crossingsHz(pcm, from, to) - toneStepHz(step)),
      ).toBeLessThan(15);
    }
  });

  it("honors amplitude", () => {
    const peak = Math.max(
      ...Array.from(samples(toneWav(1, TONE_SAMPLE_RATE, 0.25))),
    );
    expect(peak).toBeGreaterThan(0.24 * 32767);
    expect(peak).toBeLessThanOrEqual(0.25 * 32767 + 1);
  });
});
