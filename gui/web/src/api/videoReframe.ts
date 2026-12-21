import type {
  AutoReframeResponse,
  CaptionsConfigResponse,
  ReframeUpdateResponse,
  RenderedCaptionsResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  AutoReframeResponse,
  CaptionsConfigResponse,
  PixelCropResponse,
  ReframeUpdateResponse,
  RenderedCaptionsResponse,
} from "../types/api.generated";

export type WireReframeAspect = "16:9" | "9:16" | "1:1";
export type CropReframeAspect = "16:9" | "9:16" | "1:1" | "4:5";
export type CaptionFormat = "ass" | "srt" | "vtt";

export type FrameBoxPayload = {
  readonly aspect: WireReframeAspect;
  readonly cx: number;
  readonly cy: number;
  readonly zoom: number;
};

export type SetCameraReframeOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly framing: FrameBoxPayload | null;
  readonly signal?: AbortSignal;
};

export type SetShotReframeOptions = {
  readonly projectPath: string;
  readonly shotId: string;
  readonly framing:
    | FrameBoxPayload
    | Readonly<Partial<Record<WireReframeAspect, FrameBoxPayload>>>
    | null;
  readonly aspect?: WireReframeAspect | null;
  readonly signal?: AbortSignal;
};

export type AutoReframeCameraOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly aspect: CropReframeAspect;
  readonly applyToCamera: boolean;
  readonly signal?: AbortSignal;
};

export type ConfigureVideoCaptionsOptions = {
  readonly projectPath: string;
  readonly enabled: boolean;
  readonly styleId?: string | null;
  readonly maxLines?: number | null;
  readonly signal?: AbortSignal;
};

export type RenderVideoCaptionsOptions = {
  readonly projectPath: string;
  readonly fmt?: CaptionFormat;
  readonly aspect?: CropReframeAspect;
  readonly width?: number | null;
  readonly height?: number | null;
  readonly highlightActiveWord?: boolean;
  readonly signal?: AbortSignal;
};

const CAMERAS_BASE = "/api/video/cameras";
const SHOTS_BASE = "/api/video/shots";
const CAPTIONS_CONFIG_PATH = "/api/video/captions/config";
const CAPTIONS_RENDER_PATH = "/api/video/captions/render";

const WIRE_ASPECTS = new Set<string>(["16:9", "9:16", "1:1"]);
const CROP_ASPECTS = new Set<string>(["16:9", "9:16", "1:1", "4:5"]);
const CAPTION_FORMATS = new Set<string>(["ass", "srt", "vtt"]);

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireId(value: string, label: string): string {
  const clean = value.trim();
  if (!clean) {
    throw new Error(`A valid ${label} is required.`);
  }
  return clean;
}

function withProjectPath(base: string, projectPath: string): string {
  const clean = requireProjectPath(projectPath);
  return `${base}?path=${encodeURIComponent(clean)}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isFiniteNum(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function validateFrameBox(box: FrameBoxPayload): FrameBoxPayload {
  if (!WIRE_ASPECTS.has(box.aspect)) {
    throw new Error("Framing aspect must be 16:9, 9:16, or 1:1.");
  }
  if (!isFiniteNum(box.cx) || box.cx < 0 || box.cx > 1) {
    throw new Error("Horizontal framing center must be between 0 and 1.");
  }
  if (!isFiniteNum(box.cy) || box.cy < 0 || box.cy > 1) {
    throw new Error("Vertical framing center must be between 0 and 1.");
  }
  if (!isFiniteNum(box.zoom) || box.zoom < 1) {
    throw new Error("Framing zoom must be at least 1.");
  }
  return {
    aspect: box.aspect,
    cx: box.cx,
    cy: box.cy,
    zoom: box.zoom,
  };
}

function isValidReframeUpdate(body: unknown): body is ReframeUpdateResponse {
  return (
    isRecord(body) &&
    (body.target_kind === "camera" || body.target_kind === "shot") &&
    typeof body.target_id === "string" &&
    body.target_id.trim().length > 0 &&
    (body.aspect === undefined ||
      body.aspect === null ||
      typeof body.aspect === "string") &&
    (body.cx === undefined || body.cx === null || isFiniteNum(body.cx)) &&
    (body.cy === undefined || body.cy === null || isFiniteNum(body.cy)) &&
    (body.zoom === undefined || body.zoom === null || isFiniteNum(body.zoom)) &&
    (body.cleared === undefined || typeof body.cleared === "boolean")
  );
}

function isValidPixelCrop(value: unknown): boolean {
  return (
    isRecord(value) &&
    isFiniteNum(value.x) &&
    isFiniteNum(value.y) &&
    isFiniteNum(value.width) &&
    value.width > 0 &&
    isFiniteNum(value.height) &&
    value.height > 0
  );
}

function isValidAutoReframe(body: unknown): body is AutoReframeResponse {
  return (
    isRecord(body) &&
    typeof body.camera_id === "string" &&
    body.camera_id.trim().length > 0 &&
    typeof body.aspect === "string" &&
    isFiniteNum(body.cx) &&
    isFiniteNum(body.cy) &&
    isFiniteNum(body.zoom) &&
    typeof body.source === "string" &&
    isValidPixelCrop(body.pixel_crop) &&
    isFiniteNum(body.sampled_frames) &&
    isFiniteNum(body.face_frames) &&
    isFiniteNum(body.face_count_median) &&
    typeof body.split_recommended === "boolean" &&
    isFiniteNum(body.outlier_count) &&
    isFiniteNum(body.confidence) &&
    typeof body.applied === "boolean"
  );
}

function isValidCaptionsConfig(body: unknown): body is CaptionsConfigResponse {
  return (
    isRecord(body) &&
    typeof body.enabled === "boolean" &&
    (body.style_id === undefined ||
      body.style_id === null ||
      typeof body.style_id === "string") &&
    isFiniteNum(body.max_lines) &&
    Number.isInteger(body.max_lines) &&
    body.max_lines >= 1
  );
}

function isValidRenderedCaptions(
  body: unknown,
): body is RenderedCaptionsResponse {
  return (
    isRecord(body) &&
    typeof body.fmt === "string" &&
    CAPTION_FORMATS.has(body.fmt) &&
    typeof body.aspect === "string" &&
    CROP_ASPECTS.has(body.aspect) &&
    isFiniteNum(body.width) &&
    body.width > 0 &&
    isFiniteNum(body.height) &&
    body.height > 0 &&
    typeof body.highlight_active_word === "boolean" &&
    isFiniteNum(body.cue_count) &&
    body.cue_count >= 0 &&
    isFiniteNum(body.word_count) &&
    body.word_count >= 0 &&
    typeof body.captions_digest === "string" &&
    typeof body.text === "string"
  );
}

/** Set or clear per-camera default reframe (`PUT /api/video/cameras/{camera_id}/reframe`). */
export async function setCameraReframe(
  options: SetCameraReframeOptions,
): Promise<ReframeUpdateResponse> {
  const cameraId = requireId(options.cameraId, "camera ID");
  const framing = options.framing ? validateFrameBox(options.framing) : null;
  const res = await apiFetch(
    options.projectPath,
    {
      host: withProjectPath(
        `${CAMERAS_BASE}/${encodeURIComponent(cameraId)}/reframe`,
        options.projectPath,
      ),
    },
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ framing }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidReframeUpdate(body)) {
    throw new Error("The camera reframe response was unreadable.");
  }
  return body;
}

/** Set or clear per-shot reframe (`PUT /api/video/shots/{shot_id}/reframe`). */
export async function setShotReframe(
  options: SetShotReframeOptions,
): Promise<ReframeUpdateResponse> {
  const shotId = requireId(options.shotId, "shot ID");
  let framingPayload: Record<string, unknown> | null = null;
  if (options.framing !== null) {
    const maybeBox = options.framing as Partial<FrameBoxPayload>;
    if (typeof maybeBox.aspect === "string") {
      framingPayload = validateFrameBox(maybeBox as FrameBoxPayload);
    } else {
      const entries = Object.entries(options.framing);
      if (entries.length === 0) {
        throw new Error("At least one aspect framing entry is required.");
      }
      const mapOut: Record<string, FrameBoxPayload> = {};
      for (const [aspectKey, entry] of entries) {
        if (!WIRE_ASPECTS.has(aspectKey) || !entry) {
          throw new Error("Framing aspect must be 16:9, 9:16, or 1:1.");
        }
        const validated = validateFrameBox(entry);
        if (validated.aspect !== aspectKey) {
          throw new Error("Framing entry aspect must match its aspect key.");
        }
        mapOut[aspectKey] = validated;
      }
      framingPayload = mapOut;
    }
  }
  if (
    options.aspect !== undefined &&
    options.aspect !== null &&
    !WIRE_ASPECTS.has(options.aspect)
  ) {
    throw new Error("Framing aspect must be 16:9, 9:16, or 1:1.");
  }
  const payload: Record<string, unknown> = { framing: framingPayload };
  if (options.aspect !== undefined) {
    payload.aspect = options.aspect;
  }
  const res = await apiFetch(
    options.projectPath,
    {
      host: withProjectPath(
        `${SHOTS_BASE}/${encodeURIComponent(shotId)}/reframe`,
        options.projectPath,
      ),
    },
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidReframeUpdate(body)) {
    throw new Error("The shot reframe response was unreadable.");
  }
  return body;
}

/** Run host auto-reframe preview or apply (`POST /api/video/cameras/{camera_id}/auto-reframe`). */
export async function autoReframeCamera(
  options: AutoReframeCameraOptions,
): Promise<AutoReframeResponse> {
  const cameraId = requireId(options.cameraId, "camera ID");
  if (!CROP_ASPECTS.has(options.aspect)) {
    throw new Error("Auto-reframe aspect must be 16:9, 9:16, 1:1, or 4:5.");
  }
  if (options.applyToCamera && !WIRE_ASPECTS.has(options.aspect)) {
    throw new Error(
      "Applying auto-reframe to camera requires 16:9, 9:16, or 1:1.",
    );
  }
  const res = await apiFetch(
    options.projectPath,
    {
      host: withProjectPath(
        `${CAMERAS_BASE}/${encodeURIComponent(cameraId)}/auto-reframe`,
        options.projectPath,
      ),
    },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        aspect: options.aspect,
        apply_to_camera: options.applyToCamera,
      }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidAutoReframe(body)) {
    throw new Error("The auto-reframe result was unreadable.");
  }
  return body;
}

async function readCaptionsConfigResponse(
  res: Response,
): Promise<CaptionsConfigResponse> {
  const body: unknown = await res.json();
  if (!isValidCaptionsConfig(body)) {
    throw new Error("The captions configuration response was unreadable.");
  }
  return body;
}

/** Read persisted project caption settings (`GET /api/video/captions/config`). */
export async function fetchVideoCaptionsConfig(
  projectPath: string,
  signal?: AbortSignal,
): Promise<CaptionsConfigResponse> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(CAPTIONS_CONFIG_PATH, projectPath) },
    { signal, cache: "no-store" },
  );
  return readCaptionsConfigResponse(res);
}

/** Persist project caption settings (`PUT /api/video/captions/config`). */
export async function configureVideoCaptions(
  options: ConfigureVideoCaptionsOptions,
): Promise<CaptionsConfigResponse> {
  if (
    options.maxLines !== undefined &&
    options.maxLines !== null &&
    (!Number.isInteger(options.maxLines) || options.maxLines < 1)
  ) {
    throw new Error("Maximum caption lines must be at least 1.");
  }
  const cleanStyle =
    options.styleId === undefined
      ? undefined
      : options.styleId === null
        ? null
        : options.styleId.trim() || null;

  const payload: Record<string, unknown> = {
    enabled: options.enabled,
  };
  if (cleanStyle !== undefined) {
    payload.style_id = cleanStyle;
  }
  if (options.maxLines !== undefined) {
    payload.max_lines = options.maxLines;
  }

  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(CAPTIONS_CONFIG_PATH, options.projectPath) },
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  return readCaptionsConfigResponse(res);
}

/** Render project captions (`POST /api/video/captions/render`). */
export async function renderVideoCaptions(
  options: RenderVideoCaptionsOptions,
): Promise<RenderedCaptionsResponse> {
  const fmt = options.fmt ?? "ass";
  const aspect = options.aspect ?? "16:9";
  if (!CAPTION_FORMATS.has(fmt)) {
    throw new Error("Caption format must be ass, srt, or vtt.");
  }
  if (!CROP_ASPECTS.has(aspect)) {
    throw new Error("Caption aspect must be 16:9, 9:16, 1:1, or 4:5.");
  }
  const payload: Record<string, unknown> = {
    fmt,
    aspect,
    highlight_active_word: options.highlightActiveWord ?? false,
  };
  if (options.width !== undefined) payload.width = options.width;
  if (options.height !== undefined) payload.height = options.height;

  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(CAPTIONS_RENDER_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isValidRenderedCaptions(body)) {
    throw new Error("The rendered captions result was unreadable.");
  }
  return body;
}
