import type {
  OverlayCopyResponse,
  OverlayEntryResponse,
  OverlayFileResponse,
  OverlayFrameBoxResponse,
  OverlayLayoutItemResponse,
  OverlayLayoutPlanResponse,
  OverlayListResponse,
  OverlayRectResponse,
} from "../types/api.generated";
import { withAbortTimeout } from "../utils/abortTimeout";
import { apiFetch, HOST_KEY } from "./http";
import { HOST_PICKER_TIMEOUT_MS } from "./project";

export type {
  OverlayEntryResponse,
  OverlayFrameBoxResponse,
  OverlayLayoutItemResponse,
  OverlayLayoutPlanResponse,
  OverlayListResponse,
  OverlayRectResponse,
} from "../types/api.generated";

export type OverlayKindWire = OverlayEntryResponse["kind"];
export type OverlayCanvasAspect = NonNullable<OverlayListResponse["aspect"]>;
export type OverlayWireAspect = OverlayFrameBoxResponse["aspect"];
export type LowerThirdAlignWire = NonNullable<OverlayEntryResponse["align"]>;
export type OverlayFitModeWire = "contain" | "cover";

export type FetchVideoOverlaysOptions = {
  readonly projectPath: string;
  readonly aspect?: OverlayCanvasAspect;
  readonly width?: number;
  readonly height?: number;
  readonly signal?: AbortSignal;
};

export type PlanVideoOverlayLayoutOptions = {
  readonly projectPath: string;
  readonly tSec?: number;
  readonly aspect?: OverlayCanvasAspect;
  readonly width?: number;
  readonly height?: number;
  readonly phoneSingleRow?: boolean;
  readonly dropPhoneConflicts?: boolean;
  readonly fitMode?: OverlayFitModeWire;
  readonly signal?: AbortSignal;
};

const OVERLAYS_PATH = "/api/video/overlays";
const LAYOUT_PATH = "/api/video/overlays/layout";

const OVERLAY_KINDS = new Set<string>(["broll", "still", "lower_third"]);
const CANVAS_ASPECTS = new Set<string>(["16:9", "9:16", "1:1", "4:5"]);
const WIRE_ASPECTS = new Set<string>(["16:9", "9:16", "1:1"]);
const ALIGNMENTS = new Set<string>(["left", "center", "right"]);
const FIT_MODES = new Set<string>(["contain", "cover"]);

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireCanvasAspect(aspect: string): OverlayCanvasAspect {
  if (!CANVAS_ASPECTS.has(aspect)) {
    throw new Error(`Unsupported overlay aspect: ${aspect}`);
  }
  return aspect as OverlayCanvasAspect;
}

const DEFAULT_CANVAS_DIMS: Readonly<
  Record<OverlayCanvasAspect, readonly [number, number]>
> = {
  "16:9": [1920, 1080],
  "9:16": [1080, 1920],
  "1:1": [1080, 1080],
  "4:5": [1080, 1350],
};

function requirePositiveInt(value: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new Error(`${label} must be a positive whole number.`);
  }
  return value;
}

function resolveCanvasDims(
  aspectInput: string | undefined,
  widthInput: number | undefined,
  heightInput: number | undefined,
): {
  readonly aspect: OverlayCanvasAspect;
  readonly width: number;
  readonly height: number;
} {
  const aspect = requireCanvasAspect(aspectInput ?? "16:9");
  const [defaultWidth, defaultHeight] = DEFAULT_CANVAS_DIMS[aspect];
  const width = requirePositiveInt(widthInput ?? defaultWidth, "Canvas width");
  const height = requirePositiveInt(
    heightInput ?? defaultHeight,
    "Canvas height",
  );
  return { aspect, width, height };
}

function withProjectPath(base: string, cleanPath: string): string {
  return `${base}?path=${encodeURIComponent(cleanPath)}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isFiniteNum(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isTextOrNone(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}

function isValidFrameBox(value: unknown): value is OverlayFrameBoxResponse {
  return (
    isRecord(value) &&
    typeof value.aspect === "string" &&
    WIRE_ASPECTS.has(value.aspect) &&
    isFiniteNum(value.cx) &&
    isFiniteNum(value.cy) &&
    isFiniteNum(value.zoom)
  );
}

function isValidClip(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value.quick_fp === "string" &&
    isFiniteNum(value.width) &&
    isFiniteNum(value.height) &&
    isFiniteNum(value.duration_sec)
  );
}

function isValidOverlayEntry(value: unknown): value is OverlayEntryResponse {
  if (
    !isRecord(value) ||
    typeof value.id !== "string" ||
    typeof value.kind !== "string" ||
    !OVERLAY_KINDS.has(value.kind) ||
    !isFiniteNum(value.start_sec) ||
    !isFiniteNum(value.end_sec) ||
    !isFiniteNum(value.duration_sec) ||
    typeof value.ref !== "string" ||
    !isFiniteNum(value.z)
  ) {
    return false;
  }
  if (
    !isTextOrNone(value.media_path) ||
    (value.clip != null && !isValidClip(value.clip)) ||
    !isTextOrNone(value.name) ||
    !isTextOrNone(value.subtitle) ||
    (value.source_start !== undefined && !isFiniteNum(value.source_start)) ||
    (value.align !== undefined &&
      (typeof value.align !== "string" || !ALIGNMENTS.has(value.align)))
  ) {
    return false;
  }
  if (value.framing !== undefined && value.framing !== null) {
    if (!isRecord(value.framing)) return false;
    for (const [k, box] of Object.entries(value.framing)) {
      if (!WIRE_ASPECTS.has(k) || !isValidFrameBox(box)) return false;
    }
  }
  return true;
}

function isValidOverlayRect(value: unknown): value is OverlayRectResponse {
  return (
    isRecord(value) &&
    isFiniteNum(value.x) &&
    isFiniteNum(value.y) &&
    isFiniteNum(value.width) &&
    isFiniteNum(value.height)
  );
}

function isValidLayoutItem(value: unknown): value is OverlayLayoutItemResponse {
  return (
    isRecord(value) &&
    typeof value.overlay_id === "string" &&
    typeof value.kind === "string" &&
    OVERLAY_KINDS.has(value.kind) &&
    typeof value.ref === "string" &&
    isFiniteNum(value.row) &&
    isFiniteNum(value.start_sec) &&
    isFiniteNum(value.end_sec) &&
    isFiniteNum(value.z_index) &&
    isFiniteNum(value.alpha) &&
    isValidOverlayRect(value.rect) &&
    isTextOrNone(value.display_name) &&
    isTextOrNone(value.subtitle)
  );
}

function isValidCountsByKind(value: unknown): boolean {
  if (!isRecord(value)) return false;
  return Object.values(value).every((count) => isFiniteNum(count));
}

function parseOverlayListResponse(body: unknown): OverlayListResponse {
  if (!isRecord(body) || typeof body.visible !== "boolean") {
    throw new Error("Invalid video overlays response.");
  }
  const optionalBad =
    (body.overlays !== undefined &&
      (!Array.isArray(body.overlays) ||
        !body.overlays.every(isValidOverlayEntry))) ||
    (body.total_count !== undefined && !isFiniteNum(body.total_count)) ||
    (body.counts_by_kind !== undefined &&
      !isValidCountsByKind(body.counts_by_kind)) ||
    (body.aspect !== undefined &&
      (typeof body.aspect !== "string" || !CANVAS_ASPECTS.has(body.aspect))) ||
    (body.width !== undefined && !isFiniteNum(body.width)) ||
    (body.height !== undefined && !isFiniteNum(body.height)) ||
    (body.overlays_digest !== undefined &&
      typeof body.overlays_digest !== "string");
  if (optionalBad) {
    throw new Error("Invalid video overlays response.");
  }
  if (!body.visible) {
    return {
      visible: false,
      overlays: [],
      total_count: 0,
      counts_by_kind: {},
      aspect: (body.aspect as OverlayCanvasAspect | undefined) ?? "16:9",
      width: (body.width as number | undefined) ?? 1920,
      height: (body.height as number | undefined) ?? 1080,
      overlays_digest: (body.overlays_digest as string | undefined) ?? "",
    };
  }
  if (
    !Array.isArray(body.overlays) ||
    !isFiniteNum(body.total_count) ||
    !isRecord(body.counts_by_kind) ||
    typeof body.aspect !== "string" ||
    !isFiniteNum(body.width) ||
    !isFiniteNum(body.height) ||
    typeof body.overlays_digest !== "string"
  ) {
    throw new Error("Invalid video overlays response.");
  }
  return body as OverlayListResponse;
}

function parseOverlayLayoutPlanResponse(
  body: unknown,
): OverlayLayoutPlanResponse {
  if (
    !isRecord(body) ||
    !isFiniteNum(body.t_sec) ||
    typeof body.aspect !== "string" ||
    !CANVAS_ASPECTS.has(body.aspect) ||
    !isFiniteNum(body.width) ||
    !isFiniteNum(body.height) ||
    typeof body.phone_single_row !== "boolean" ||
    !isFiniteNum(body.active_count) ||
    !Array.isArray(body.items) ||
    !body.items.every(isValidLayoutItem) ||
    typeof body.overlays_digest !== "string"
  ) {
    throw new Error("Invalid video overlay layout response.");
  }
  return body as unknown as OverlayLayoutPlanResponse;
}

/**
 * Fetch host-only video overlays for an episode.
 */
export async function fetchVideoOverlays(
  options: FetchVideoOverlaysOptions,
): Promise<OverlayListResponse> {
  const clean = requireProjectPath(options.projectPath);
  const { aspect, width, height } = resolveCanvasDims(
    options.aspect,
    options.width,
    options.height,
  );
  const url = `${withProjectPath(OVERLAYS_PATH, clean)}&aspect=${encodeURIComponent(aspect)}&width=${width}&height=${height}`;
  const res = await apiFetch(clean, { host: url }, { signal: options.signal });
  const body: unknown = await res.json();
  return parseOverlayListResponse(body);
}

/**
 * Preview active video overlays and computed rectangles at timestamp `tSec`.
 */
export async function planVideoOverlayLayout(
  options: PlanVideoOverlayLayoutOptions,
): Promise<OverlayLayoutPlanResponse> {
  const clean = requireProjectPath(options.projectPath);
  const tSec = options.tSec ?? 0;
  if (!Number.isFinite(tSec) || tSec < 0) {
    throw new Error("Preview timestamp must be zero or greater.");
  }
  const fitMode = options.fitMode ?? "cover";
  if (!FIT_MODES.has(fitMode)) {
    throw new Error(`Unsupported fit mode: ${fitMode}`);
  }
  const { aspect, width, height } = resolveCanvasDims(
    options.aspect,
    options.width,
    options.height,
  );

  const payload: Record<string, unknown> = {
    t_sec: tSec,
    aspect,
    width,
    height,
    phone_single_row: options.phoneSingleRow === true,
    drop_phone_conflicts: options.dropPhoneConflicts === true,
    fit_mode: fitMode,
  };

  const res = await apiFetch(
    clean,
    { host: withProjectPath(LAYOUT_PATH, clean) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseOverlayLayoutPlanResponse(body);
}

/** One overlay alone in the frame, as an export draws it (`GET /api/video/overlays/{id}/picture`). */
export async function drawOverlayPicture(
  projectPath: string,
  overlayId: string,
  aspect: NonNullable<OverlayListResponse["aspect"]>,
  /** How far into the overlay, for a clip that moves. */
  atSec: number,
  signal?: AbortSignal,
): Promise<Blob> {
  const clean = requireProjectPath(projectPath);
  const base = `${OVERLAYS_PATH}/${encodeURIComponent(overlayId)}/picture`;
  const url = `${withProjectPath(base, clean)}&aspect=${encodeURIComponent(aspect)}&at_sec=${atSec}`;
  const res = await apiFetch(
    clean,
    { host: url },
    { signal, cache: "no-store" },
  );
  return res.blob();
}

/** The kinds of overlay that show a file. */
export type OverlayMediaKind = OverlayFileResponse["kind"];

/** A picture or video on this computer. Nothing has copied it yet. */
export type OverlayFileChoice = {
  readonly path: string;
  readonly kind: OverlayMediaKind;
  /** A picture has none. */
  readonly durationSec: number | null;
};

export type OverlayPickResult =
  | { readonly chosen: OverlayFileChoice }
  | { readonly cancelled: true }
  | { readonly unavailable: true };

function isMediaKind(value: unknown): value is OverlayMediaKind {
  return value === "broll" || value === "still";
}

/**
 * Asks for the picture or video of an overlay in the file window of the computer that
 * runs the Studio (`POST /api/video/overlays/pick`), of one *kind* or of either.
 */
export function pickOverlayFile(
  kind?: OverlayMediaKind,
): Promise<OverlayPickResult> {
  return withAbortTimeout<OverlayPickResult>(
    HOST_PICKER_TIMEOUT_MS,
    "The file window did not answer.",
    async (signal) => {
      const res = await apiFetch(
        HOST_KEY,
        { host: `${OVERLAYS_PATH}/pick` },
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(kind ? { kind } : {}),
          signal,
        },
      );
      const body: unknown = await res.json();
      if (isRecord(body)) {
        if (body.unavailable === true) return { unavailable: true };
        if (body.cancelled === true) return { cancelled: true };
        const { path, kind: found, duration_sec: seconds } = body;
        if (
          typeof path === "string" &&
          isMediaKind(found) &&
          (seconds === null || isFiniteNum(seconds))
        ) {
          return { chosen: { path, kind: found, durationSec: seconds } };
        }
      }
      throw new Error("The file window's answer was unreadable.");
    },
  );
}

/**
 * Keeps the file of an overlay in the project folder, copying it when it is somewhere
 * else, and answers the `ref` and `media_path` that an overlay command takes
 * (`POST /api/video/overlays/files`). *copyId* is new for each copy.
 */
export async function keepOverlayFile(
  projectPath: string,
  file: string,
  kind: OverlayMediaKind,
  copyId: string,
  signal?: AbortSignal,
): Promise<OverlayFileResponse> {
  const clean = requireProjectPath(projectPath);
  const res = await apiFetch(
    clean,
    { host: withProjectPath(`${OVERLAYS_PATH}/files`, clean) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file, kind, copy_id: copyId }),
      signal,
    },
  );
  const body: unknown = await res.json();
  if (
    !isRecord(body) ||
    typeof body.ref !== "string" ||
    typeof body.media_path !== "string" ||
    !isMediaKind(body.kind)
  ) {
    throw new Error("The overlay file's answer was unreadable.");
  }
  return { ref: body.ref, media_path: body.media_path, kind: body.kind };
}

const copyPath = (copyId: string) =>
  `${OVERLAYS_PATH}/files/${encodeURIComponent(copyId)}`;

/** How far a copy that {@link keepOverlayFile} started is (`GET /api/video/overlays/files/{copy_id}`). */
export async function fetchOverlayCopy(
  copyId: string,
  signal?: AbortSignal,
): Promise<OverlayCopyResponse> {
  const res = await apiFetch(HOST_KEY, { host: copyPath(copyId) }, { signal });
  const body: unknown = await res.json();
  if (
    !isRecord(body) ||
    !isFiniteNum(body.read_bytes) ||
    !isFiniteNum(body.total_bytes)
  ) {
    throw new Error("How far the copy is was unreadable.");
  }
  return { read_bytes: body.read_bytes, total_bytes: body.total_bytes };
}

/** Ends a copy on the host, which leaves nothing in the project (`DELETE …/files/{copy_id}`). */
export async function endOverlayCopy(copyId: string): Promise<void> {
  await apiFetch(
    HOST_KEY,
    { host: copyPath(copyId) },
    { method: "DELETE", keepalive: true },
  );
}
