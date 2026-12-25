import { describe, expect, it } from "vitest";
import { fileTimeAt } from "./cameraTimeline";
import { overlayClipCrop, overlayClipOf } from "./overlayClips";

const FILE = {
  quick_fp: "fp-city",
  width: 1920,
  height: 1080,
  duration_sec: 8,
};
const clip = (sourceStartSec: number, framing = {}) =>
  overlayClipOf(FILE, { startSec: 10, endSec: 15, sourceStartSec, framing });

describe("overlayClipOf", () => {
  it("plays the clip from its start moment, only while the overlay is up", () => {
    const { timeline } = clip(2);
    expect(fileTimeAt(timeline, 9.9)).toBeNull();
    expect(fileTimeAt(timeline, 10)).toEqual({
      quickFp: "fp-city",
      sec: 2,
      rate: 1,
    });
    expect(fileTimeAt(timeline, 13.5)?.sec).toBeCloseTo(5.5);
  });

  it("holds the last frame once the file runs out", () => {
    const { timeline } = clip(6);
    expect(fileTimeAt(timeline, 11)).toMatchObject({ sec: 7, rate: 1 });
    const held = fileTimeAt(timeline, 14);
    expect(held?.rate).toBe(0);
    expect(held?.sec).toBeCloseTo(7.99);
    // Also where it starts past the end of a file that got shorter.
    expect(fileTimeAt(clip(30).timeline, 12)).toMatchObject({ rate: 0 });
  });
});

describe("overlayClipCrop", () => {
  const upright = { width: 1080, height: 1920 };

  it("fills the frame from the middle", () => {
    const { sourceUv } = overlayClipCrop(clip(0), "9:16", upright);
    expect(sourceUv.v1 - sourceUv.v0).toBeCloseTo(1);
    expect(sourceUv.u1 - sourceUv.u0).toBeCloseTo((9 / 16) ** 2);
    expect(sourceUv.u0 + sourceUv.u1).toBeCloseTo(1);
  });

  it("follows the overlay's own crop for this shape only", () => {
    const own = clip(0, {
      "9:16": { aspect: "9:16", cx: 0, cy: 0.5, zoom: 2 },
    });
    const { framing, sourceUv } = overlayClipCrop(own, "9:16", upright);
    expect(framing).toEqual({ cx: 0, cy: 0.5, zoom: 2 });
    expect([sourceUv.u0, sourceUv.v0]).toEqual([0, 0.25]);
    const wide = overlayClipCrop(own, "16:9", { width: 1920, height: 1080 });
    expect(wide.sourceUv).toEqual({ u0: 0, v0: 0, u1: 1, v1: 1 });
  });

  it("borrows the 9:16 crop in 4:5, as an export does", () => {
    const own = clip(0, {
      "1:1": { aspect: "1:1", cx: 0.8, cy: 0.5, zoom: 1 },
      "9:16": { aspect: "9:16", cx: 0, cy: 0.5, zoom: 2 },
    });
    const portrait = { width: 1080, height: 1350 };
    expect(overlayClipCrop(own, "4:5", portrait).framing).toEqual({
      cx: 0,
      cy: 0.5,
      zoom: 2,
    });
  });
});
