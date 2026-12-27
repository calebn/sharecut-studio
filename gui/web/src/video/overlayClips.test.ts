import { describe, expect, it } from "vitest";
import { fileTimeAt } from "./cameraTimeline";
import { overlayClipFit, overlayClipOf } from "./overlayClips";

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

describe("overlayClipFit", () => {
  const upright = { width: 1080, height: 1920 };

  it("fills the frame from the middle", () => {
    const { fit, sourceUv: uv } = overlayClipFit(clip(0), "9:16", upright);
    expect(fit).toBe("cover");
    expect(uv?.u0).toBeCloseTo(0.5 - (9 / 16) ** 2 / 2);
    expect(uv).toMatchObject({ v0: 0, v1: 1 });
  });

  it("fits all of the picture in for the shapes that show it whole", () => {
    const own = clip(0, {
      "9:16": { aspect: "9:16", cx: 0, cy: 0.5, zoom: 2, whole: true },
    });
    expect(overlayClipFit(own, "9:16", upright)).toEqual({ fit: "contain" });
    expect(overlayClipFit(own, "4:5", { width: 1080, height: 1350 }).fit).toBe(
      "contain",
    );
    expect(overlayClipFit(own, "1:1", upright).fit).toBe("cover");
  });

  it("follows the overlay's own crop for this shape only", () => {
    const own = clip(0, {
      "9:16": { aspect: "9:16", cx: 0, cy: 0.5, zoom: 2 },
    });
    const { framing, sourceUv } = overlayClipFit(own, "9:16", upright);
    expect(framing).toEqual({ cx: 0, cy: 0.5, zoom: 2 });
    expect(sourceUv).toMatchObject({ u0: 0, v0: 0.25 });
    const wide = overlayClipFit(own, "16:9", { width: 1920, height: 1080 });
    expect(wide.sourceUv).toEqual({ u0: 0, v0: 0, u1: 1, v1: 1 });
  });

  it("borrows the 9:16 crop in 4:5, as an export does", () => {
    const own = clip(0, {
      "1:1": { aspect: "1:1", cx: 0.8, cy: 0.5, zoom: 1 },
      "9:16": { aspect: "9:16", cx: 0, cy: 0.5, zoom: 2 },
    });
    const portrait = { width: 1080, height: 1350 };
    expect(overlayClipFit(own, "4:5", portrait).framing).toEqual({
      cx: 0,
      cy: 0.5,
      zoom: 2,
    });
  });
});
