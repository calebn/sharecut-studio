import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { CropReframeAspect } from "../api";
import { programCamera, programView } from "../test/programFixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import type { ProgramFramingView } from "../types/project.generated";
import {
  cameraCropFor,
  cameraFramingScopeKey,
  clampFramingDraft,
  clampNormalizedFrameBox,
  cropSharpness,
  cropSharpness4k,
  DEFAULT_SOURCE_ASPECT,
  deriveSourceAspect,
  dragFraming,
  EXPORT_SIZES,
  framingBox,
  framingToNormalizedBox,
  isSameCrop,
  MIN_CROP_SPAN,
  savedCameraCrops,
  savedCropFor,
  shownCameraCrop,
  stepFramingCenter,
  stepFramingZoom,
  TARGET_ASPECT_RATIOS,
  targetAspectRatio,
} from "./videoReframeMath";

/** The same cases as tests/test_video_plan_layers.py reads. */
const crops = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../tests/fixtures/camera_crops.json"),
    "utf8",
  ),
) as {
  readonly crops: Readonly<Record<string, ProgramFramingView>>;
  readonly cases: readonly {
    readonly why: string;
    readonly has: readonly string[];
    readonly for: CropReframeAspect;
    readonly gives: string | null;
    /** Made for the shape itself, or borrowed for 4:5, so taken as it is. */
    readonly own: boolean;
  }[];
};

describe("videoReframeMath", () => {
  it.each(crops.cases)(
    "gives $for from $has the crop the export takes: $why",
    ({ has, for: aspect, gives, own }) => {
      const box = crops.crops[gives ?? ""] ?? null;
      const held = has.flatMap((name) => crops.crops[name] ?? []);
      expect(cameraCropFor(held, aspect)).toEqual(
        box && !own ? { ...box, zoom: 1, whole: false } : box,
      );
      expect(savedCropFor(held, aspect)).toEqual(own ? box : null);
    },
  );

  describe("cropSharpness", () => {
    const uhd = { width: 3840, height: 2160 };
    const hd = { width: 1920, height: 1080 };
    const centered = { cx: 0.5, cy: 0.5, zoom: 1 };

    it("counts the source pixels in the crop and how much export enlarges them", () => {
      expect(cropSharpness(uhd, centered, "9:16")).toEqual({
        crop: { width: 1215, height: 2160 },
        target: { width: 1080, height: 1920 },
        enlarged: 1080 / 1215,
        soft: false,
      });
      const zoomed = cropSharpness(hd, { ...centered, zoom: 1.5 }, "9:16");
      expect(zoomed?.crop).toEqual({ width: 405, height: 720 });
      expect(zoomed?.enlarged).toBeCloseTo(2.67, 2);
      expect(zoomed?.soft).toBe(true);
    });

    it("turns soft at 1.25 times and says nothing without a size", () => {
      const at = (zoom: number) =>
        cropSharpness(hd, { ...centered, zoom }, "16:9")?.soft;
      expect([at(1), at(1.24), at(1.25)]).toEqual([false, false, true]);
      expect(cropSharpness(null, centered, "9:16")).toBeNull();
    });

    it("says how sharp a 4K export is, where the camera has more than 1080p", () => {
      const zoomed = { ...centered, zoom: 1.5 };
      expect(cropSharpness4k(uhd, centered, "16:9")?.soft).toBe(false);
      expect(cropSharpness4k(uhd, zoomed, "16:9")).toMatchObject({
        target: { width: 3840, height: 2160 },
        enlarged: 1.5,
        soft: true,
      });
      expect(cropSharpness4k(hd, centered, "16:9")).toBeNull();
      expect(cropSharpness4k(uhd, centered, "9:16")).toBeNull();
    });

    it("exports at the sizes of the Python presets", () => {
      const presets = readFileSync(
        join(
          SRC_ROOT,
          "../../../src/podcast_mcp/engines/video_export_presets.py",
        ),
        "utf8",
      );
      const found = Array.from(
        presets.matchAll(/width=(\d+),\s+height=(\d+),\s+aspect="([\d:]+)"/g),
        ([, width, height, aspect]) => ({
          aspect,
          width: Number(width),
          height: Number(height),
        }),
      ).filter(({ width }) => width !== 3840);
      expect(found).toEqual(
        Object.entries(EXPORT_SIZES).map(([aspect, size]) => ({
          aspect,
          ...size,
        })),
      );
    });
  });

  describe("dragFraming", () => {
    const options = { targetAspect: "9:16", sourceAspect: 16 / 9 } as const;

    it("moves with the pointer and stops at the edges", () => {
      const from = { cx: 0.5, cy: 0.5, zoom: 2, whole: false };
      expect(dragFraming(from, 0.1, -0.1, options)).toEqual({
        cx: 0.6,
        cy: 0.4,
        zoom: 2,
        whole: false,
      });
      expect(dragFraming(from, 5, -5, options)).toEqual({
        cx: 0.921,
        cy: 0.25,
        zoom: 2,
        whole: false,
      });
    });

    it("starts from the crop on screen and leaves an axis with no room alone", () => {
      expect(
        dragFraming(
          { cx: 0, cy: 0.36, zoom: 1, whole: false },
          0.1,
          0.3,
          options,
        ),
      ).toEqual({ cx: 0.258, cy: 0.36, zoom: 1, whole: false });
    });
  });

  describe("deriveSourceAspect", () => {
    it("prefers the file on screen when its size is known", () => {
      const camera = videoCamera({
        media: [
          videoCameraMedia(),
          videoCameraMedia({ quick_fp: "tall", width: 1080, height: 1920 }),
          videoCameraMedia({ quick_fp: "unread", width: 0, height: 0 }),
        ],
      });
      expect(deriveSourceAspect(camera, "tall")).toBeCloseTo(9 / 16, 6);
      expect(deriveSourceAspect(camera, "unread")).toBeCloseTo(16 / 9, 6);
      expect(deriveSourceAspect(camera)).toBeCloseTo(16 / 9, 6);
    });

    it("returns width / height from the first media entry with finite positive dimensions", () => {
      const cam16x9 = videoCamera({
        media: [videoCameraMedia({ width: 1920, height: 1080 })],
      });
      expect(deriveSourceAspect(cam16x9)).toBeCloseTo(16 / 9, 6);

      const cam9x16 = videoCamera({
        media: [
          videoCameraMedia({ width: 0, height: 1080 }),
          videoCameraMedia({ media_id: "media-b", width: 1080, height: 1920 }),
        ],
      });
      expect(deriveSourceAspect(cam9x16)).toBeCloseTo(9 / 16, 6);

      const rotated90 = videoCamera({
        media: [
          videoCameraMedia({
            width: 1920,
            height: 1080,
            rotation: 90,
            display_width: undefined,
            display_height: undefined,
          }),
        ],
      });
      expect(deriveSourceAspect(rotated90)).toBeCloseTo(9 / 16, 6);

      const displayWins = videoCamera({
        media: [
          videoCameraMedia({
            width: 1920,
            height: 1080,
            rotation: 0,
            display_width: 1080,
            display_height: 1920,
          }),
        ],
      });
      expect(deriveSourceAspect(displayWins)).toBeCloseTo(9 / 16, 6);

      const rotated180 = videoCamera({
        media: [videoCameraMedia({ width: 1920, height: 1080, rotation: 180 })],
      });
      expect(deriveSourceAspect(rotated180)).toBeCloseTo(16 / 9, 6);
    });

    it("falls back to DEFAULT_SOURCE_ASPECT when camera or media dimensions are missing/invalid", () => {
      expect(deriveSourceAspect(null)).toBe(DEFAULT_SOURCE_ASPECT);
      expect(deriveSourceAspect(undefined)).toBe(DEFAULT_SOURCE_ASPECT);
      expect(deriveSourceAspect(videoCamera({ media: [] }))).toBe(
        DEFAULT_SOURCE_ASPECT,
      );
      expect(
        deriveSourceAspect(
          videoCamera({
            media: [videoCameraMedia({ width: -10, height: 1080 })],
          }),
        ),
      ).toBe(DEFAULT_SOURCE_ASPECT);
      expect(
        deriveSourceAspect(
          videoCamera({
            media: [videoCameraMedia({ width: Number.NaN, height: 1080 })],
          }),
        ),
      ).toBe(DEFAULT_SOURCE_ASPECT);
    });
  });

  describe("clampNormalizedFrameBox", () => {
    it("preserves default 1-arg minSpan = 1/MAX_ZOOM for legacy callers", () => {
      expect(clampNormalizedFrameBox({ x: -1, y: -1, w: 0, h: 0 })).toEqual({
        x: 0,
        y: 0,
        w: 0.25,
        h: 0.25,
      });
    });

    it("permits narrow boxes with MIN_CROP_SPAN and prevents FP overshoot past 1.0", () => {
      const clamped = clampNormalizedFrameBox(
        { x: 0.99, y: 0.8, w: 0.079, h: 0.25 },
        MIN_CROP_SPAN,
      );
      expect(clamped).toEqual({ x: 0.921, y: 0.75, w: 0.079, h: 0.25 });
      expect(clamped.x + clamped.w).toBeLessThanOrEqual(1);
      expect(clamped.y + clamped.h).toBeLessThanOrEqual(1);
    });
  });

  describe("framingToNormalizedBox", () => {
    it("keeps 1-arg backward compatibility with 16:9 on 16:9", () => {
      expect(framingToNormalizedBox({ cx: 0.5, cy: 0.5, zoom: 1 })).toEqual({
        x: 0,
        y: 0,
        w: 1,
        h: 1,
      });
      expect(framingToNormalizedBox({ cx: 0.5, cy: 0.5, zoom: 2 })).toEqual({
        x: 0.25,
        y: 0.25,
        w: 0.5,
        h: 0.5,
      });
    });

    it("computes accurate crop dimensions across 16:9, 9:16, 1:1, and 4:5 on 16:9 and 9:16 sources", () => {
      const aspects: readonly CropReframeAspect[] = [
        "16:9",
        "9:16",
        "1:1",
        "4:5",
      ];
      expect(targetAspectRatio("4:5")).toBe(TARGET_ASPECT_RATIOS["4:5"]);

      for (const sourceAspect of [16 / 9, 9 / 16]) {
        for (const targetAspect of aspects) {
          for (const zoom of [1, 2, 4]) {
            const box = framingToNormalizedBox(
              { cx: 0.5, cy: 0.5, zoom },
              { targetAspect, sourceAspect },
            );
            expect(box.w).toBeGreaterThan(0);
            expect(box.h).toBeGreaterThan(0);
            expect(box.w).toBeLessThanOrEqual(1);
            expect(box.h).toBeLessThanOrEqual(1);
            expect(box.x).toBeGreaterThanOrEqual(0);
            expect(box.y).toBeGreaterThanOrEqual(0);
            expect(box.x + box.w).toBeLessThanOrEqual(1);
            expect(box.y + box.h).toBeLessThanOrEqual(1);
            const expectedRatio = TARGET_ASPECT_RATIOS[targetAspect];
            const realizedPixelAspect = (box.w * sourceAspect) / box.h;
            expect(realizedPixelAspect).toBeCloseTo(expectedRatio, 1);
          }
        }
      }

      // Specific geometry check: 9:16 crop on 16:9 source at zoom=1 and zoom=4.
      const portraitOnLandscape = framingToNormalizedBox(
        { cx: 0.5, cy: 0.5, zoom: 1 },
        { targetAspect: "9:16", sourceAspect: 16 / 9 },
      );
      expect(portraitOnLandscape).toEqual({
        x: 0.342,
        y: 0,
        w: 0.316,
        h: 1,
      });

      const narrowZoomed = framingToNormalizedBox(
        { cx: 0.99, cy: 0.99, zoom: 4 },
        { targetAspect: "9:16", sourceAspect: 16 / 9 },
      );
      expect(narrowZoomed.w).toBe(0.079);
      expect(narrowZoomed.h).toBe(0.25);
      expect(narrowZoomed.x).toBe(0.921);
      expect(narrowZoomed.y).toBe(0.75);
      expect(narrowZoomed.x + narrowZoomed.w).toBeLessThanOrEqual(1);
      expect(narrowZoomed.y + narrowZoomed.h).toBeLessThanOrEqual(1);

      // Specific geometry check: 16:9 crop on 9:16 source at zoom=1.
      const landscapeOnPortrait = framingToNormalizedBox(
        { cx: 0.5, cy: 0.5, zoom: 1 },
        { targetAspect: "16:9", sourceAspect: 9 / 16 },
      );
      expect(landscapeOnPortrait).toEqual({
        x: 0,
        y: 0.342,
        w: 1,
        h: 0.316,
      });
    });

    it("clamps edge centers cleanly within [0, 1]", () => {
      for (const cx of [0, 1]) {
        for (const cy of [0, 1]) {
          const box = framingToNormalizedBox(
            { cx, cy, zoom: 3 },
            { targetAspect: "4:5", sourceAspect: 16 / 9 },
          );
          expect(box.x).toBeGreaterThanOrEqual(0);
          expect(box.y).toBeGreaterThanOrEqual(0);
          expect(box.x + box.w).toBeLessThanOrEqual(1);
          expect(box.y + box.h).toBeLessThanOrEqual(1);
        }
      }
    });
  });

  it("reads a camera's saved framing from the Program and brings it into range", () => {
    expect(cameraFramingScopeKey("/ep.sharecut", "cam-a", "9:16")).toBe(
      ["/ep.sharecut", "cam-a", "9:16"].join("\0"),
    );
    const box = { aspect: "9:16", cx: 1.4, cy: -0.2, zoom: 6 } as const;
    const program = programView({
      cameras: [programCamera("cam-a", { framing: [box] })],
    });
    expect(savedCameraCrops(program, "cam-a")).toEqual([box]);
    expect(savedCameraCrops(program, "cam-b")).toEqual([]);
    expect(savedCameraCrops(null, null)).toEqual([]);
    expect(shownCameraCrop(box, "9:16")).toEqual({
      aspect: "9:16",
      cx: 1,
      cy: 0,
      zoom: 4,
      whole: false,
    });
    expect(shownCameraCrop(null, "1:1")).toEqual({
      aspect: "1:1",
      cx: 0.5,
      cy: 0.5,
      zoom: 1,
      whole: false,
    });
  });

  describe("a picture that shows whole", () => {
    const whole = { cx: 0.2, cy: 0.3, zoom: 2, whole: true };

    it("has no crop to move, and keeps the one it had beside it", () => {
      expect(
        framingToNormalizedBox(whole, {
          targetAspect: "16:9",
          sourceAspect: 9 / 16,
        }),
      ).toEqual({ x: 0, y: 0, w: 1, h: 1 });
      expect(stepFramingCenter(whole, 0.1, 0.1)).toEqual(whole);
      expect(stepFramingZoom(whole, 0.25)).toEqual(whole);
      expect(clampFramingDraft(whole)).toEqual(whole);
    });

    it("is another framing than the crop beside it", () => {
      const shown = { aspect: "16:9" as const, ...whole };
      expect(isSameCrop(shown, shown)).toBe(true);
      expect(isSameCrop({ ...shown, whole: undefined }, shown)).toBe(false);
    });

    it("is as sharp as the longer way of the frame lets it be", () => {
      const upright = { width: 1080, height: 1920 };
      expect(cropSharpness(upright, whole, "16:9")).toEqual({
        crop: upright,
        target: { width: 1920, height: 1080 },
        enlarged: 1080 / 1920,
        soft: false,
      });
      const small = { width: 640, height: 480 };
      expect(cropSharpness(small, whole, "9:16")?.enlarged).toBeCloseTo(1.69);
    });

    it("is saved with its crop, and a crop without a word of it", () => {
      expect(framingBox("16:9", whole)).toEqual({ aspect: "16:9", ...whole });
      expect(framingBox("16:9", { ...whole, whole: false })).toEqual({
        aspect: "16:9",
        cx: 0.2,
        cy: 0.3,
        zoom: 2,
      });
    });
  });
});
