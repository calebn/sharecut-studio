import type {
  BrandTemplateResponse,
  OverlayEntryResponse,
  OverlayFrameBoxResponse,
  OverlayLayoutItemResponse,
  OverlayLayoutPlanResponse,
  OverlayListResponse,
  OverlayMutationResponse,
  OverlayRectResponse,
  OverlayRippleResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  BrandTemplateResponse,
  OverlayEntryResponse,
  OverlayFrameBoxResponse,
  OverlayLayoutItemResponse,
  OverlayLayoutPlanResponse,
  OverlayListResponse,
  OverlayMutationResponse,
  OverlayRectResponse,
  OverlayRippleResponse,
} from "../types/api.generated";

export type OverlayKindWire = OverlayEntryResponse["kind"];
export type OverlayCanvasAspect = NonNullable<OverlayListResponse["aspect"]>;
export type OverlayWireAspect = OverlayFrameBoxResponse["aspect"];
export type LowerThirdAlignWire = "left" | "center" | "right";
export type OverlayFitModeWire = "contain" | "cover";
export type OverlayRippleCoordSpace = OverlayRippleResponse["coordinate_space"];

export type OverlayTimelineCutInput = {
  readonly start_sec: number;
  readonly end_sec: number;
};

export type OverlayTimelineInsertInput = {
  readonly at_sec: number;
  readonly delta_sec: number;
};

export type OverlayRippleEditInput =
  | OverlayTimelineCutInput
  | OverlayTimelineInsertInput;

export type FetchVideoOverlaysOptions = {
  readonly projectPath: string;
  readonly aspect?: OverlayCanvasAspect;
  readonly width?: number;
  readonly height?: number;
  readonly signal?: AbortSignal;
};

export type AddVideoOverlayOptions = {
  readonly projectPath: string;
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly overlayId?: string | null;
  readonly z?: number;
  readonly mediaPath?: string | null;
  readonly phoneSingleRow?: boolean;
  readonly displayName?: string | null;
  readonly subtitle?: string;
  readonly alignment?: LowerThirdAlignWire;
  readonly fadeSec?: number;
  readonly aspect?: OverlayCanvasAspect;
  readonly width?: number;
  readonly height?: number;
  readonly signal?: AbortSignal;
};

export type UpdateVideoOverlayOptions = {
  readonly projectPath: string;
  readonly overlayId: string;
  readonly startSec?: number | null;
  readonly endSec?: number | null;
  readonly moveToSec?: number | null;
  readonly z?: number | null;
  readonly ref?: string | null;
  readonly mediaPath?: string | null;
  readonly clearFraming?: boolean;
  readonly phoneSingleRow?: boolean;
  readonly minDurationSec?: number;
  readonly aspect?: OverlayCanvasAspect;
  readonly width?: number;
  readonly height?: number;
  readonly signal?: AbortSignal;
};

export type RemoveVideoOverlayOptions = {
  readonly projectPath: string;
  readonly overlayId: string;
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
  readonly alignment?: LowerThirdAlignWire;
  readonly displayNames?: Readonly<Record<string, string>> | null;
  readonly subtitles?: Readonly<Record<string, string>> | null;
  readonly signal?: AbortSignal;
};

export type RippleVideoOverlaysOptions = {
  readonly projectPath: string;
  readonly edits: readonly OverlayRippleEditInput[];
  readonly coordinateSpace?: OverlayRippleCoordSpace;
  readonly minDurationSec?: number;
  readonly signal?: AbortSignal;
};

const OVERLAYS_PATH = "/api/video/overlays";
const LAYOUT_PATH = "/api/video/overlays/layout";
const RIPPLE_PATH = "/api/video/overlays/ripple";

const OVERLAY_KINDS = new Set<string>(["broll", "still", "lower_third"]);
const CANVAS_ASPECTS = new Set<string>(["16:9", "9:16", "1:1", "4:5"]);
const WIRE_ASPECTS = new Set<string>(["16:9", "9:16", "1:1"]);
const ALIGNMENTS = new Set<string>(["left", "center", "right"]);
const FIT_MODES = new Set<string>(["contain", "cover"]);
const COORD_SPACES = new Set<string>(["sequential", "original"]);
const MUTATION_OPS = new Set<string>(["add", "update", "remove"]);

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireNonEmpty(value: string, label: string): string {
  const clean = value.trim();
  if (!clean) {
    throw new Error(`A valid ${label} is required.`);
  }
  return clean;
}

function requireCanvasAspect(aspect: string): OverlayCanvasAspect {
  if (!CANVAS_ASPECTS.has(aspect)) {
    throw new Error(`Unsupported overlay aspect: ${aspect}`);
  }
  return aspect as OverlayCanvasAspect;
}

function requireOverlayKind(kind: string): OverlayKindWire {
  if (!OVERLAY_KINDS.has(kind)) {
    throw new Error(`Unsupported overlay kind: ${kind}`);
  }
  return kind as OverlayKindWire;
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
    value.media_path !== undefined &&
    value.media_path !== null &&
    typeof value.media_path !== "string"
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

function isValidBrandTemplate(value: unknown): value is BrandTemplateResponse {
  return (
    isRecord(value) &&
    typeof value.name === "string" &&
    typeof value.font_family === "string" &&
    typeof value.primary_color === "string" &&
    typeof value.secondary_color === "string" &&
    typeof value.text_color === "string" &&
    typeof value.background_color === "string" &&
    isFiniteNum(value.background_opacity) &&
    typeof value.caption_style_preset === "string" &&
    isFiniteNum(value.corner_radius_px) &&
    isFiniteNum(value.lower_third_duration_sec)
  );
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
    (value.display_name === undefined ||
      value.display_name === null ||
      typeof value.display_name === "string") &&
    (value.subtitle === undefined ||
      value.subtitle === null ||
      typeof value.subtitle === "string")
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
      typeof body.overlays_digest !== "string") ||
    (body.brand_template !== undefined &&
      body.brand_template !== null &&
      !isValidBrandTemplate(body.brand_template));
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
      brand_template: null,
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

function parseOverlayMutationResponse(body: unknown): OverlayMutationResponse {
  if (
    !isRecord(body) ||
    typeof body.operation !== "string" ||
    !MUTATION_OPS.has(body.operation) ||
    typeof body.overlay_id !== "string" ||
    (body.overlay !== undefined &&
      body.overlay !== null &&
      !isValidOverlayEntry(body.overlay)) ||
    !Array.isArray(body.overlays) ||
    !body.overlays.every(isValidOverlayEntry) ||
    !isFiniteNum(body.total_count) ||
    typeof body.overlays_digest !== "string" ||
    (body.registered_source_id !== undefined &&
      body.registered_source_id !== null &&
      typeof body.registered_source_id !== "string")
  ) {
    throw new Error("Invalid video overlay mutation response.");
  }
  return body as unknown as OverlayMutationResponse;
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
    typeof body.overlays_digest !== "string" ||
    !isValidBrandTemplate(body.brand_template)
  ) {
    throw new Error("Invalid video overlay layout response.");
  }
  return body as unknown as OverlayLayoutPlanResponse;
}

function parseOverlayRippleResponse(body: unknown): OverlayRippleResponse {
  if (
    !isRecord(body) ||
    typeof body.coordinate_space !== "string" ||
    !COORD_SPACES.has(body.coordinate_space) ||
    !isFiniteNum(body.edit_count) ||
    !Array.isArray(body.removed_ids) ||
    !body.removed_ids.every((entry) => typeof entry === "string") ||
    !isFiniteNum(body.remaining_count) ||
    !Array.isArray(body.overlays) ||
    !body.overlays.every(isValidOverlayEntry) ||
    typeof body.overlays_digest !== "string"
  ) {
    throw new Error("Invalid video overlay ripple response.");
  }
  return body as unknown as OverlayRippleResponse;
}

/**
 * Fetch host-only video overlays and brand template settings for an episode.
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
 * Add a video overlay (`broll`, `still`, or `lower_third`) to a host episode.
 */
export async function addVideoOverlay(
  options: AddVideoOverlayOptions,
): Promise<OverlayMutationResponse> {
  const clean = requireProjectPath(options.projectPath);
  const kind = requireOverlayKind(options.kind);
  const ref = requireNonEmpty(options.ref, "overlay target");
  if (!Number.isFinite(options.startSec) || options.startSec < 0) {
    throw new Error("Overlay start time must be zero or greater.");
  }
  if (!Number.isFinite(options.endSec) || options.endSec <= options.startSec) {
    throw new Error("Overlay end time must be after start time.");
  }
  const z = options.z ?? 0;
  if (!Number.isSafeInteger(z) || z < 0) {
    throw new Error("Overlay z-index must be zero or a positive whole number.");
  }
  const { aspect, width, height } = resolveCanvasDims(
    options.aspect,
    options.width,
    options.height,
  );

  const payload: Record<string, unknown> = {
    kind,
    ref,
    start_sec: options.startSec,
    end_sec: options.endSec,
    z,
    phone_single_row: options.phoneSingleRow === true,
    subtitle: options.subtitle ?? "",
    alignment: options.alignment ?? "left",
    fade_sec: options.fadeSec ?? 0.25,
    aspect,
    width,
    height,
  };
  if (options.overlayId?.trim()) {
    payload.overlay_id = options.overlayId.trim();
  }
  if (options.mediaPath?.trim()) {
    payload.media_path = options.mediaPath.trim();
  }
  if (options.displayName?.trim()) {
    payload.display_name = options.displayName.trim();
  }

  const res = await apiFetch(
    clean,
    { host: withProjectPath(OVERLAYS_PATH, clean) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseOverlayMutationResponse(body);
}

/**
 * Update timing, z-order, or media reference of an existing video overlay.
 */
export async function updateVideoOverlay(
  options: UpdateVideoOverlayOptions,
): Promise<OverlayMutationResponse> {
  const clean = requireProjectPath(options.projectPath);
  const overlayId = requireNonEmpty(options.overlayId, "overlay ID");
  if (
    options.startSec !== undefined &&
    options.startSec !== null &&
    (!Number.isFinite(options.startSec) || options.startSec < 0)
  ) {
    throw new Error("Overlay start time must be zero or greater.");
  }
  if (
    options.endSec !== undefined &&
    options.endSec !== null &&
    options.startSec !== undefined &&
    options.startSec !== null &&
    options.endSec <= options.startSec
  ) {
    throw new Error("Overlay end time must be after start time.");
  }

  if (
    options.z !== undefined &&
    options.z !== null &&
    (!Number.isSafeInteger(options.z) || options.z < 0)
  ) {
    throw new Error("Overlay z-index must be zero or a positive whole number.");
  }
  const { aspect, width, height } = resolveCanvasDims(
    options.aspect,
    options.width,
    options.height,
  );

  const payload: Record<string, unknown> = {
    clear_framing: options.clearFraming === true,
    phone_single_row: options.phoneSingleRow === true,
    min_duration_sec: options.minDurationSec ?? 0.05,
    aspect,
    width,
    height,
  };
  if (options.startSec !== undefined && options.startSec !== null) {
    payload.start_sec = options.startSec;
  }
  if (options.endSec !== undefined && options.endSec !== null) {
    payload.end_sec = options.endSec;
  }
  if (options.moveToSec !== undefined && options.moveToSec !== null) {
    payload.move_to_sec = options.moveToSec;
  }
  if (options.z !== undefined && options.z !== null) {
    payload.z = options.z;
  }
  if (options.ref !== undefined && options.ref !== null) {
    payload.ref = requireNonEmpty(options.ref, "overlay target");
  }
  const cleanMediaPath = options.mediaPath?.trim();
  if (cleanMediaPath) {
    payload.media_path = cleanMediaPath;
  }

  const res = await apiFetch(
    clean,
    {
      host: withProjectPath(
        `${OVERLAYS_PATH}/${encodeURIComponent(overlayId)}`,
        clean,
      ),
    },
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseOverlayMutationResponse(body);
}

/**
 * Remove a video overlay by ID from a host episode.
 */
export async function removeVideoOverlay(
  options: RemoveVideoOverlayOptions,
): Promise<OverlayMutationResponse> {
  const clean = requireProjectPath(options.projectPath);
  const overlayId = requireNonEmpty(options.overlayId, "overlay ID");
  const res = await apiFetch(
    clean,
    {
      host: withProjectPath(
        `${OVERLAYS_PATH}/${encodeURIComponent(overlayId)}`,
        clean,
      ),
    },
    {
      method: "DELETE",
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseOverlayMutationResponse(body);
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
  const alignment = options.alignment ?? "left";
  if (!ALIGNMENTS.has(alignment)) {
    throw new Error(`Unsupported alignment: ${alignment}`);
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
    alignment,
  };
  if (options.displayNames) {
    payload.display_names = options.displayNames;
  }
  if (options.subtitles) {
    payload.subtitles = options.subtitles;
  }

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

/**
 * Ripple timeline cuts or inserts across existing video overlays.
 */
export async function rippleVideoOverlays(
  options: RippleVideoOverlaysOptions,
): Promise<OverlayRippleResponse> {
  const clean = requireProjectPath(options.projectPath);
  const coordinateSpace = options.coordinateSpace ?? "sequential";
  if (!COORD_SPACES.has(coordinateSpace)) {
    throw new Error(`Unsupported coordinate space: ${coordinateSpace}`);
  }
  const res = await apiFetch(
    clean,
    { host: withProjectPath(RIPPLE_PATH, clean) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        edits: options.edits,
        coordinate_space: coordinateSpace,
        min_duration_sec: options.minDurationSec ?? 0.05,
      }),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseOverlayRippleResponse(body);
}
