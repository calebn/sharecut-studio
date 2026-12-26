import { describe, expect, it } from "vitest";
import { cutShow } from "../test/cutFixtures";
import { followedSec, followedSpan } from "./followedTimes";

const WHOLE = cutShow([[0, 900]]);
const CUT_30_TO_60 = cutShow([
  [0, 30],
  [60, 900],
]);
const INTRO_OF_20 = cutShow([[0, 900]], { from: 20 });

describe("followedSec", () => {
  it("keeps a moment on its words over a cut, its Undo and an intro", () => {
    expect(followedSec(WHOLE, CUT_30_TO_60, 120)).toBe(90);
    expect(followedSec(CUT_30_TO_60, WHOLE, 90)).toBe(120);
    expect(followedSec(WHOLE, INTRO_OF_20, 0)).toBeCloseTo(20, 9);
    expect(followedSec(WHOLE, CUT_30_TO_60, 0)).toBe(0);
    expect(followedSec(WHOLE, CUT_30_TO_60, 12.3)).toBe(12.3);
    expect(followedSec(null, WHOLE, 12.3)).toBe(12.3);
  });

  it("puts a moment that was cut where the show goes on", () => {
    expect(followedSec(WHOLE, CUT_30_TO_60, 45)).toBe(30);
  });
});

describe("followedSpan", () => {
  it.each([
    ["later than the cut", { start: 120, end: 126 }, { start: 90, end: 96 }],
    ["before the cut", { start: 10, end: 16 }, { start: 10, end: 16 }],
    ["around the cut", { start: 20, end: 70 }, { start: 20, end: 40 }],
    ["up to the cut", { start: 24, end: 30 }, { start: 24, end: 30 }],
    ["from the end of the cut", { start: 60, end: 66 }, { start: 30, end: 36 }],
    ["into the cut", { start: 26, end: 34 }, { start: 26, end: 30 }],
    ["out of the cut", { start: 55, end: 64 }, { start: 30, end: 34 }],
  ])("moves a stretch %s as the host moves an overlay", (_name, span, now) => {
    const moved = followedSpan(WHOLE, CUT_30_TO_60, span);
    expect(moved?.start).toBeCloseTo(now.start, 8);
    expect(moved?.end).toBeCloseTo(now.end, 8);
  });

  it("has nothing left of a stretch that was cut", () => {
    expect(
      followedSpan(WHOLE, CUT_30_TO_60, { start: 32, end: 40 }),
    ).toBeNull();
    expect(
      followedSpan(WHOLE, CUT_30_TO_60, { start: 30, end: 60 }),
    ).toBeNull();
  });
});
