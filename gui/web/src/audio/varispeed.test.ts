import { describe, expect, it } from "vitest";
import { resampleSpan } from "./varispeed";

const RATE = 48000;

function sine(hz: number, frames: number): Float32Array {
  const out = new Float32Array(frames);
  for (let i = 0; i < frames; i++)
    out[i] = Math.sin((2 * Math.PI * hz * i) / RATE);
  return out;
}

describe("resampleSpan (#5589)", () => {
  it("reads whole frames back unchanged", () => {
    const input = sine(997, 256);
    const out = resampleSpan([input], 20, 1, 200)[0] as Float32Array;
    for (let i = 0; i < out.length; i++)
      expect(out[i]).toBeCloseTo(input[20 + i] as number, 6);
  });

  it.each([1000, 4000, 12000, 16000])(
    "plays a %i Hz tone at a drifting rate with the band-limited value",
    (hz) => {
      const input = sine(hz, 4800);
      const scale = 1 + 800e-6;
      const step = 1 / scale;
      const pos0 = 100.37;
      const out = resampleSpan([input], pos0, step, 4000)[0] as Float32Array;
      let worst = 0;
      for (let i = 0; i < out.length; i++) {
        const pos = pos0 + i * step;
        const want = Math.sin((2 * Math.PI * hz * pos) / RATE);
        worst = Math.max(worst, Math.abs((out[i] as number) - want));
      }
      // Within -75 dB of the exact tone in the chunk's interior.
      expect(worst).toBeLessThan(2e-4);
    },
  );

  it("reads every channel at the same positions", () => {
    const left = sine(1000, 512);
    const right = sine(3000, 512);
    const [l, r] = resampleSpan([left, right], 50.5, 0.999, 300);
    const [lAlone] = resampleSpan([left], 50.5, 0.999, 300);
    const [rAlone] = resampleSpan([right], 50.5, 0.999, 300);
    expect(l).toEqual(lAlone);
    expect(r).toEqual(rAlone);
  });

  it("keeps unity gain on a constant signal at every phase", () => {
    const input = new Float32Array(96).fill(0.5);
    const out = resampleSpan([input], 20.123, 0.999, 40)[0] as Float32Array;
    for (const v of out) expect(v).toBeCloseTo(0.5, 6);
  });

  it("reads silence beyond either end", () => {
    const input = new Float32Array(32).fill(1);
    const out = resampleSpan([input], -40, 1, 4)[0] as Float32Array;
    expect([...out]).toEqual([0, 0, 0, 0]);
  });
});
