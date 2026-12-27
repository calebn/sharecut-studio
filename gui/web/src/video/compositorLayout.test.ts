import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC_ROOT } from "../test/sourceFiles";
import {
  ASPECT_RATIOS,
  type AspectRatio,
  type CompositorCameraInput,
  type CompositorLayoutKind,
  type CompositorSlateState,
  computeCameraFitGeometry,
  type PipCorner,
  type PixelRect,
  planCompositorFrame,
} from "./compositorLayout";
import { gridSize, isGrid, PROGRAM_GRIDS } from "./programGrids";

const ALL_LAYOUTS: readonly CompositorLayoutKind[] = [
  "single",
  "wide",
  ...PROGRAM_GRIDS,
  "pip",
];

type LayoutCells = {
  readonly units: readonly [number, number];
  readonly cells: readonly (readonly [number, number, number, number])[];
};
const { layouts: EXPORT_LAYOUTS, fits: EXPORT_FITS } = JSON.parse(
  readFileSync(join(SRC_ROOT, "../../../contracts/video-plan.json"), "utf-8"),
) as {
  /** Where an export puts a picture that shows whole. */
  readonly fits: readonly {
    readonly source: readonly [number, number];
    readonly into: readonly [number, number];
    readonly place: readonly [number, number, number, number];
  }[];
  readonly layouts: Readonly<
    Record<
      string,
      { readonly landscape: LayoutCells; readonly portrait: LayoutCells }
    >
  >;
};

const ALL_ASPECT_RATIOS: readonly AspectRatio[] = [
  "16:9",
  "9:16",
  "1:1",
  "4:5",
];

const CANVAS_BY_ASPECT: Readonly<
  Record<AspectRatio, { readonly width: number; readonly height: number }>
> = {
  "16:9": { width: 640, height: 360 },
  "9:16": { width: 360, height: 640 },
  "1:1": { width: 480, height: 480 },
  "4:5": { width: 400, height: 500 },
};

function isIntegerRect(rect: PixelRect): boolean {
  return (
    Number.isInteger(rect.x) &&
    Number.isInteger(rect.y) &&
    Number.isInteger(rect.width) &&
    Number.isInteger(rect.height)
  );
}

function isInsideCanvas(
  rect: PixelRect,
  canvasWidth: number,
  canvasHeight: number,
): boolean {
  return (
    rect.x >= 0 &&
    rect.y >= 0 &&
    rect.width >= 1 &&
    rect.height >= 1 &&
    rect.x + rect.width <= canvasWidth &&
    rect.y + rect.height <= canvasHeight
  );
}

function rectsOverlap(a: PixelRect, b: PixelRect): boolean {
  return (
    a.x < b.x + b.width &&
    a.x + a.width > b.x &&
    a.y < b.y + b.height &&
    a.y + a.height > b.y
  );
}

function makeCameras(count: number): readonly CompositorCameraInput[] {
  return Array.from({ length: count }, (_, idx) => ({
    cameraId: `cam-${idx + 1}`,
    sourceWidth: 1920,
    sourceHeight: 1080,
  }));
}

describe("compositorLayout", () => {
  describe("aspect ratios", () => {
    it("exports the aspect ratios", () => {
      expect(ASPECT_RATIOS["16:9"].aspect).toBeCloseTo(16 / 9, 6);
      expect(ASPECT_RATIOS["9:16"].orientation).toBe("portrait");
      expect(ASPECT_RATIOS["4:5"].orientation).toBe("portrait");
      expect(ASPECT_RATIOS["1:1"].orientation).toBe("square");
    });
  });

  describe("all 6 layouts x 4 aspect ratios", () => {
    const cases = ALL_LAYOUTS.flatMap((layout) =>
      ALL_ASPECT_RATIOS.map((aspectRatio) => ({ layout, aspectRatio })),
    );

    it.each(cases)(
      "plans integer, strictly contained, non-overlapping slots for $layout at $aspectRatio",
      ({ layout, aspectRatio }) => {
        const dims = CANVAS_BY_ASPECT[aspectRatio];
        const plan = planCompositorFrame({
          layout,
          aspectRatio,
          canvasWidth: dims.width,
          canvasHeight: dims.height,
          cameras: makeCameras(9),
          gutterPx: 8,
          pipSafeMarginPx: 12,
        });

        const expectedCount = isGrid(layout)
          ? gridSize(layout)
          : layout === "pip"
            ? 2
            : 1;

        expect(plan.slots).toHaveLength(expectedCount);
        expect(plan.activeCameraCount).toBe(expectedCount);
        expect(plan.slateCount).toBe(0);

        for (const slot of plan.slots) {
          expect(isIntegerRect(slot.slotRect)).toBe(true);
          expect(isInsideCanvas(slot.slotRect, dims.width, dims.height)).toBe(
            true,
          );
          if (slot.kind === "camera") {
            expect(isIntegerRect(slot.destRect)).toBe(true);
            expect(isInsideCanvas(slot.destRect, dims.width, dims.height)).toBe(
              true,
            );
            expect(slot.sourceUv.u0).toBeGreaterThanOrEqual(0);
            expect(slot.sourceUv.v0).toBeGreaterThanOrEqual(0);
            expect(slot.sourceUv.u1).toBeLessThanOrEqual(1);
            expect(slot.sourceUv.v1).toBeLessThanOrEqual(1);
            expect(slot.sourceUv.u1).toBeGreaterThan(slot.sourceUv.u0);
            expect(slot.sourceUv.v1).toBeGreaterThan(slot.sourceUv.v0);
          }
        }

        if (layout !== "pip") {
          for (let i = 0; i < plan.slots.length; i += 1) {
            for (let j = i + 1; j < plan.slots.length; j += 1) {
              const a = plan.slots[i]?.slotRect;
              const b = plan.slots[j]?.slotRect;
              expect(a && b ? rectsOverlap(a, b) : false).toBe(false);
            }
          }
        }
      },
    );

    it.each(
      PROGRAM_GRIDS.flatMap((layout) =>
        (["16:9", "9:16", "1:1"] as const).map((aspectRatio) => ({
          layout,
          aspectRatio,
        })),
      ),
    )("places the $layout tiles on $aspectRatio where export does", (at) => {
      const { width, height } = CANVAS_BY_ASPECT[at.aspectRatio];
      const plan = planCompositorFrame({
        ...at,
        canvasWidth: width,
        canvasHeight: height,
        cameras: makeCameras(9),
      });
      const side = at.aspectRatio === "9:16" ? "portrait" : "landscape";
      const { units, cells } = EXPORT_LAYOUTS[at.layout]![side];
      expect(plan.slots).toHaveLength(cells.length);
      for (const [i, [x, y, w, h]] of cells.entries()) {
        const { slotRect } = plan.slots[i]!;
        const unitX = width / units[0];
        const unitY = height / units[1];
        expect(Math.abs(slotRect.x - x * unitX)).toBeLessThanOrEqual(1);
        expect(Math.abs(slotRect.y - y * unitY)).toBeLessThanOrEqual(1);
        expect(Math.abs(slotRect.width - w * unitX)).toBeLessThanOrEqual(1);
        expect(Math.abs(slotRect.height - h * unitY)).toBeLessThanOrEqual(1);
      }
    });

    it("stacks split_2up top/bottom on portrait ratios and side-by-side on landscape/square", () => {
      for (const portrait of ["9:16", "4:5"] as const) {
        const dims = CANVAS_BY_ASPECT[portrait];
        const plan = planCompositorFrame({
          layout: "split_2up",
          aspectRatio: portrait,
          canvasWidth: dims.width,
          canvasHeight: dims.height,
          cameras: makeCameras(2),
          gutterPx: 10,
        });
        const top = plan.slots[0]?.slotRect;
        const bottom = plan.slots[1]?.slotRect;
        expect(top?.x).toBe(0);
        expect(bottom?.x).toBe(0);
        expect(top?.width).toBe(dims.width);
        expect(bottom?.width).toBe(dims.width);
        expect((top?.y ?? 0) + (top?.height ?? 0) + 10).toBe(bottom?.y);
      }

      for (const wide of ["16:9", "1:1"] as const) {
        const dims = CANVAS_BY_ASPECT[wide];
        const plan = planCompositorFrame({
          layout: "split_2up",
          aspectRatio: wide,
          canvasWidth: dims.width,
          canvasHeight: dims.height,
          cameras: makeCameras(2),
          gutterPx: 10,
        });
        const left = plan.slots[0]?.slotRect;
        const right = plan.slots[1]?.slotRect;
        expect(left?.y).toBe(0);
        expect(right?.y).toBe(0);
        expect(left?.height).toBe(dims.height);
        expect(right?.height).toBe(dims.height);
        expect((left?.x ?? 0) + (left?.width ?? 0) + 10).toBe(right?.x);
      }
    });

    it.each<PipCorner>([
      "top-left",
      "top-right",
      "bottom-left",
      "bottom-right",
    ])("places PiP inset cleanly in %s respecting safe margin", (corner) => {
      const plan = planCompositorFrame({
        layout: "pip",
        aspectRatio: "16:9",
        canvasWidth: 800,
        canvasHeight: 450,
        cameras: makeCameras(2),
        pipCorner: corner,
        pipInsetFraction: 0.25,
        pipSafeMarginPx: 20,
      });
      const base = plan.slots[0];
      const inset = plan.slots[1];
      expect(base?.zIndex).toBe(0);
      expect(base?.slotRect).toEqual({ x: 0, y: 0, width: 800, height: 450 });
      expect(inset?.zIndex).toBe(1);
      expect(inset?.slotRect.width).toBe(200);
      expect(inset?.slotRect.height).toBe(113);

      const expectedX = corner.endsWith("right") ? 800 - 20 - 200 : 20;
      const expectedY = corner.startsWith("bottom") ? 450 - 20 - 113 : 20;
      expect(inset?.slotRect.x).toBe(expectedX);
      expect(inset?.slotRect.y).toBe(expectedY);
    });
  });

  describe("computeCameraFitGeometry", () => {
    it("crops UVs with aspect preservation, off-center focal point, and zoom in cover mode", () => {
      const slot: PixelRect = { x: 10, y: 20, width: 300, height: 400 };
      const centered = computeCameraFitGeometry({
        sourceWidth: 1920,
        sourceHeight: 1080,
        slotRect: slot,
        fit: "cover",
      });
      expect(centered.destRect).toEqual(slot);
      expect(centered.sourceUv.v0).toBe(0);
      expect(centered.sourceUv.v1).toBe(1);
      const expectedSpanU = 300 / 400 / (1920 / 1080);
      expect(centered.sourceUv.u1 - centered.sourceUv.u0).toBeCloseTo(
        expectedSpanU,
        6,
      );
      expect((centered.sourceUv.u0 + centered.sourceUv.u1) / 2).toBeCloseTo(
        0.5,
        6,
      );

      // Off-center focal point near left edge with zoom 2.0 clamps cleanly to [0, 1]
      const zoomed = computeCameraFitGeometry({
        sourceWidth: 1920,
        sourceHeight: 1080,
        slotRect: slot,
        fit: "cover",
        focalX: 0.05,
        focalY: 0.95,
        zoom: 2.0,
      });
      expect(zoomed.sourceUv.u0).toBe(0);
      expect(zoomed.sourceUv.u1).toBeCloseTo(expectedSpanU / 2, 6);
      expect(zoomed.sourceUv.v1).toBe(1);
      expect(zoomed.sourceUv.v0).toBeCloseTo(0.5, 6);
    });

    it.each(EXPORT_FITS)(
      "shows all of $source in $into where an export does",
      ({ source, into, place }) => {
        const { destRect, sourceUv } = computeCameraFitGeometry({
          sourceWidth: source[0],
          sourceHeight: source[1],
          slotRect: { x: 10, y: 20, width: into[0], height: into[1] },
          fit: "contain",
        });
        expect([
          destRect.x - 10,
          destRect.y - 20,
          destRect.width,
          destRect.height,
        ]).toEqual(place);
        expect(sourceUv).toEqual({ u0: 0, v0: 0, u1: 1, v1: 1 });
      },
    );

    it("letterboxes and pillarboxes strictly inside slotRect in contain mode", () => {
      const slot: PixelRect = { x: 16, y: 24, width: 400, height: 400 };
      const letterboxed = computeCameraFitGeometry({
        sourceWidth: 1920,
        sourceHeight: 1080,
        slotRect: slot,
        fit: "contain",
      });
      expect(letterboxed.destRect).toEqual({
        x: 16,
        y: 24 + 88,
        width: 400,
        height: 226,
      });
      expect(letterboxed.sourceUv).toEqual({ u0: 0, v0: 0, u1: 1, v1: 1 });

      const zoomedContain = computeCameraFitGeometry({
        sourceWidth: 1080,
        sourceHeight: 1920,
        slotRect: slot,
        fit: "contain",
        focalX: 0.8,
        focalY: 0.2,
        zoom: 2.0,
      });
      expect(zoomedContain.destRect).toEqual({
        x: 16 + 88,
        y: 24,
        width: 226,
        height: 400,
      });
      expect(zoomedContain.sourceUv.u1 - zoomedContain.sourceUv.u0).toBeCloseTo(
        0.5,
        6,
      );
      expect(zoomedContain.sourceUv.v0).toBe(0);
      expect(zoomedContain.sourceUv.v1).toBeCloseTo(0.5, 6);
    });
  });

  describe("graceful slate degradation", () => {
    it("emits no_camera when 0 cameras are provided", () => {
      const plan = planCompositorFrame({
        layout: "split_2up",
        aspectRatio: "16:9",
        canvasWidth: 640,
        canvasHeight: 360,
        cameras: [],
      });
      expect(plan.activeCameraCount).toBe(0);
      expect(plan.slateCount).toBe(2);
      for (const slot of plan.slots) {
        expect(slot.kind).toBe("slate");
        expect(slot.slate).toBe("no_camera");
        expect(slot.cameraId).toBeNull();
        expect(slot.destRect).toBeNull();
        expect(slot.sourceUv).toBeNull();
        expect(isIntegerRect(slot.slotRect)).toBe(true);
      }
    });

    it("emits hole_hatch for missing slots when >= 1 camera is active and respects camera slate overrides", () => {
      const plan = planCompositorFrame({
        layout: "grid_4up",
        aspectRatio: "16:9",
        canvasWidth: 800,
        canvasHeight: 450,
        cameras: [
          { cameraId: "host", sourceWidth: 1280, sourceHeight: 720 },
          { cameraId: "guest-1", slate: "preparing_video" },
          { cameraId: "guest-2", slate: "offline" },
        ],
      });
      expect(plan.activeCameraCount).toBe(1);
      expect(plan.slateCount).toBe(3);
      expect(plan.slots[0]?.kind).toBe("camera");
      expect(plan.slots[1]).toMatchObject({
        kind: "slate",
        cameraId: "guest-1",
        slate: "preparing_video",
        destRect: null,
        sourceUv: null,
      });
      expect(plan.slots[2]).toMatchObject({
        kind: "slate",
        cameraId: "guest-2",
        slate: "offline",
        destRect: null,
        sourceUv: null,
      });
      expect(plan.slots[3]).toMatchObject({
        kind: "slate",
        cameraId: null,
        slate: "hole_hatch",
        destRect: null,
        sourceUv: null,
      });
    });

    it("uses emptySlate override for missing camera slots", () => {
      const plan = planCompositorFrame({
        layout: "grid_3up",
        aspectRatio: "1:1",
        canvasWidth: 400,
        canvasHeight: 400,
        cameras: [{ cameraId: "host", sourceWidth: 1080, sourceHeight: 1080 }],
        emptySlate: "offline",
      });
      expect(plan.slots[1]?.slate).toBe("offline");
      expect(plan.slots[2]?.slate).toBe("offline");
    });
  });

  describe("RangeError input validation", () => {
    it("rejects non-finite, non-positive, and out-of-range inputs", () => {
      expect(() =>
        computeCameraFitGeometry({
          sourceWidth: 0,
          sourceHeight: 1080,
          slotRect: { x: 0, y: 0, width: 100, height: 100 },
          fit: "cover",
        }),
      ).toThrow(RangeError);
      expect(() =>
        computeCameraFitGeometry({
          sourceWidth: 1920,
          sourceHeight: Number.NaN,
          slotRect: { x: 0, y: 0, width: 100, height: 100 },
          fit: "cover",
        }),
      ).toThrow(RangeError);
      expect(() =>
        computeCameraFitGeometry({
          sourceWidth: 1920,
          sourceHeight: 1080,
          slotRect: { x: 0, y: 0, width: 100, height: 100 },
          fit: "cover",
          focalX: 1.2,
        }),
      ).toThrow(RangeError);
      expect(() =>
        computeCameraFitGeometry({
          sourceWidth: 1920,
          sourceHeight: 1080,
          slotRect: { x: 0, y: 0, width: 100, height: 100 },
          fit: "cover",
          zoom: 0.9,
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "grid_4up",
          aspectRatio: "16:9",
          canvasWidth: 10,
          canvasHeight: 10,
          cameras: makeCameras(4),
          gutterPx: 9,
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "pip",
          aspectRatio: "16:9",
          canvasWidth: 20,
          canvasHeight: 20,
          cameras: makeCameras(2),
          pipSafeMarginPx: 12,
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "pip",
          aspectRatio: "16:9",
          canvasWidth: 400,
          canvasHeight: 400,
          cameras: makeCameras(2),
          pipInsetFraction: 0.6,
        }),
      ).toThrow(RangeError);
    });

    it("rejects invalid runtime enum inputs with RangeError", () => {
      const bad = <T>(v: string): T => v as unknown as T;
      expect(() =>
        computeCameraFitGeometry({
          sourceWidth: 1920,
          sourceHeight: 1080,
          slotRect: { x: 0, y: 0, width: 100, height: 100 },
          fit: bad("fill"),
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: bad("bogus"),
          aspectRatio: "16:9",
          canvasWidth: 640,
          canvasHeight: 360,
          cameras: [],
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "single",
          aspectRatio: bad("21:9"),
          canvasWidth: 640,
          canvasHeight: 360,
          cameras: [],
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "pip",
          aspectRatio: "16:9",
          canvasWidth: 640,
          canvasHeight: 360,
          cameras: makeCameras(2),
          pipCorner: bad("center"),
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "single",
          aspectRatio: "16:9",
          canvasWidth: 640,
          canvasHeight: 360,
          cameras: [],
          emptySlate: bad("missing"),
        }),
      ).toThrow(RangeError);
      expect(() =>
        planCompositorFrame({
          layout: "single",
          aspectRatio: "16:9",
          canvasWidth: 640,
          canvasHeight: 360,
          cameras: [
            { cameraId: "cam-1", slate: bad<CompositorSlateState>("broken") },
          ],
        }),
      ).toThrow(RangeError);
    });
  });
});
