import { describe, expect, it } from "vitest";
import {
  flashLagsMs,
  inShow,
  median,
  onsets,
  playedAt,
  shareWithin,
} from "./flashAndBeep";

describe("onsets", () => {
  it("finds where each beep starts, and not its waves or a quiet room", () => {
    const rate = 1000;
    const samples = Array.from({ length: 5000 }, (_, i) => {
      const inBeep = [600, 1900, 3000].some((at) => i >= at && i < at + 120);
      return inBeep ? 900 * Math.cos(i) : 5 * Math.sin(i);
    });
    const found = onsets(samples, rate, 0.4);
    expect(found).toHaveLength(3);
    [0.6, 1.9, 3].forEach((at, n) => {
      expect(Math.abs((found[n] ?? 0) - at)).toBeLessThan(0.004);
    });
  });

  it("leaves out one that may have begun before the start", () => {
    const flashes = Uint8Array.from({ length: 300 }, (_, i) =>
      i < 10 || (i >= 200 && i < 210) ? 255 : 0,
    );
    expect(onsets(flashes, 100, 0.4)).toEqual([2]);
  });
});

describe("inShow and flashLagsMs", () => {
  it("put a file's moments in the show and compare them with the sound", () => {
    const shown = { start: 10, end: 16, fileSec: 2, rate: 1 };
    const flashes = inShow([1, 2.1, 3, 5.02, 7.9, 9], shown, 0.25);
    expect(flashes).toEqual([11, 13.02]);
    expect(inShow([1], { ...shown, rate: 0 })).toEqual([]);
    expect(flashLagsMs(flashes, [11.03, 13, 14])).toEqual([-30, 20]);
    expect(flashLagsMs([1], [])).toEqual([Number.POSITIVE_INFINITY]);
  });
});

describe("playedAt", () => {
  const pieces = (at: (n: number) => number) =>
    Array.from({ length: 60 }, (_, n) => ({ at: at(n), length: 0.06 }));

  it("counts the lead-in that a decoder leaves out", () => {
    const found = playedAt(
      [1, 2],
      pieces((n) => 0.08 + n * 0.06),
    );
    expect(found[0]).toBeCloseTo(1.08);
    expect(found[1]).toBeCloseTo(2.08);
  });

  it("counts sound that was lost, and not how unevenly the browser stamps", () => {
    const stamped = pieces(
      (n) => n * 0.06 + (n >= 25 ? 0.12 : 0) + ((n * 7) % 3) * 0.004,
    );
    const [before, after] = playedAt([0.9, 2.4], stamped);
    expect(Math.abs((before ?? 0) - 0.904)).toBeLessThan(0.001);
    expect(Math.abs((after ?? 0) - 2.524)).toBeLessThan(0.001);
  });
});

describe("median", () => {
  it("is the middle one, or between the two in the middle", () => {
    expect(median([9, -40, 3])).toBe(3);
    expect(median([1, 4, 2, 90])).toBe(3);
    expect(median([])).toBeNaN();
  });
});

describe("shareWithin", () => {
  it("counts those between two limits, and none of nothing", () => {
    expect(shareWithin([-41, -40, 0, 100], -40, 100)).toBe(0.75);
    expect(shareWithin([], -40, 100)).toBeNaN();
  });
});
