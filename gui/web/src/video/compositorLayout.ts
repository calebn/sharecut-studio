/**
 * Pure monitor compositor layout and camera fit/crop geometry (`#6035` VID-08).
 */

import type { ProgramGridLayout } from "../types/programSwitch";
import { gridSize, PROGRAM_GRIDS } from "./programGrids";

const RATIO_KEYS = ["16:9", "9:16", "1:1", "4:5"] as const;
const LAYOUTS = ["single", "wide", ...PROGRAM_GRIDS, "pip"] as const;
const SLATES = [
  "no_camera",
  "offline",
  "preparing_video",
  "hole_hatch",
] as const;
const CORNERS = [
  "top-left",
  "top-right",
  "bottom-left",
  "bottom-right",
] as const;
const FITS = ["cover", "contain"] as const;

export type AspectRatio = (typeof RATIO_KEYS)[number];
export type CompositorLayoutKind = (typeof LAYOUTS)[number];
export type CompositorSlateState = (typeof SLATES)[number];
export type PipCorner = (typeof CORNERS)[number];
export type FitMode = (typeof FITS)[number];

export type AspectRatioSpec = Readonly<{
  ratio: AspectRatio;
  widthRatio: number;
  heightRatio: number;
  aspect: number;
  orientation: "landscape" | "square" | "portrait";
}>;

const mkRatio = (
  ratio: AspectRatio,
  w: number,
  h: number,
  orientation: "landscape" | "square" | "portrait",
): AspectRatioSpec => ({
  ratio,
  widthRatio: w,
  heightRatio: h,
  aspect: w / h,
  orientation,
});

export const ASPECT_RATIOS: Readonly<Record<AspectRatio, AspectRatioSpec>> = {
  "16:9": mkRatio("16:9", 16, 9, "landscape"),
  "9:16": mkRatio("9:16", 9, 16, "portrait"),
  "1:1": mkRatio("1:1", 1, 1, "square"),
  "4:5": mkRatio("4:5", 4, 5, "portrait"),
};

export type PixelRect = Readonly<{
  x: number;
  y: number;
  width: number;
  height: number;
}>;
export type NormalizedUvRect = Readonly<{
  u0: number;
  v0: number;
  u1: number;
  v1: number;
}>;
type CropOpts = Readonly<{ focalX?: number; focalY?: number; zoom?: number }>;
export type CameraFitGeometryInput = CropOpts &
  Readonly<{
    sourceWidth: number;
    sourceHeight: number;
    slotRect: PixelRect;
    fit: FitMode;
  }>;
export type CameraFitGeometry = Readonly<{
  fit: FitMode;
  destRect: PixelRect;
  sourceUv: NormalizedUvRect;
}>;
type CamBase = CropOpts & Readonly<{ cameraId: string; fit?: FitMode }>;
export type CompositorCameraInput =
  | (CamBase &
      Readonly<{ sourceWidth: number; sourceHeight: number; slate?: null }>)
  | (CamBase &
      Readonly<{
        sourceWidth?: number;
        sourceHeight?: number;
        slate: CompositorSlateState;
      }>);
export type CompositorFramePlanInput = Readonly<{
  layout: CompositorLayoutKind;
  aspectRatio: AspectRatio;
  canvasWidth: number;
  canvasHeight: number;
  cameras: readonly CompositorCameraInput[];
  gutterPx?: number;
  pipCorner?: PipCorner;
  pipInsetFraction?: number;
  pipSafeMarginPx?: number;
  emptySlate?: CompositorSlateState;
}>;
export type CompositorSlotPlan = Readonly<{
  slotIndex: number;
  zIndex: number;
  slotRect: PixelRect;
}> &
  (
    | (CameraFitGeometry &
        Readonly<{ kind: "camera"; cameraId: string; slate: null }>)
    | Readonly<{
        kind: "slate";
        cameraId: string | null;
        fit: null;
        destRect: null;
        sourceUv: null;
        slate: CompositorSlateState;
      }>
  );
export type CompositorFramePlan = Readonly<{
  layout: CompositorLayoutKind;
  aspectRatio: AspectRatio;
  canvasWidth: number;
  canvasHeight: number;
  slots: readonly CompositorSlotPlan[];
  activeCameraCount: number;
  slateCount: number;
}>;
function oneOf<T extends string>(
  v: unknown,
  list: readonly T[],
  name: string,
): T {
  for (const item of list) if (v === item) return item;
  throw new RangeError(`invalid ${name} (${String(v)})`);
}

function bound(
  v: number,
  name: string,
  min: number,
  inc: boolean,
  max = Infinity,
) {
  if (!Number.isFinite(v) || (inc ? v < min : v <= min) || v > max)
    throw new RangeError(`${name} out of range (${String(v)})`);
  return v;
}
const pos = (v: number, l: string) => bound(v, l, 0, false);
const nonNeg = (v: number, l: string) => bound(v, l, 0, true);
const unit = (v: number, l: string) => bound(v, l, 0, true, 1);
const frac01 = (v: number, l: string) => bound(v, l, 0, false, 1);
const r = (x: number, y: number, width: number, height: number): PixelRect => ({
  x,
  y,
  width,
  height,
});

function clampedSpan(center: number, span: number): readonly [number, number] {
  const start = center - span / 2;
  if (start < 0) return [0, Math.min(1, span)];
  if (start + span > 1) return [Math.max(0, 1 - span), 1];
  return [start, start + span];
}

function normalizeSlot(rect: PixelRect): PixelRect {
  const x0 = Math.ceil(bound(rect.x, "slotRect.x", -Infinity, true));
  const y0 = Math.ceil(bound(rect.y, "slotRect.y", -Infinity, true));
  const width = Math.floor(rect.x + pos(rect.width, "slotRect.width")) - x0;
  const height = Math.floor(rect.y + pos(rect.height, "slotRect.height")) - y0;
  if (width < 1 || height < 1) throw new RangeError("slotRect < 1x1 px");
  return r(x0, y0, width, height);
}

const nearestEven = (value: number) => Math.floor(value / 2 + 0.5) * 2;

/**
 * Where all of a picture shows in `into`, as an export places it: in the middle, on even
 * pixels (`fit_inside` in engines/video_reframe.py, held to `fits` of contracts/video-plan.json).
 */
function wholeRect(sourceAspect: number, into: PixelRect): PixelRect {
  const width = Math.max(2, into.width - (into.width % 2));
  const height = Math.max(2, into.height - (into.height % 2));
  const fitted = (side: number, most: number) =>
    Math.max(2, Math.min(most, nearestEven(side)));
  const w = fitted(height * sourceAspect, width);
  const h = fitted(width / sourceAspect, height);
  return r(
    into.x + nearestEven((width - w) / 2),
    into.y + nearestEven((height - h) / 2),
    w,
    h,
  );
}

export function computeCameraFitGeometry(
  input: CameraFitGeometryInput,
): CameraFitGeometry {
  const fit = oneOf(input.fit, FITS, "fit");
  const srcA = pos(input.sourceWidth, "srcW") / pos(input.sourceHeight, "srcH");
  const slot = normalizeSlot(input.slotRect);
  const fx = unit(input.focalX ?? 0.5, "focalX");
  const fy = unit(input.focalY ?? 0.5, "focalY");
  const zoom = bound(input.zoom ?? 1.0, "zoom", 1.0, true);
  const slotA = slot.width / slot.height;
  const uScale = fit === "cover" && srcA > slotA ? slotA / srcA : 1;
  const vScale = fit === "cover" && srcA <= slotA ? srcA / slotA : 1;
  const [u0, u1] = clampedSpan(fx, uScale / zoom);
  const [v0, v1] = clampedSpan(fy, vScale / zoom);
  const sourceUv = { u0, v0, u1, v1 };
  const destRect = fit === "cover" ? slot : wholeRect(srcA, slot);
  return { fit, destRect, sourceUv };
}

function splitAxis(total: number, gutter: number, label: string) {
  const avail = total - gutter;
  if (avail < 2) throw new RangeError(`canvas too small for ${label}`);
  const a = Math.floor(avail / 2);
  return { a, b: avail - a, b0: a + gutter };
}

/**
 * Equal tiles in rows, two across on a tall canvas and three on the others, with
 * a short last row centered, as export places them.
 */
function evenGridRects(
  count: number,
  w: number,
  h: number,
  gutter: number,
  across: number,
): readonly PixelRect[] {
  const rows = Math.ceil(count / across);
  const stepX = (w + gutter) / across;
  const stepY = (h + gutter) / rows;
  if (Math.min(stepX, stepY) - gutter < 1)
    throw new RangeError(`canvas too small for ${String(count)} tiles`);
  const edge = (at: number) => Math.round(at);
  return Array.from({ length: count }, (_, i) => {
    const row = Math.floor(i / across);
    const inRow = Math.min(across, count - row * across);
    const left = ((i % across) + (across - inRow) / 2) * stepX;
    const top = row * stepY;
    const x = edge(left);
    const y = edge(top);
    return r(
      x,
      y,
      edge(left + stepX - gutter) - x,
      edge(top + stepY - gutter) - y,
    );
  });
}

function buildGridRects(
  layout: ProgramGridLayout,
  w: number,
  h: number,
  gutter: number,
  isPortrait: boolean,
): readonly PixelRect[] {
  if (layout === "split_2up") {
    const s = splitAxis(isPortrait ? h : w, gutter, layout);
    return isPortrait
      ? [r(0, 0, w, s.a), r(0, s.b0, w, s.b)]
      : [r(0, 0, s.a, h), r(s.b0, 0, s.b, h)];
  }
  const count = gridSize(layout);
  if (count > 4) return evenGridRects(count, w, h, gutter, isPortrait ? 2 : 3);
  const x = splitAxis(w, gutter, layout);
  const y = splitAxis(h, gutter, layout);
  if (layout === "grid_3up") {
    return isPortrait
      ? [r(0, 0, w, y.a), r(0, y.b0, x.a, y.b), r(x.b0, y.b0, x.b, y.b)]
      : [r(0, 0, x.a, h), r(x.b0, 0, x.b, y.a), r(x.b0, y.b0, x.b, y.b)];
  }
  return [
    r(0, 0, x.a, y.a),
    r(x.b0, 0, x.b, y.a),
    r(0, y.b0, x.a, y.b),
    r(x.b0, y.b0, x.b, y.b),
  ];
}

function buildPipRects(
  input: CompositorFramePlanInput,
  w: number,
  h: number,
): readonly PixelRect[] {
  const frac = frac01(input.pipInsetFraction ?? 0.25, "pipInsetFraction");
  if (frac > 0.5) throw new RangeError("pipInsetFraction must be <= 0.5");
  const margin = Math.ceil(nonNeg(input.pipSafeMarginPx ?? 16, "pipMargin"));
  const availW = w - 2 * margin;
  const availH = h - 2 * margin;
  const pipW = Math.min(availW, Math.round(w * frac));
  const pipH = Math.min(availH, Math.round(h * frac));
  if (availW < 1 || availH < 1 || pipW < 1 || pipH < 1) {
    throw new RangeError("canvas too small for PiP");
  }
  const corner = oneOf(input.pipCorner ?? "bottom-right", CORNERS, "pipCorner");
  const x = corner.endsWith("right") ? w - margin - pipW : margin;
  const y = corner.startsWith("bottom") ? h - margin - pipH : margin;
  return [r(0, 0, w, h), r(x, y, pipW, pipH)];
}

export function planCompositorFrame(
  input: CompositorFramePlanInput,
): CompositorFramePlan {
  const layout = oneOf(input.layout, LAYOUTS, "layout");
  const aspectRatio = oneOf(input.aspectRatio, RATIO_KEYS, "aspectRatio");
  if (input.emptySlate !== undefined)
    oneOf(input.emptySlate, SLATES, "emptySlate");
  const w = Math.floor(pos(input.canvasWidth, "canvasWidth"));
  const h = Math.floor(pos(input.canvasHeight, "canvasHeight"));
  if (w < 1 || h < 1) throw new RangeError("canvasWidth/Height must be >= 1");
  const gutter = Math.ceil(nonNeg(input.gutterPx ?? 0, "gutterPx"));
  const isPortrait = ASPECT_RATIOS[aspectRatio].orientation === "portrait";
  const rects: readonly PixelRect[] =
    layout === "single" || layout === "wide"
      ? [r(0, 0, w, h)]
      : layout === "pip"
        ? buildPipRects(input, w, h)
        : buildGridRects(layout, w, h, gutter, isPortrait);
  const activeCameraCount = input.cameras
    .slice(0, rects.length)
    .filter((c) => c.slate == null).length;
  const fallback =
    input.emptySlate ?? (activeCameraCount === 0 ? "no_camera" : "hole_hatch");
  const slots: CompositorSlotPlan[] = rects.map((slotRect, slotIndex) => {
    const cam = input.cameras[slotIndex];
    const zIndex = layout === "pip" && slotIndex === 1 ? 1 : 0;
    if (!cam || cam.slate != null) {
      const slate =
        cam?.slate != null ? oneOf(cam.slate, SLATES, "slate") : fallback;
      return {
        kind: "slate",
        slotIndex,
        zIndex,
        slotRect,
        cameraId: cam?.cameraId ?? null,
        fit: null,
        destRect: null,
        sourceUv: null,
        slate,
      };
    }
    const geom = computeCameraFitGeometry({
      sourceWidth: cam.sourceWidth ?? Number.NaN,
      sourceHeight: cam.sourceHeight ?? Number.NaN,
      slotRect,
      fit: cam.fit ?? "cover",
      focalX: cam.focalX,
      focalY: cam.focalY,
      zoom: cam.zoom,
    });
    return {
      kind: "camera",
      slotIndex,
      zIndex,
      slotRect,
      cameraId: cam.cameraId,
      ...geom,
      slate: null,
    };
  });
  return {
    layout,
    aspectRatio,
    canvasWidth: w,
    canvasHeight: h,
    slots,
    activeCameraCount,
    slateCount: slots.length - activeCameraCount,
  };
}
