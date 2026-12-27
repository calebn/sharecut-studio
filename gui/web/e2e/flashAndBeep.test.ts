import { describe, expect, it } from "vitest";
import { flashLagsMs, inShow, onsets } from "./flashAndBeep";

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
