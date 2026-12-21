import type {
  AutoReframeResponse,
  CaptionFormat,
  CaptionsConfigResponse,
  CropReframeAspect,
  ReframeUpdateResponse,
  RenderedCaptionsResponse,
  VideoCameraResponse,
  VideoCamerasSnapshot,
  WireReframeAspect,
} from "../api";

export type ReframeSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly lastUpdate: ReframeUpdateResponse | null;
  readonly autoResult: AutoReframeResponse | null;
  readonly savedCaptions: CaptionsConfigResponse | null;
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
    lastUpdate: same ? prev.lastUpdate : null,
    autoResult: same ? prev.autoResult : null,
    savedCaptions: same ? prev.savedCaptions : null,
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

export function deriveSourceAspect(
  camera: VideoCameraResponse | null | undefined,
): number {
  const media = camera?.media;
  if (!media) return DEFAULT_SOURCE_ASPECT;
  for (const m of media) {
    if (
      typeof m.display_width === "number" &&
      typeof m.display_height === "number" &&
      Number.isFinite(m.display_width) &&
      Number.isFinite(m.display_height) &&
      m.display_width > 0 &&
      m.display_height > 0
    ) {
      return m.display_width / m.display_height;
    }
    if (
      typeof m.width === "number" &&
      typeof m.height === "number" &&
      Number.isFinite(m.width) &&
      Number.isFinite(m.height) &&
      m.width > 0 &&
      m.height > 0
    ) {
      return m.rotation === 90 || m.rotation === 270
        ? m.height / m.width
        : m.width / m.height;
    }
  }
  return DEFAULT_SOURCE_ASPECT;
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

export function resolveSavedCameraFraming(
  camera: VideoCameraResponse | null | undefined,
): {
  readonly aspect: CropReframeAspect;
  readonly framing: FramingDraft;
} | null {
  const saved = camera?.framing_default;
  if (!saved) return null;
  if (
    saved.aspect !== "16:9" &&
    saved.aspect !== "9:16" &&
    saved.aspect !== "1:1"
  ) {
    return null;
  }
  return {
    aspect: saved.aspect,
    framing: clampFramingDraft({
      cx: saved.cx,
      cy: saved.cy,
      zoom: saved.zoom,
    }),
  };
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

export function patchCameraFramingDefault(
  cameras: readonly VideoCameraResponse[],
  cameraId: string,
  framing: NonNullable<VideoCameraResponse["framing_default"]> | null,
): readonly VideoCameraResponse[] {
  if (!cameras.some((cam) => cam.camera_id === cameraId)) {
    return cameras;
  }
  return cameras.map((cam) =>
    cam.camera_id === cameraId ? { ...cam, framing_default: framing } : cam,
  );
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

/**
 * Overlay persisted server `program.captions` (`enabled`, `style_id`, clamped
 * `max_lines`) onto `base` while preserving local-only render fields (`fmt`,
 * `highlightActiveWord`).
 */
export function hydrateCaptionsDraft(
  saved: CaptionsConfigResponse | null | undefined,
  base: CaptionsDraft,
): CaptionsDraft {
  if (!saved) return base;
  const cleanStyle =
    typeof saved.style_id === "string" ? saved.style_id.trim() : "";
  return {
    ...base,
    enabled: saved.enabled,
    styleId: cleanStyle || base.styleId,
    maxLines: clampCaptionLineLimit(saved.max_lines),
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

export const DEFAULT_CAPTIONS: CaptionsDraft = {
  enabled: true,
  styleId: "default",
  maxLines: 2,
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

export function patchCaptionsOverrideMap(
  prev: Readonly<Record<string, CaptionsDraft>>,
  projectPath: string,
  saved: CaptionsConfigResponse,
  defaults: CaptionsDraft,
): Readonly<Record<string, CaptionsDraft>> {
  const nextOverride = nextCaptionsAfterSave(
    ownGet(prev, projectPath),
    saved,
    defaults,
  );
  return nextOverride === null
    ? omitRecordKey(prev, projectPath)
    : { ...prev, [projectPath]: nextOverride };
}

/**
 * Reconcile local caption draft state after `configureVideoCaptions` succeeds:
 * drops the override when local-only render fields match `defaults` so
 * `savedCaptions` becomes the single source of truth, otherwise keeps only the
 * local-only fields layered over `saved`.
 */
export function nextCaptionsAfterSave(
  currentOverride: CaptionsDraft | undefined,
  saved: CaptionsConfigResponse,
  defaults: CaptionsDraft,
): CaptionsDraft | null {
  if (
    !currentOverride ||
    (currentOverride.fmt === defaults.fmt &&
      currentOverride.highlightActiveWord === defaults.highlightActiveWord)
  ) {
    return null;
  }
  return hydrateCaptionsDraft(saved, {
    ...defaults,
    fmt: currentOverride.fmt,
    highlightActiveWord: currentOverride.highlightActiveWord,
  });
}
