import type {
  AutoReframeResponse,
  CropReframeAspect,
  RenderedCaptionsResponse,
  VideoCameraResponse,
  VideoCamerasSnapshot,
  WireReframeAspect,
} from "../api";
import type {
  ProgramFramingView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import {
  type EditsByKey,
  liveQueued,
  omitRecordKey,
  ownGet,
  shownEdits,
} from "./localEdits";

export type ReframeSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly autoResult: AutoReframeResponse | null;
  readonly renderedCaptions: RenderedCaptionsResponse | null;
};

export function buildCameraLoadSnapshot(
  prev: ReframeSnapshot | null,
  projectPath: string,
  camResp: VideoCamerasSnapshot,
): ReframeSnapshot {
  const same = prev?.projectPath === projectPath;
  return {
    projectPath,
    visible: camResp.visible && camResp.cameras.length > 0,
    cameras: camResp.visible ? camResp.cameras : [],
    autoResult: same ? prev.autoResult : null,
    renderedCaptions: same ? prev.renderedCaptions : null,
  };
}

export const MIN_ZOOM = 1;
export const MAX_ZOOM = 4;
export const MIN_CROP_SPAN = 0.02;
export const DEFAULT_SOURCE_ASPECT = 16 / 9;

export const TARGET_ASPECT_RATIOS: Readonly<Record<CropReframeAspect, number>> =
  {
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "1:1": 1,
    "4:5": 4 / 5,
  };

export function targetAspectRatio(aspect: CropReframeAspect): number {
  return TARGET_ASPECT_RATIOS[aspect];
}

type PixelSize = { readonly width: number; readonly height: number };

/** The pixels of each aspect's export preset (engines/video_export_presets.py). */
export const EXPORT_SIZES: Readonly<Record<CropReframeAspect, PixelSize>> = {
  "16:9": { width: 1920, height: 1080 },
  "9:16": { width: 1080, height: 1920 },
  "1:1": { width: 1080, height: 1080 },
  "4:5": { width: 1080, height: 1350 },
};

const EXPORT_4K: PixelSize = { width: 3840, height: 2160 };

function pixelSize(
  width: number | null | undefined,
  height: number | null | undefined,
): PixelSize | null {
  const known = (side: number | null | undefined): side is number =>
    typeof side === "number" && Number.isFinite(side) && side > 0;
  return known(width) && known(height) ? { width, height } : null;
}

/**
 * The camera's picture size after rotation, or null when no file says. The file
 * `shownFp` comes first, as one camera can hold files of different sizes.
 */
export function deriveSourceSize(
  camera: VideoCameraResponse | null | undefined,
  shownFp: string | null = null,
): PixelSize | null {
  const media = camera?.media ?? [];
  const shown = media.filter((m) => m.quick_fp === shownFp);
  for (const m of [...shown, ...media]) {
    const turned = m.rotation === 90 || m.rotation === 270;
    const size =
      pixelSize(m.display_width, m.display_height) ??
      (turned ? pixelSize(m.height, m.width) : pixelSize(m.width, m.height));
    if (size) return size;
  }
  return null;
}

export function deriveSourceAspect(
  camera: VideoCameraResponse | null | undefined,
  shownFp: string | null = null,
): number {
  const size = deriveSourceSize(camera, shownFp);
  return size ? size.width / size.height : DEFAULT_SOURCE_ASPECT;
}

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

/** A crop on screen; 4:5 is for previews and captions, and is never saved. */
export type ShownCrop = FramingDraft & { readonly aspect: CropReframeAspect };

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
  minSpan = 1 / MAX_ZOOM,
): NormalizedFrameBox {
  const safeMinSpan = Number.isFinite(minSpan)
    ? Math.min(1, Math.max(0.001, minSpan))
    : 1 / MAX_ZOOM;
  const rawW = Number.isFinite(box.w) ? box.w : 1;
  const rawH = Number.isFinite(box.h) ? box.h : 1;
  const w = Math.min(1, Math.max(safeMinSpan, Math.round(rawW * 1000) / 1000));
  const h = Math.min(1, Math.max(safeMinSpan, Math.round(rawH * 1000) / 1000));
  const rawX = Number.isFinite(box.x) ? box.x : 0;
  const rawY = Number.isFinite(box.y) ? box.y : 0;
  const maxX = Math.max(0, Math.floor((1 - w) * 1000 + 1e-9) / 1000);
  const maxY = Math.max(0, Math.floor((1 - h) * 1000 + 1e-9) / 1000);
  const x = Math.min(maxX, Math.max(0, Math.round(rawX * 1000) / 1000));
  const y = Math.min(maxY, Math.max(0, Math.round(rawY * 1000) / 1000));
  return { x, y, w, h };
}

function resolveCropBaseDimensions(options?: {
  readonly targetAspect?: CropReframeAspect;
  readonly sourceAspect?: number;
}): {
  readonly baseW: number;
  readonly baseH: number;
  readonly targetRatio: number;
  readonly sourceRatio: number;
} {
  const targetRatio = targetAspectRatio(options?.targetAspect ?? "16:9");
  const rawSource = options?.sourceAspect;
  const sourceRatio =
    typeof rawSource === "number" && Number.isFinite(rawSource) && rawSource > 0
      ? rawSource
      : DEFAULT_SOURCE_ASPECT;
  return {
    baseW: targetRatio <= sourceRatio ? targetRatio / sourceRatio : 1,
    baseH: targetRatio <= sourceRatio ? 1 : sourceRatio / targetRatio,
    targetRatio,
    sourceRatio,
  };
}

/**
 * Derive a clamped `[0, 1]` crop preview box from center `(cx, cy)`, `zoom`,
 * target aspect ratio, and source camera aspect ratio.
 */
export function framingToNormalizedBox(
  framing: FramingDraft,
  options?: {
    readonly targetAspect?: CropReframeAspect;
    readonly sourceAspect?: number;
  },
): NormalizedFrameBox {
  const safe = clampFramingDraft(framing);
  const { baseW, baseH } = resolveCropBaseDimensions(options);
  const w = Math.min(1, baseW / safe.zoom);
  const h = Math.min(1, baseH / safe.zoom);
  return clampNormalizedFrameBox(
    {
      x: safe.cx - w / 2,
      y: safe.cy - h / 2,
      w,
      h,
    },
    MIN_CROP_SPAN,
  );
}

/**
 * The aspect to auto-frame a camera for when its crop is saved for one and shown
 * in another. The smaller crop, as one as wide as the picture is always centered
 * and would lose the face in the other.
 */
export function autoFrameAspect<A extends CropReframeAspect>(
  savedAspect: A,
  shownAspect: A,
  sourceAspect: number,
): A {
  const areaOf = (targetAspect: A) => {
    const { baseW, baseH } = resolveCropBaseDimensions({
      targetAspect,
      sourceAspect,
    });
    return baseW * baseH;
  };
  return areaOf(shownAspect) < areaOf(savedAspect) ? shownAspect : savedAspect;
}

/**
 * Convert a normalized `[0, 1]` crop box back into clamped `{ cx, cy, zoom }`,
 * inverting `framingToNormalizedBox` for `(targetAspect, sourceAspect)`.
 */
export function normalizedBoxToFraming(
  box: NormalizedFrameBox,
  options?: {
    readonly targetAspect?: CropReframeAspect;
    readonly sourceAspect?: number;
  },
): FramingDraft {
  const minSpan = options ? MIN_CROP_SPAN : 1 / MAX_ZOOM;
  const clamped = clampNormalizedFrameBox(box, minSpan);
  const { baseW, baseH, targetRatio, sourceRatio } =
    resolveCropBaseDimensions(options);
  const zoomW = clamped.w > 0 ? baseW / clamped.w : MIN_ZOOM;
  const zoomH = clamped.h > 0 ? baseH / clamped.h : MIN_ZOOM;
  const dominantZoom = targetRatio <= sourceRatio ? zoomH : zoomW;
  const rawZoom =
    Math.abs(zoomW - zoomH) <= 0.05 ? dominantZoom : Math.min(zoomW, zoomH);
  return clampFramingDraft({
    cx: clamped.x + clamped.w / 2,
    cy: clamped.y + clamped.h / 2,
    zoom: Number.isFinite(rawZoom) && rawZoom > 0 ? rawZoom : MIN_ZOOM,
  });
}

/**
 * Moves a crop by a share of the picture, as a drag does. It starts from the
 * crop on screen, so it follows at once when the saved center lies past an edge.
 */
export function dragFraming(
  from: FramingDraft,
  dx: number,
  dy: number,
  options: {
    readonly targetAspect: CropReframeAspect;
    readonly sourceAspect: number;
  },
): FramingDraft {
  const { baseW, baseH } = resolveCropBaseDimensions(options);
  const along = (center: number, span: number, delta: number) => {
    if (span >= 1) return center;
    const within = (value: number) =>
      Math.min(1 - span / 2, Math.max(span / 2, value));
    return within(within(center) + delta);
  };
  return clampFramingDraft({
    cx: along(from.cx, baseW / from.zoom, dx),
    cy: along(from.cy, baseH / from.zoom, dy),
    zoom: from.zoom,
  });
}

/** From here on an export enlarges the crop enough to look soft. */
const SOFT_ENLARGEMENT = 1.25;

export type CropSharpness = {
  /** The source pixels inside the crop. */
  readonly crop: PixelSize;
  readonly target: PixelSize;
  /** How many times export enlarges them; under 1 it makes them smaller. */
  readonly enlarged: number;
  readonly soft: boolean;
};

export function cropSharpness(
  source: PixelSize | null,
  framing: FramingDraft,
  aspect: CropReframeAspect,
  target: PixelSize = EXPORT_SIZES[aspect],
): CropSharpness | null {
  if (!source) return null;
  const { baseW, baseH } = resolveCropBaseDimensions({
    targetAspect: aspect,
    sourceAspect: source.width / source.height,
  });
  const width = (source.width * baseW) / framing.zoom;
  const height = (source.height * baseH) / framing.zoom;
  const enlarged = target.width / width;
  return {
    crop: { width: Math.round(width), height: Math.round(height) },
    target,
    enlarged,
    soft: enlarged >= SOFT_ENLARGEMENT,
  };
}

/** For the YouTube 4K preset; null where the camera has no more pixels than 1080p. */
export function cropSharpness4k(
  source: PixelSize | null,
  framing: FramingDraft,
  aspect: CropReframeAspect,
): CropSharpness | null {
  return source &&
    aspect === "16:9" &&
    source.width > EXPORT_SIZES[aspect].width
    ? cropSharpness(source, framing, aspect, EXPORT_4K)
    : null;
}

export function asWireAspect(
  aspect: CropReframeAspect,
): WireReframeAspect | null {
  return aspect === "4:5" ? null : aspect;
}

export function cameraFramingScopeKey(
  projectPath: string,
  cameraId: string | null | undefined,
): string {
  return `${projectPath}\0${cameraId ?? ""}`;
}

export function savedCameraFraming(
  program: ProgramView | null | undefined,
  cameraId: string | null,
): ProgramFramingView | null {
  return (
    program?.cameras.find((cam) => cam.id === cameraId)?.framing_default ?? null
  );
}

/** The crop an export of `aspect` takes from the shot; 4:5 borrows 9:16, then 1:1. */
export function savedShotFraming(
  shot: ProgramShotView,
  aspect: CropReframeAspect,
): ProgramFramingView | null {
  const held = aspect === "4:5" ? ["9:16", "1:1"] : [aspect];
  return (
    held
      .map((want) => shot.framing.find((box) => box.aspect === want))
      .find((box) => box !== undefined) ?? null
  );
}

/** The crop a camera shows with no local edits. */
export function shownCameraCrop(saved: ProgramFramingView | null): ShownCrop {
  return saved
    ? { aspect: saved.aspect, ...clampFramingDraft(saved) }
    : { aspect: "9:16", ...DEFAULT_FRAMING };
}

/** One crop the panel can show and change: a shot's for one aspect, or the camera's. */
export type CropScope = {
  readonly cameraId: string | null;
  readonly cameraKey: string;
  readonly shotId: string | null;
  /** Where the unsaved changes to this crop are kept, apart from any other shot's. */
  readonly key: string;
  /** The crop without the unsaved changes. */
  readonly saved: ShownCrop;
  readonly crop: ShownCrop;
  /** The camera's crop, which a shot without its own shows. */
  readonly cameraCrop: ShownCrop;
  /** The shot has a crop of its own, saved or waiting offline. */
  readonly own: boolean;
};

/**
 * The crop of `shot`, or of the camera without one. The aspect is always the
 * camera's, so going from shot to shot keeps the one being worked on; `shotAspect`
 * reads another one.
 */
export function cropScope(
  edits: EditsByKey<ShownCrop>,
  program: ProgramView | null,
  projectPath: string,
  cameraId: string | null,
  shot: ProgramShotView | null,
  shotAspect?: CropReframeAspect,
): CropScope {
  const cameraKey = cameraFramingScopeKey(projectPath, cameraId);
  const savedCamera = shownCameraCrop(savedCameraFraming(program, cameraId));
  const heldCamera = {
    ...savedCamera,
    ...liveQueued(ownGet(edits, cameraKey), program)?.values,
  };
  const camera = { ...savedCamera, ...shownEdits(edits, cameraKey, program) };
  if (!shot) {
    return {
      cameraId,
      cameraKey,
      shotId: null,
      key: cameraKey,
      saved: savedCamera,
      crop: camera,
      cameraCrop: camera,
      own: false,
    };
  }
  const aspect = shotAspect ?? camera.aspect;
  const key = `${cameraKey}\0${shot.id}\0${aspect}`;
  const box = savedShotFraming(shot, aspect);
  const cameraCrop = { ...heldCamera, aspect };
  const saved = { ...cameraCrop, ...(box ? clampFramingDraft(box) : {}) };
  const queued = liveQueued(ownGet(edits, key), program);
  return {
    cameraId,
    cameraKey,
    shotId: shot.id,
    key,
    saved,
    crop: { ...saved, ...shownEdits(edits, key, program) },
    cameraCrop,
    own: box !== null || queued !== undefined,
  };
}

/** True when a crop box, once clamped, is the crop on screen. */
export function isSameCrop(
  box: (FramingDraft & { readonly aspect: string }) | null,
  shown: ShownCrop,
): boolean {
  if (box?.aspect !== shown.aspect) return false;
  const { cx, cy, zoom } = clampFramingDraft(box);
  return cx === shown.cx && cy === shown.cy && zoom === shown.zoom;
}

export type EchoFocusPending = {
  readonly projectPath: string;
  readonly expected: string | null;
};

export function syncEchoedFocus(params: {
  readonly projectPath: string;
  readonly normalizedInitial: string | null;
  readonly prevByPath: Readonly<Record<string, string | null>>;
  readonly setPrevByPath: (
    updater: (
      prev: Readonly<Record<string, string | null>>,
    ) => Readonly<Record<string, string | null>>,
  ) => void;
  readonly pendingEcho: EchoFocusPending | null;
  readonly setPendingEcho: (next: EchoFocusPending | null) => void;
  readonly selectedByPath: Readonly<Record<string, string>>;
  readonly setSelectedByPath: (
    updater: (
      prev: Readonly<Record<string, string>>,
    ) => Readonly<Record<string, string>>,
  ) => void;
}): void {
  const {
    projectPath,
    normalizedInitial,
    prevByPath,
    setPrevByPath,
    pendingEcho,
    setPendingEcho,
    selectedByPath,
    setSelectedByPath,
  } = params;
  const hasSeen = Object.hasOwn(prevByPath, projectPath);
  const prevVal = ownGet(prevByPath, projectPath) ?? null;
  if (hasSeen && prevVal === normalizedInitial) return;
  setPrevByPath((prev) => ({ ...prev, [projectPath]: normalizedInitial }));
  const isOwnEcho =
    pendingEcho !== null &&
    pendingEcho.projectPath === projectPath &&
    pendingEcho.expected === normalizedInitial;
  if (isOwnEcho) {
    setPendingEcho(null);
  } else if (hasSeen) {
    if (pendingEcho?.projectPath === projectPath) setPendingEcho(null);
    if (Object.hasOwn(selectedByPath, projectPath)) {
      setSelectedByPath((prev) => omitRecordKey(prev, projectPath));
    }
  }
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

/** The picked or focused shot while the camera still has it; null is the shot at the playhead. */
export function resolveSelectedShotId(params: {
  readonly shots: readonly ProgramShotView[];
  readonly manual: string | undefined;
  readonly initialShotId: string | null;
}): string | null {
  const wanted = params.manual ?? params.initialShotId;
  return params.shots.some((shot) => shot.id === wanted)
    ? (wanted ?? null)
    : null;
}

export const DEFAULT_FRAMING: FramingDraft = { cx: 0.5, cy: 0.5, zoom: 1 };

export function resolveAppliedAutoBox(
  result: {
    readonly aspect: string;
    readonly cx: number;
    readonly cy: number;
    readonly zoom: number;
  },
  requestedWire: WireReframeAspect | null,
): {
  readonly framing: FramingDraft;
  readonly box: {
    readonly aspect: WireReframeAspect;
    readonly cx: number;
    readonly cy: number;
    readonly zoom: number;
  } | null;
} {
  const framing = clampFramingDraft({
    cx: result.cx,
    cy: result.cy,
    zoom: result.zoom,
  });
  const aspect =
    result.aspect === "16:9" ||
    result.aspect === "9:16" ||
    result.aspect === "1:1"
      ? result.aspect
      : requestedWire;
  return {
    framing,
    box: aspect !== null ? { aspect, ...framing } : null,
  };
}

export function stepFramingCenter(
  cur: FramingDraft,
  dx: number,
  dy: number,
): FramingDraft {
  return clampFramingDraft({
    cx: cur.cx + (Number.isFinite(dx) ? dx : 0),
    cy: cur.cy + (Number.isFinite(dy) ? dy : 0),
    zoom: cur.zoom,
  });
}

export function stepFramingZoom(
  cur: FramingDraft,
  deltaZoom: number,
): FramingDraft {
  if (!Number.isFinite(deltaZoom)) return cur;
  return clampFramingDraft({
    cx: cur.cx,
    cy: cur.cy,
    zoom: cur.zoom + deltaZoom,
  });
}
