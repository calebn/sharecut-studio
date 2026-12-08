import { describe, expect, it } from "vitest";
import { revealOffset, scriptRevealMargin } from "./linkedReveal";
import { revealTargetPx } from "./timelineFollow";

const base = {
  viewStart: 2000,
  viewSize: 1000,
  contentSize: 10000,
  inset: 50,
};

const offset = (spanStart: number, spanEnd: number, over = {}) =>
  revealOffset({ ...base, spanStart, spanEnd, ...over });

describe("revealOffset", () => {
  it("does nothing when the content fits the view", () => {
    expect(offset(100, 200, { contentSize: 900, viewStart: 0 })).toBeNull();
    expect(offset(100, 200, { contentSize: 1000, viewStart: 0 })).toBeNull();
  });

  it("stays put when the span is inside the margins", () => {
    expect(offset(2200, 2400)).toBeNull();
    expect(offset(2050, 2950)).toBeNull();
  });

  it("nudges forward when the start is in and the end is cut but fits", () => {
    expect(offset(2800, 3100)).toBe(2150);
    expect(offset(2060, 2955)).toBe(2005);
  });

  it("stays put when the start is in and the span does not fit", () => {
    expect(offset(2100, 3500)).toBeNull();
  });

  it("brings a span that starts before the margin back to its own margin", () => {
    expect(offset(1800, 2300)).toBe(1750);
    expect(offset(1200, 1300)).toBe(1150);
  });

  it("slides a near span in from the right so its end lands on the margin", () => {
    expect(offset(3100, 3400)).toBe(2450);
  });

  it("starts a near span that is too long at its own margin", () => {
    expect(offset(3100, 4500)).toBe(3050);
  });

  it("centres a far span that fits", () => {
    expect(offset(7000, 7400)).toBe(6700);
    expect(offset(100, 400)).toBe(0);
  });

  it("starts a far span that is too long at the margin", () => {
    expect(offset(7000, 9000)).toBe(6950);
  });

  it("clamps at both ends of the content", () => {
    expect(offset(100, 200)).toBe(0);
    expect(offset(9800, 9900)).toBe(9000);
    expect(offset(9990, 9995)).toBe(9000);
  });

  it("ignores a move inside the scroll epsilon", () => {
    expect(offset(2049.8, 2300)).toBeNull();
    expect(offset(2049.9, 2300)).toBeNull();
  });

  it("centres a zero-width far span exactly like the play-start reveal", () => {
    const zoomPxPerSec = 10;
    const viewportPx = 1000;
    const canvasWidthPx = 10000;
    for (const playheadSec of [5, 700, 995]) {
      const px = playheadSec * zoomPxPerSec;
      const expected = revealTargetPx({
        playheadSec,
        zoomPxPerSec,
        viewportPx,
        canvasWidthPx,
      });
      expect(
        revealOffset({
          viewStart: 3000,
          viewSize: viewportPx,
          contentSize: canvasWidthPx,
          spanStart: px,
          spanEnd: px,
          inset: 80,
        }),
      ).toBe(expected);
    }
  });

  it("slides a zero-width near span in from the right", () => {
    expect(offset(3200, 3200)).toBe(2250);
  });

  it.each([
    [80, 2030, 2050],
    [80, 2020, 2060],
    [60, 2020, 2040],
    [60, 2015, 2045],
  ])(
    "keeps a visible span in a %s px view where it is",
    (viewSize, start, end) => {
      expect(offset(start, end, { viewSize })).toBeNull();
    },
  );

  it("centres an offscreen span in a tiny view", () => {
    expect(offset(2500, 2510, { viewSize: 80 })).toBe(2465);
  });
});

describe("scriptRevealMargin", () => {
  it.each([
    [0, 48],
    [100, 48],
    [320, 48],
    [400, 60],
    [600, 90],
    [800, 120],
    [1000, 120],
    [4000, 120],
  ])("is %s px of view height -> %s px", (height, expected) => {
    expect(scriptRevealMargin(height)).toBeCloseTo(expected, 9);
  });
});
