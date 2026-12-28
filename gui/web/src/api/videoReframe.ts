import type {
  AutoReframeResponse,
  CaptionCueResponse,
  CaptionFileResponse,
} from "../types/api.generated";
import type { SetCaptionsPayload } from "../types/documentCommands.generated";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { apiFetch } from "./http";
import { parseStartedJob } from "./videoExport";

export type {
  AutoReframeResponse,
  CaptionCueResponse,
  CaptionFileResponse,
  PixelCropResponse,
} from "../types/api.generated";

export type WireReframeAspect = "16:9" | "9:16" | "1:1";
export type CropReframeAspect = "16:9" | "9:16" | "1:1" | "4:5";
export type CaptionFormat = "ass" | "srt" | "vtt";

export type AutoReframeCameraOptions = {
  readonly projectPath: string;
  readonly cameraId: string;
  /** Look for faces in this shot only; without it, in all the camera shows of the show. */
  readonly shotId?: string | null;
  readonly aspect: CropReframeAspect;
  readonly signal?: AbortSignal;
};

export type MakeCaptionFileOptions = {
  readonly projectPath: string;
  readonly fmt: CaptionFormat;
  readonly aspect: CropReframeAspect;
  readonly highlightActiveWord: boolean;
  readonly signal?: AbortSignal;
};

export type StartAutoFrameShotsOptions = {
  readonly projectPath: string;
  readonly aspect: WireReframeAspect;
  /** Only the shots of this camera; without it, those of all. */
  readonly cameraId: string | null;
  readonly signal?: AbortSignal;
};

const AUTO_FRAME_SHOTS_PATH = "/api/video/shots/auto-frame/run";
const CAMERAS_BASE = "/api/video/cameras";
const CAPTIONS_FILE_PATH = "/api/video/captions/file";
const CAPTIONS_CUES_PATH = "/api/video/captions/cues";
const CAPTIONS_PICTURE_PATH = "/api/video/captions/picture";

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
    isFiniteNum(body.confidence)
  );
}

function isCaptionFile(body: unknown): body is CaptionFileResponse {
  return (
    isRecord(body) &&
    typeof body.fmt === "string" &&
    CAPTION_FORMATS.has(body.fmt) &&
    typeof body.aspect === "string" &&
    CROP_ASPECTS.has(body.aspect) &&
    typeof body.output_relpath === "string" &&
    body.output_relpath !== "" &&
    isFiniteNum(body.cue_count) &&
    body.cue_count > 0
  );
}

/** Compute a crop around the faces; saves nothing (`POST /api/video/cameras/{camera_id}/auto-reframe`). */
export async function autoReframeCamera(
  options: AutoReframeCameraOptions,
): Promise<AutoReframeResponse> {
  const cameraId = requireId(options.cameraId, "camera ID");
  if (!CROP_ASPECTS.has(options.aspect)) {
    throw new Error("Auto-reframe aspect must be 16:9, 9:16, 1:1, or 4:5.");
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
        ...(options.shotId ? { shot_id: options.shotId } : {}),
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

/**
 * Frames every shot around its faces, as a job that saves its crops in one step
 * (`POST /api/video/shots/auto-frame/run`).
 */
export async function startAutoFrameShots(
  options: StartAutoFrameShotsOptions,
): Promise<PipelineJobSnapshot> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(AUTO_FRAME_SHOTS_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        aspect: options.aspect,
        camera_id: options.cameraId,
      }),
      signal: options.signal,
    },
  );
  return parseStartedJob(await res.json(), "video_frame");
}

/** What an auto-frame of all shots did, in the host's words. */
export function parseAutoFrameShots(result: unknown): string {
  if (!isRecord(result) || typeof result.summary !== "string") {
    throw new Error("The host's answer about the shots was unreadable.");
  }
  return result.summary;
}

/** Write the captions to the show's export folder (`POST /api/video/captions/file`). */
export async function makeCaptionFile(
  options: MakeCaptionFileOptions,
): Promise<CaptionFileResponse> {
  const res = await apiFetch(
    options.projectPath,
    { host: withProjectPath(CAPTIONS_FILE_PATH, options.projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        fmt: options.fmt,
        aspect: options.aspect,
        highlight_active_word: options.highlightActiveWord,
      }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  if (!isCaptionFile(body)) {
    throw new Error("The host's answer about the caption file was unreadable.");
  }
  return body;
}

function isCaptionCue(value: unknown): value is CaptionCueResponse {
  return (
    isRecord(value) &&
    isFiniteNum(value.start_sec) &&
    isFiniteNum(value.end_sec) &&
    isFiniteNum(value.margin_v) &&
    Array.isArray(value.lines) &&
    value.lines.every((line) => typeof line === "string")
  );
}

export type CaptionStyleId = NonNullable<SetCaptionsPayload["style_id"]>;

/** Caption settings to see before they are saved. */
export type TriedCaptions = {
  readonly style_id: CaptionStyleId;
  readonly max_lines: number;
};

/** What one caption picture shows. */
export type CaptionPicture = Pick<CaptionCueResponse, "lines" | "margin_v"> & {
  /** Another style than the saved one. */
  readonly style_id?: CaptionStyleId;
};

/** When an export of the show has which captions (`GET /api/video/captions/cues`). */
export async function fetchCaptionCues(
  projectPath: string,
  aspect: CropReframeAspect,
  tried: TriedCaptions | null,
  signal?: AbortSignal,
): Promise<readonly CaptionCueResponse[]> {
  const settings =
    tried === null
      ? ""
      : `&style_id=${tried.style_id}&max_lines=${tried.max_lines}`;
  const res = await apiFetch(
    projectPath,
    {
      host: `${withProjectPath(CAPTIONS_CUES_PATH, projectPath)}&aspect=${encodeURIComponent(aspect)}${settings}`,
    },
    { signal, cache: "no-store" },
  );
  const body: unknown = await res.json();
  if (
    !isRecord(body) ||
    !Array.isArray(body.cues) ||
    !body.cues.every(isCaptionCue)
  ) {
    throw new Error("The caption times were unreadable.");
  }
  return body.cues;
}

/** One caption as an export draws it, see-through (`POST /api/video/captions/picture`). */
export async function drawCaptionPicture(
  projectPath: string,
  aspect: CropReframeAspect,
  { lines, margin_v, style_id }: CaptionPicture,
  signal?: AbortSignal,
): Promise<Blob> {
  const res = await apiFetch(
    projectPath,
    { host: withProjectPath(CAPTIONS_PICTURE_PATH, projectPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ aspect, lines, margin_v, style_id }),
      signal,
    },
  );
  return res.blob();
}
