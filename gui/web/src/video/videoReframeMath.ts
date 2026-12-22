import type {
  AutoReframeResponse,
  CaptionFormat,
  CropReframeAspect,
  RenderedCaptionsResponse,
  VideoCameraResponse,
  VideoCamerasSnapshot,
  WireReframeAspect,
} from "../api";
import type {
  ProgramCaptionsView,
  ProgramFramingView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";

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
export const MIN_CAPTION_LINES = 1;
export const MAX_CAPTION_LINES = 4;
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

export type CaptionSettingsDraft = {
  readonly enabled: boolean;
  readonly styleId: string;
  readonly maxLines: number;
};

/** How to write the caption file; never saved in the project. */
export type CaptionRenderOptions = {
  readonly fmt: CaptionFormat;
  readonly highlightActiveWord: boolean;
};

export type CaptionsDraft = CaptionSettingsDraft & CaptionRenderOptions;

/**
 * Values shown over what the Program holds until they are saved. Those sent while
 * offline show until the Program next changes, so a later Undo is never hidden.
 */
export type LocalEdits<T> = {
  readonly values: Partial<T>;
  readonly queued?: {
    readonly values: Partial<T>;
    readonly over: ProgramView;
  };
};
type EditsByKey<T> = Readonly<Record<string, LocalEdits<T>>>;

export function shownEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  program: ProgramView | null,
): Partial<T> {
  const own = ownGet(edits, key);
  return { ...liveQueued(own, program)?.values, ...own?.values };
}

function liveQueued<T>(
  own: LocalEdits<T> | undefined,
  program: ProgramView | null,
): LocalEdits<T>["queued"] {
  return own?.queued?.over === program ? own.queued : undefined;
}

/**
 * Lays a change over `saved` and any queued values; a value back at theirs follows
 * the project again.
 */
export function editOver<T extends object>(
  edits: EditsByKey<T>,
  key: string,
  program: ProgramView | null,
  saved: T,
  change: (cur: T) => Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  const queued = liveQueued(own, program);
  const base = { ...saved, ...queued?.values };
  const next = { ...own?.values, ...change({ ...base, ...own?.values }) };
  const values = Object.fromEntries(
    Object.entries(next).filter(
      ([field, value]) => base[field as keyof T] !== value,
    ),
  ) as Partial<T>;
  return { ...edits, [key]: { values, ...(queued ? { queued } : {}) } };
}

/** Shows `values` even where they match the project, as a save now running may change it. */
export function holdEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  values: Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  return { ...edits, [key]: { ...own, values: { ...own?.values, ...values } } };
}

/** `sent` waits offline as `values`: they show until the Program changes from `over`. */
export function queueSentEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  sent: Partial<T>,
  queued: { readonly values: Partial<T>; readonly over: ProgramView },
): EditsByKey<T> {
  const values = ownGet(dropSentEdits(edits, key, sent), key)?.values ?? {};
  return { ...edits, [key]: { values, queued } };
}

/** What stays local after `sent` reached the server: only values changed since. */
export function dropSentEdits<T>(
  edits: EditsByKey<T>,
  key: string,
  sent: Partial<T>,
): EditsByKey<T> {
  const own = ownGet(edits, key);
  if (!own) return edits;
  const left = Object.fromEntries(
    Object.entries(own.values).filter(
      ([field, value]) => sent[field as keyof T] !== value,
    ),
  ) as Partial<T>;
  return Object.keys(left).length > 0
    ? { ...edits, [key]: { values: left } }
    : omitRecordKey(edits, key);
}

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
): CropSharpness | null {
  if (!source) return null;
  const { baseW, baseH } = resolveCropBaseDimensions({
    targetAspect: aspect,
    sourceAspect: source.width / source.height,
  });
  const width = (source.width * baseW) / framing.zoom;
  const height = (source.height * baseH) / framing.zoom;
  const target = EXPORT_SIZES[aspect];
  const enlarged = target.width / width;
  return {
    crop: { width: Math.round(width), height: Math.round(height) },
    target,
    enlarged,
    soft: enlarged >= SOFT_ENLARGEMENT,
  };
}

const DEFAULT_CAPTION_PREVIEW_LINES: readonly string[] = [
  "Sample live caption preview",
];

function clampCaptionLineLimit(maxLines: number): number {
  if (!Number.isFinite(maxLines)) return MIN_CAPTION_LINES;
  return Math.min(
    MAX_CAPTION_LINES,
    Math.max(MIN_CAPTION_LINES, Math.round(maxLines)),
  );
}

function cleanCaptionLine(raw: string): string {
  return raw
    .replace(/\{[^}]*\}/g, "")
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .trim();
}

export function extractCaptionPreviewLines(
  renderedText: string | null | undefined,
  maxLines: number,
): readonly string[] {
  const lineLimit = clampCaptionLineLimit(maxLines);
  if (typeof renderedText !== "string" || renderedText.trim() === "") {
    return DEFAULT_CAPTION_PREVIEW_LINES;
  }

  const rawLines = renderedText.split(/\r?\n/);
  const hasDialogue = rawLines.some((line) =>
    line.trimStart().startsWith("Dialogue:"),
  );
  const looksLikeAss =
    hasDialogue ||
    rawLines.some((line) => {
      const t = line.trimStart();
      return (
        t.startsWith("[Script Info]") ||
        t.startsWith("[V4+ Styles]") ||
        t.startsWith("[Events]")
      );
    });

  if (looksLikeAss) {
    for (const line of rawLines) {
      if (!line.trimStart().startsWith("Dialogue:")) continue;
      const parts = line.split(",");
      if (parts.length <= 9) continue;
      const payload = parts.slice(9).join(",");
      const parsed = payload
        .replace(/\\N|\\n/g, "\n")
        .split(/\r?\n/)
        .map(cleanCaptionLine)
        .filter((entry) => entry.length > 0);
      if (parsed.length > 0) {
        return parsed.slice(0, lineLimit);
      }
    }
    return DEFAULT_CAPTION_PREVIEW_LINES;
  }

  const hasArrow = rawLines.some((line) => line.includes("-->"));
  const looksLikeTimedText =
    hasArrow ||
    rawLines.some((line) => {
      const t = line.trim();
      return (
        t === "WEBVTT" || t.startsWith("WEBVTT ") || t.startsWith("WEBVTT\t")
      );
    });

  if (looksLikeTimedText) {
    const cueLines: string[] = [];
    let inNoteBlock = false;
    let inCue = !hasArrow;
    for (const line of rawLines) {
      const trimmed = line.trim();
      if (trimmed === "") {
        inNoteBlock = false;
        if (cueLines.length > 0) break;
        if (hasArrow) inCue = false;
        continue;
      }
      if (inNoteBlock) continue;
      if (
        trimmed === "WEBVTT" ||
        trimmed.startsWith("WEBVTT ") ||
        trimmed.startsWith("WEBVTT\t") ||
        trimmed.startsWith("Kind:") ||
        trimmed.startsWith("Language:")
      ) {
        continue;
      }
      if (
        trimmed === "NOTE" ||
        trimmed.startsWith("NOTE ") ||
        trimmed.startsWith("NOTE\t")
      ) {
        inNoteBlock = true;
        continue;
      }
      if (trimmed.includes("-->")) {
        if (cueLines.length > 0) break;
        inCue = true;
        continue;
      }
      if (!inCue && /^\d+$/.test(trimmed)) {
        continue;
      }
      if (!inCue) continue;
      const cleaned = cleanCaptionLine(trimmed);
      if (cleaned.length > 0) {
        cueLines.push(cleaned);
      }
    }
    return cueLines.length > 0
      ? cueLines.slice(0, lineLimit)
      : DEFAULT_CAPTION_PREVIEW_LINES;
  }

  const plainLines = rawLines
    .map(cleanCaptionLine)
    .filter((entry) => entry.length > 0);
  return plainLines.length > 0
    ? plainLines.slice(0, lineLimit)
    : DEFAULT_CAPTION_PREVIEW_LINES;
}

export function splitHighlightWord(line: string): {
  readonly active: string;
  readonly rest: string;
} {
  const trimmed = line.trim();
  if (!trimmed) return { active: "", rest: "" };
  const match = /^(\S+)([\s\S]*)$/.exec(trimmed);
  if (!match) return { active: trimmed, rest: "" };
  return { active: match[1] ?? "", rest: match[2] ?? "" };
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

/** The saved caption settings as the panel shows them. */
export function shownCaptionSettings(
  saved: ProgramCaptionsView | null,
): CaptionSettingsDraft {
  return {
    enabled: saved?.enabled ?? DEFAULT_CAPTIONS.enabled,
    styleId: saved?.style_id ?? DEFAULT_CAPTIONS.styleId,
    maxLines: clampCaptionLineLimit(
      saved?.max_lines ?? DEFAULT_CAPTIONS.maxLines,
    ),
  };
}

export function clampNextCaptionLines(
  currentMaxLines: number,
  delta: number,
): number {
  if (!Number.isFinite(delta)) return clampCaptionLineLimit(currentMaxLines);
  return clampCaptionLineLimit(currentMaxLines + delta);
}

export const DEFAULT_FRAMING: FramingDraft = { cx: 0.5, cy: 0.5, zoom: 1 };

export const DEFAULT_CAPTIONS: CaptionSettingsDraft = {
  enabled: false,
  styleId: "default",
  maxLines: 2,
};

export const DEFAULT_CAPTION_RENDER: CaptionRenderOptions = {
  fmt: "ass",
  highlightActiveWord: false,
};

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
