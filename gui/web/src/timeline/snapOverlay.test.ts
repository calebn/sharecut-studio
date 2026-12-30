import { describe, expect, it } from "vitest";
import {
  magnetSec,
  magnetSecWithExtras,
  snapActive,
  uniqueTicks,
} from "./snapOverlay";

function linearMagnetSec(
  proposedSec: number,
  ticks: readonly number[],
  zoomPxPerSec: number,
  maxPx = 8,
): number {
  if (ticks.length === 0 || !(zoomPxPerSec > 0)) {
    return proposedSec;
  }
  const maxSec = maxPx / zoomPxPerSec;
  let best = proposedSec;
  let bestD = maxSec;
  for (const t of ticks) {
    const d = Math.abs(t - proposedSec);
    if (d <= bestD) {
      bestD = d;
      best = t;
    }
  }
  return best;
}

describe("uniqueTicks", () => {
  it("merges ticks within 1 µs, like the server", () => {
    expect(uniqueTicks([1.01002, 1.0100204, 0.5])).toEqual([0.5, 1.01002]);
  });

  it("keeps ticks 20 µs apart distinct for near-sample zoom", () => {
    expect(uniqueTicks([1.01002, 1.01])).toEqual([1.01, 1.01002]);
  });
});

describe("magnetSec", () => {
  it("snaps to a tick within the pixel radius at deep zoom", () => {
    // 10 µs is 0.12 px at 12,000 px/s: inside the 8 px magnet.
    expect(magnetSec(1.00001, [1], 12000)).toBe(1);
    // 1 ms is 12 px away: no snap.
    expect(magnetSec(1.001, [1], 12000)).toBe(1.001);
  });

  it("handles empty, out-of-range, invalid zoom, exact boundary, and equidistant ties like linear scan", () => {
    expect(magnetSec(5, [], 100)).toBe(5);
    expect(magnetSec(5, [5], 0)).toBe(5);
    expect(magnetSec(5, [5], 100, -1)).toBe(5);
    // Exact boundary: 0.5 s = 8 px at 16 px/s (exact in IEEE-754), vs 1.08 where float subtraction exceeds 0.08.
    expect(magnetSec(1.5, [1], 16)).toBe(1);
    expect(magnetSec(0.5, [1], 16)).toBe(1);
    expect(magnetSec(1.08, [1], 100)).toBe(linearMagnetSec(1.08, [1], 100));
    // Equidistant tie: larger tick wins (left-to-right scan uses <=).
    expect(magnetSec(2, [1, 3], 4)).toBe(3);
    expect(magnetSec(2, [1, 1, 3], 4)).toBe(3);
  });

  it("matches linear scan across 500 sorted ticks and 1,000 queries", () => {
    let seed = 0x12345678;
    const next = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x1_0000_0000;
    };
    const ticks = uniqueTicks(Array.from({ length: 500 }, () => next() * 300));
    for (let i = 0; i < 1000; i++) {
      const q = next() * 320 - 10;
      const zoom = 10 + next() * 200;
      expect(magnetSec(q, ticks, zoom)).toBe(linearMagnetSec(q, ticks, zoom));
    }
  });
});

describe("magnetSecWithExtras", () => {
  it("matches uniqueTicks + magnetSec across ties and exact base-tick hits", () => {
    const base = uniqueTicks([1, 2, 3, 10]);
    // Exact match on base tick must NOT be overwritten by a nearby extra tick.
    expect(magnetSecWithExtras(1, base, 100, 1.05)).toBe(1);
    // Equidistant tie favors the larger tick, whether in base or extras.
    expect(magnetSecWithExtras(2, uniqueTicks([1]), 4, 3)).toBe(3);
    expect(magnetSecWithExtras(2, uniqueTicks([3]), 4, 1)).toBe(3);
    // Randomized parity against uniqueTicks([playhead, ...base, ...extras]).
    let seed = 0xdeadbeef;
    const next = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x1_0000_0000;
    };
    for (let i = 0; i < 200; i++) {
      const q = next() * 50;
      const playhead = next() * 50;
      const extras = [next() * 50, next() * 50];
      const merged = uniqueTicks([...base, playhead, ...extras]);
      expect(magnetSecWithExtras(q, base, 20, playhead, extras)).toBe(
        linearMagnetSec(q, merged, 20),
      );
    }
  });
});

describe("snapActive", () => {
  it.each([
    [true, false, true],
    [true, true, false],
    [false, false, false],
    [false, true, true],
  ])("snap %s with Alt %s snaps: %s", (enabled, alt, expected) => {
    expect(snapActive(enabled, alt)).toBe(expected);
  });
});
