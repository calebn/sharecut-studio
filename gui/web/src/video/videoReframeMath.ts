import type {
  CaptionFormat,
  CropReframeAspect,
  VideoCameraResponse,
  WireReframeAspect,
} from "../api";

export const MIN_ZOOM = 1;
export const MAX_ZOOM = 4;
export const MIN_CAPTION_LINES = 1;
export const MAX_CAPTION_LINES = 4;

export type NormalizedFrameBox = {
  readonly x: number;
  readonly y: number;
  readonly w: number;
  readonly h: number;
};

export type FramingDraft = {
  readonly cx: number;
  readonly cy: number;
  readonly zoom: number;
};

export type CaptionsDraft = {
  readonly enabled: boolean;
  readonly styleId: string;
  readonly maxLines: number;
  readonly fmt: CaptionFormat;
  readonly highlightActiveWord: boolean;
};

export function omitRecordKey<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): Readonly<Record<string, V>> {
  const next: Record<string, V> = {};
  for (const [entryKey, value] of Object.entries(record)) {
    if (entryKey !== key) {
      next[entryKey] = value;
    }
  }
  return next;
}

export function ownGet<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): V | undefined {
  return Object.hasOwn(record, key) ? record[key] : undefined;
}

export function normalizeFocusId(
  value: string | null | undefined,
): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed || null;
}

function clampUnit(value: number, fallback = 0.5): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(1, Math.max(0, Math.round(value * 1000) / 1000));
}

export function clampFramingDraft(draft: FramingDraft): FramingDraft {
  const zoom = Number.isFinite(draft.zoom)
    ? Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(draft.zoom * 100) / 100))
    : MIN_ZOOM;
  return {
    cx: clampUnit(draft.cx, 0.5),
    cy: clampUnit(draft.cy, 0.5),
    zoom,
  };
}

/**
 * Clamp a normalized `{ x, y, w, h }` crop box strictly within `[0, 1]` with
 * `w > 0`, `h > 0`, `x + w <= 1`, and `y + h <= 1`.
 */
export function clampNormalizedFrameBox(
  box: NormalizedFrameBox,
): NormalizedFrameBox {
  const minSpan = 1 / MAX_ZOOM;
  const rawW = Number.isFinite(box.w) ? box.w : 1;
  const rawH = Number.isFinite(box.h) ? box.h : 1;
  const w = Math.min(1, Math.max(minSpan, Math.round(rawW * 1000) / 1000));
  const h = Math.min(1, Math.max(minSpan, Math.round(rawH * 1000) / 1000));
  const rawX = Number.isFinite(box.x) ? box.x : 0;
  const rawY = Number.isFinite(box.y) ? box.y : 0;
  const x = Math.min(1 - w, Math.max(0, Math.round(rawX * 1000) / 1000));
  const y = Math.min(1 - h, Math.max(0, Math.round(rawY * 1000) / 1000));
  return { x, y, w, h };
}

/** Derive a clamped `[0, 1]` crop preview box from center `(cx, cy)` and `zoom`. */
export function framingToNormalizedBox(
  framing: FramingDraft,
): NormalizedFrameBox {
  const safe = clampFramingDraft(framing);
  const span = 1 / safe.zoom;
  return clampNormalizedFrameBox({
    x: safe.cx - span / 2,
    y: safe.cy - span / 2,
    w: span,
    h: span,
  });
}

export function asWireAspect(
  aspect: CropReframeAspect,
): WireReframeAspect | null {
  return aspect === "4:5" ? null : aspect;
}

export function resolveSelectedCameraId(params: {
  readonly cameras: readonly VideoCameraResponse[];
  readonly manual: string | undefined;
  readonly initialCameraId: string | null;
}): string | null {
  const { cameras, manual, initialCameraId } = params;
  if (cameras.length === 0) return null;
  if (manual !== undefined && cameras.some((c) => c.camera_id === manual)) {
    return manual;
  }
  if (initialCameraId && cameras.some((c) => c.camera_id === initialCameraId)) {
    return initialCameraId;
  }
  return cameras[0]?.camera_id ?? null;
}

export function resolveSelectedShotId(params: {
  readonly shotIds: readonly string[];
  readonly manual: string | undefined;
  readonly initialShotId: string | null;
}): string {
  const cleanShots = params.shotIds
    .map((id) => id.trim())
    .filter((id) => id.length > 0);
  if (params.manual !== undefined) {
    return params.manual;
  }
  if (
    params.initialShotId &&
    (cleanShots.length === 0 || cleanShots.includes(params.initialShotId))
  ) {
    return params.initialShotId;
  }
  return cleanShots[0] ?? "shot-1";
}
