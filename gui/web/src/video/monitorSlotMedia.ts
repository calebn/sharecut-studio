/**
 * Pure compositor slot media resolver and audio-clock drift sync planner
 * (`#6035` VID-08 Slice 6). Maps `CameraMonitorState` + `targetVideoSec` into
 * fail-closed still/video asset URLs and computes segment-local `<video>`
 * playback corrections over `avSyncCorrection.ts`.
 */

import type {
  VideoManifestResponse,
  VideoManifestSegmentResponse,
  VideoStillResponse,
} from "../api";
import { type AVSyncAction, evaluateAVSyncError } from "./avSyncCorrection";
import {
  type CameraTimeline,
  type FilePlace,
  type FileTime,
  filePlaceAt,
  fileTimeAt,
} from "./cameraTimeline";
import {
  computeCameraFitGeometry,
  type NormalizedUvRect,
} from "./compositorLayout";
import type { VideoFrameSourceTier } from "./frameSourceTiers";
import { clampFramingDraft } from "./videoReframeMath";

/** One file of a camera, and what there is to show of it. */
export type MonitorSlotFile = {
  readonly quickFp: string | null;
  readonly manifest: VideoManifestResponse | null;
  readonly still: VideoStillResponse | null;
  readonly tierDecision: {
    readonly tier: VideoFrameSourceTier;
    readonly stillFallback?: VideoFrameSourceTier;
  };
};

export type MonitorSlotMediaInput = MonitorSlotFile & {
  /** The file that the show moves on to, to have it ready. */
  readonly nextFile?: MonitorSlotFile | null;
  /**
   * Where the show reads this camera's files. Null while the host has not said
   * yet. Left out for a file that runs with the show from its start.
   */
  readonly timeline?: CameraTimeline | null;
};

/** The file moment a slot shows at `showSec`; null when it has no picture there. */
export function slotFileTime(
  entry: Pick<MonitorSlotMediaInput, "quickFp" | "timeline"> | undefined,
  showSec: number,
): FileTime | null {
  if (!entry || entry.timeline === undefined) {
    return { quickFp: entry?.quickFp ?? null, sec: showSec, rate: 1 };
  }
  return entry.timeline === null ? null : fileTimeAt(entry.timeline, showSec);
}

export const DEFAULT_MONITOR_VIDEO_FPS = 30;

export type MonitorProxyTier =
  "proxy_360p" | "proxy_540p" | "proxy_1080p_local";

export type MonitorStillSurface = {
  readonly kind: "still";
  readonly url: string;
  readonly assetKey: string;
  readonly ptsMs: number;
};

export type MonitorVideoSurface = {
  readonly kind: "video";
  readonly url: string;
  readonly assetKey: string;
  readonly segmentStartSec: number;
  readonly segmentEndSec: number;
  readonly tier: MonitorProxyTier;
  readonly quickFp?: string | null;
  readonly place?: FilePlace;
};

export type MonitorSlotMediaSurface =
  MonitorStillSurface | MonitorVideoSurface | { readonly kind: "none" };

/**
 * What a slot draws: the playback file, and over it the still of the same frame. The
 * file stays loaded under the still, so that playback starts without a gap.
 */
export type MonitorSlotLayers = {
  readonly video: MonitorVideoSurface | null;
  readonly still: MonitorStillSurface | null;
};

const NO_LAYERS: MonitorSlotLayers = { video: null, still: null };

const SCHEME_OR_DRIVE_RE = /^(?:[a-z][a-z0-9+.-]*:|\/\/|[a-z]:[\\/])/i;
const HOST_ROOT_RE =
  /^\/(?:Users|home|Volumes|var|tmp|private|etc|opt|root|mnt|media|srv)(?:\/|$)/i;
/** Sums of seconds can end this much past the end of a file. */
export const DURATION_END_EPSILON_SEC = 1e-6;

function hasControlChars(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

function hasCleanRelativeSegments(value: string): boolean {
  if (
    value.startsWith("/") ||
    value.includes("\\") ||
    value.includes("?") ||
    value.includes("#")
  ) {
    return false;
  }
  if (HOST_ROOT_RE.test(value)) {
    return false;
  }
  const segments = value.split("/");
  return segments.every(
    (segment) => segment.length > 0 && segment !== "." && segment !== "..",
  );
}

/**
 * Strictly validates a relative media `asset_key` for `/api/video/assets/...`.
 * Checks control characters before trimming and rejects schemes, host roots,
 * leading slashes, backslashes, query/hash delimiters, `.`/`..` segments, and
 * malformed or nested percent-encodings.
 */
export function sanitizeMonitorAssetPath(raw: unknown): string | null {
  if (typeof raw !== "string" || hasControlChars(raw)) {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return null;
  }

  let cur = trimmed;
  for (let depth = 0; depth <= 8; depth += 1) {
    if (!cur || hasControlChars(cur) || SCHEME_OR_DRIVE_RE.test(cur)) {
      return null;
    }
    if (!hasCleanRelativeSegments(cur)) {
      return null;
    }
    if (!cur.includes("%")) {
      return trimmed;
    }
    if (depth === 8) {
      return null;
    }
    try {
      const next = decodeURIComponent(cur);
      if (hasControlChars(next)) {
        return null;
      }
      const nextTrimmed = next.trim();
      if (nextTrimmed === cur) {
        return trimmed;
      }
      cur = nextTrimmed;
    } catch {
      return null;
    }
  }
  return null;
}

function sanitizeQuickFp(raw: unknown): string | null {
  if (typeof raw !== "string" || hasControlChars(raw)) {
    return null;
  }
  const trimmed = raw.trim();
  if (
    !trimmed ||
    trimmed === "." ||
    trimmed === ".." ||
    trimmed.includes("/") ||
    trimmed.includes("\\") ||
    trimmed.includes("?") ||
    trimmed.includes("#") ||
    trimmed.includes("%")
  ) {
    return null;
  }
  return trimmed;
}

/** Builds a safe `/api/video/assets/<quick_fp>/<asset_key>` URL or null. */
export function buildMonitorAssetUrl(
  quickFp: string | null | undefined,
  rawAssetKey: unknown,
): string | null {
  const safeFp = sanitizeQuickFp(quickFp);
  const safeAssetKey = sanitizeMonitorAssetPath(rawAssetKey);
  if (!safeFp || !safeAssetKey) {
    return null;
  }
  return `/api/video/assets/${encodeURIComponent(safeFp)}/${safeAssetKey}`;
}

function tierManifestKey(
  tier: MonitorProxyTier,
): "360p" | "540p" | "1080p_local" {
  if (tier === "proxy_360p") return "360p";
  if (tier === "proxy_540p") return "540p";
  return "1080p_local";
}

/**
 * Reads segments for a proxy tier from a manifest, checking canonical backend
 * keys (`proxy_360p`, `proxy_540p`, `proxy_1080p_local`) first and falling
 * back to legacy shorthand keys (`360p`, `540p`, `1080p_local`).
 */
export function manifestTierSegments(
  manifest: VideoManifestResponse | null | undefined,
  tier: MonitorProxyTier,
): readonly VideoManifestSegmentResponse[] {
  if (!manifest) return [];
  const canonical = manifest.tiers[tier];
  if (canonical && canonical.length > 0) {
    return canonical;
  }
  return manifest.tiers[tierManifestKey(tier)] ?? canonical ?? [];
}

/** The largest first. */
const PROXY_TIERS: readonly MonitorProxyTier[] = [
  "proxy_1080p_local",
  "proxy_540p",
  "proxy_360p",
];

function isProxyTier(tier: string): tier is MonitorProxyTier {
  return PROXY_TIERS.some((proxy) => proxy === tier);
}

export function findMatchingSegment(
  segments: readonly VideoManifestSegmentResponse[],
  targetVideoSec: number,
  durationSec: number,
): VideoManifestSegmentResponse | null {
  if (!Number.isFinite(targetVideoSec) || targetVideoSec < 0) {
    return null;
  }
  for (const seg of segments) {
    if (
      !Number.isFinite(seg.start_sec) ||
      !Number.isFinite(seg.end_sec) ||
      seg.end_sec < seg.start_sec
    ) {
      continue;
    }
    if (targetVideoSec >= seg.start_sec && targetVideoSec < seg.end_sec) {
      return seg;
    }
  }

  // Exact duration-end boundary matches the final segment covering end_sec.
  const maxEnd = segments.reduce(
    (best, seg) =>
      Number.isFinite(seg.end_sec) && seg.end_sec > best ? seg.end_sec : best,
    0,
  );
  const effectiveEnd =
    Number.isFinite(durationSec) && durationSec > 0
      ? Math.max(durationSec, maxEnd)
      : maxEnd;
  if (
    effectiveEnd > 0 &&
    Math.abs(targetVideoSec - effectiveEnd) <= DURATION_END_EPSILON_SEC
  ) {
    for (const seg of segments) {
      if (
        Number.isFinite(seg.start_sec) &&
        Number.isFinite(seg.end_sec) &&
        seg.end_sec > seg.start_sec &&
        targetVideoSec >= seg.start_sec &&
        Math.abs(seg.end_sec - targetVideoSec) <= DURATION_END_EPSILON_SEC
      ) {
        return seg;
      }
    }
  }
  return null;
}

function pickNearestStill<T extends { readonly pts_ms: number }>(
  stills: readonly T[],
  targetVideoSec: number,
): T | null {
  if (stills.length === 0) {
    return null;
  }
  const targetMs =
    Number.isFinite(targetVideoSec) && targetVideoSec >= 0
      ? targetVideoSec * 1000
      : 0;
  let best: T | null = null;
  let bestDist = Number.POSITIVE_INFINITY;
  for (const still of stills) {
    if (!Number.isFinite(still.pts_ms) || still.pts_ms < 0) {
      continue;
    }
    const dist = Math.abs(still.pts_ms - targetMs);
    if (dist < bestDist) {
      best = still;
      bestDist = dist;
    }
  }
  return best;
}

/** A still is the frame on screen at its own millisecond; nothing says for how long. */
const STILL_MATCH_MS = 1;

/** The still closest to `targetVideoSec`, and whether it is the frame on screen there. */
function resolveStillSurface(
  entry: MonitorSlotFile,
  entryQuickFp: string | null,
  targetVideoSec: number,
): { readonly surface: MonitorStillSurface; readonly exact: boolean } | null {
  const captured = entry.still;
  const candidate = pickNearestStill(
    [...(captured ? [captured] : []), ...(entry.manifest?.stills ?? [])],
    targetVideoSec,
  );
  if (!candidate) return null;
  const quickFp =
    candidate === captured ? captured.quick_fp || entryQuickFp : entryQuickFp;
  const assetKey = sanitizeMonitorAssetPath(candidate.asset_key);
  const url = buildMonitorAssetUrl(quickFp, candidate.asset_key);
  if (!assetKey || !url) return null;
  const ptsMs = candidate.pts_ms;
  return {
    surface: { kind: "still", url, assetKey, ptsMs },
    exact: Math.abs(ptsMs - targetVideoSec * 1000) <= STILL_MATCH_MS,
  };
}

function resolveProxySurface(
  { manifest }: MonitorSlotFile,
  quickFp: string | null,
  tier: MonitorProxyTier,
  targetVideoSec: number,
): MonitorVideoSurface | null {
  const segment =
    manifest &&
    findMatchingSegment(
      manifestTierSegments(manifest, tier),
      targetVideoSec,
      manifest.duration_sec,
    );
  const assetKey = segment && sanitizeMonitorAssetPath(segment.asset_key);
  const url = segment && buildMonitorAssetUrl(quickFp, segment.asset_key);
  if (!segment || !assetKey || !url) return null;
  return {
    kind: "video",
    url,
    assetKey,
    segmentStartSec: segment.start_sec,
    segmentEndSec: segment.end_sec,
    tier,
    quickFp,
  };
}

/**
 * The layers a slot draws at `showSec`, after cuts, moves and camera sync. The entry
 * holds a file and the next one, so there are none while the show reads another.
 */
export function resolveSlotLayersAt(
  entry: MonitorSlotMediaInput | undefined,
  showSec: number,
  failedUrls?: readonly string[],
): MonitorSlotLayers {
  const file = slotFileTime(entry, showSec);
  if (!file) return NO_LAYERS;
  const held = [entry, entry?.nextFile].find(
    (item) => (item?.quickFp ?? null) === file.quickFp,
  );
  const layers = resolveSlotLayers(held ?? undefined, file.sec, failedUrls);
  const place = filePlaceAt(entry?.timeline, showSec);
  return layers.video && place
    ? { ...layers, video: { ...layers.video, place } }
    : layers;
}

/** The layer on top at `showSec`. */
export function resolveSlotSurfaceAt(
  entry: MonitorSlotMediaInput | undefined,
  showSec: number,
  failedUrls?: readonly string[],
): MonitorSlotMediaSurface {
  return topSurface(resolveSlotLayersAt(entry, showSec, failedUrls));
}

/** What a slot has on screen at `showSec`, which can differ from its tier. */
export type SlotBadge = VideoFrameSourceTier | "no_picture" | "no_video";

export function slotBadgeAt(
  entry: MonitorSlotMediaInput,
  showSec: number,
): SlotBadge {
  if (entry.timeline !== null && !slotFileTime(entry, showSec)) {
    return "no_picture";
  }
  const surface = resolveSlotSurfaceAt(entry, showSec);
  if (surface.kind === "video") return surface.tier;
  if (surface.kind === "still") return "full_res_still";
  const { tier } = entry.tierDecision;
  return tier === "no_camera_slate" || tier === "offline_slate"
    ? tier
    : "no_video";
}

function topSurface({
  video,
  still,
}: MonitorSlotLayers): MonitorSlotMediaSurface {
  return still ?? video ?? { kind: "none" };
}

/** The file of `tier` here, or where that is not built or did not load, of a smaller one. */
function resolvePlaybackSurface(
  entry: MonitorSlotFile,
  quickFp: string | null,
  tier: MonitorProxyTier,
  targetVideoSec: number,
  failedUrls: readonly string[],
): MonitorVideoSurface | null {
  for (const candidate of PROXY_TIERS.slice(PROXY_TIERS.indexOf(tier))) {
    const surface = resolveProxySurface(
      entry,
      quickFp,
      candidate,
      targetVideoSec,
    );
    if (surface && !failedUrls.includes(surface.url)) return surface;
  }
  return null;
}

/** What a slot draws at `targetVideoSec` of its file, from its tier and manifest. */
function resolveSlotLayers(
  entry: MonitorSlotFile | undefined,
  targetVideoSec: number,
  /** Files that did not load: a still gives way to the playback file, that to a smaller one. */
  failedUrls: readonly string[] = [],
): MonitorSlotLayers {
  if (!entry) return NO_LAYERS;
  const quickFp = entry.quickFp ?? entry.manifest?.quick_fp ?? null;
  const { tier, stillFallback } = entry.tierDecision;
  const playbackTier = tier === "full_res_still" ? stillFallback : tier;
  const video =
    playbackTier && isProxyTier(playbackTier)
      ? resolvePlaybackSurface(
          entry,
          quickFp,
          playbackTier,
          targetVideoSec,
          failedUrls,
        )
      : null;
  if (tier !== "full_res_still") return { video, still: null };

  const still = resolveStillSurface(entry, quickFp, targetVideoSec);
  // Without a playback file here yet, the closest still is the best there is.
  const shown =
    still &&
    (video === null ||
      (still.exact && !failedUrls.includes(still.surface.url)));
  return { video, still: shown ? still.surface : null };
}

export type MonitorVideoSyncInput = {
  readonly audioSec: number;
  readonly segmentStartSec: number;
  readonly segmentEndSec: number;
  /** Second inside the file at `segmentStartSec`. */
  readonly mediaStartSec?: number;
  /** File seconds per clock second; 0 holds the frame. */
  readonly mediaRate?: number;
  readonly actualLocalSec: number;
  readonly isPlaying: boolean;
  readonly fps?: number;
};

export type MonitorVideoSyncAction = {
  readonly action: AVSyncAction;
  readonly shouldPlay: boolean;
  readonly playbackRate: number;
  readonly seekToSec: number | null;
  readonly localTargetSec: number;
};

function nonNegativeOr(value: number | undefined, fallback: number): number {
  return value !== undefined && Number.isFinite(value) && value >= 0
    ? value
    : fallback;
}

/**
 * Computes segment-local `<video>` drift correction and play/pause intent from
 * the authoritative audio clock without mutating the audio clock.
 */
export function computeMonitorVideoSyncAction(
  input: MonitorVideoSyncInput,
): MonitorVideoSyncAction {
  const safeAudioSec =
    Number.isFinite(input.audioSec) && input.audioSec >= 0 ? input.audioSec : 0;
  const safeStartSec =
    Number.isFinite(input.segmentStartSec) && input.segmentStartSec >= 0
      ? input.segmentStartSec
      : 0;
  const safeEndSec =
    Number.isFinite(input.segmentEndSec) && input.segmentEndSec >= safeStartSec
      ? input.segmentEndSec
      : safeStartSec;
  const segmentDurationSec = Math.max(0, safeEndSec - safeStartSec);

  const mediaStartSec = nonNegativeOr(input.mediaStartSec, 0);
  const mediaRate = nonNegativeOr(input.mediaRate, 1);
  const mediaEndSec = mediaStartSec + segmentDurationSec * mediaRate;
  const localTargetSec =
    mediaStartSec +
    Math.max(0, Math.min(segmentDurationSec, safeAudioSec - safeStartSec)) *
      mediaRate;
  const safeActualLocalSec =
    Number.isFinite(input.actualLocalSec) && input.actualLocalSec >= 0
      ? input.actualLocalSec
      : 0;
  const safeFps =
    input.fps !== undefined && Number.isFinite(input.fps) && input.fps > 0
      ? input.fps
      : DEFAULT_MONITOR_VIDEO_FPS;

  const correction = evaluateAVSyncError({
    targetVideoSec: localTargetSec,
    actualVideoSec: safeActualLocalSec,
    fps: safeFps,
  });

  if (!input.isPlaying || mediaRate === 0) {
    return {
      action: correction.action === "hold" ? "hold" : "hard_seek",
      shouldPlay: false,
      playbackRate: 1,
      seekToSec: correction.action === "hold" ? null : localTargetSec,
      localTargetSec,
    };
  }

  return {
    action: correction.action,
    shouldPlay: true,
    playbackRate: correction.playbackRate * mediaRate,
    seekToSec:
      correction.seekToSec !== null
        ? Math.max(mediaStartSec, Math.min(mediaEndSec, correction.seekToSec))
        : null,
    localTargetSec,
  };
}

export type MonitorSlotFraming = {
  readonly cx: number;
  readonly cy: number;
  readonly zoom: number;
};

function isValidUvRect(
  uv: NormalizedUvRect | null | undefined,
): uv is NormalizedUvRect {
  if (!uv) return false;
  return (
    Number.isFinite(uv.u0) &&
    Number.isFinite(uv.u1) &&
    Number.isFinite(uv.v0) &&
    Number.isFinite(uv.v1) &&
    uv.u0 >= 0 &&
    uv.u1 <= 1 &&
    uv.v0 >= 0 &&
    uv.v1 <= 1 &&
    uv.u1 - uv.u0 > 0 &&
    uv.v1 - uv.v0 > 0
  );
}

function formatSlotPct(value: number): string {
  const safe = Math.abs(value) < 1e-9 ? 0 : value;
  return `${safe.toFixed(4)}%`;
}

/**
 * Convert a framed slot's `sourceUv` rectangle (or clamped `framing` fallback)
 * into CSS box placement variables so `(cx, cy)` centers in the clipped slot and
 * edge-clamped/aspect-cropped pans never reveal empty margin. Returns `undefined`
 * when no framing override is configured.
 */
export function monitorSlotMediaFramingVars(
  framing: MonitorSlotFraming | null | undefined,
  sourceUv?: NormalizedUvRect | null,
): Readonly<Record<string, string>> | undefined {
  if (!framing) return undefined;
  const clamped = clampFramingDraft(framing);
  const uv = isValidUvRect(sourceUv)
    ? sourceUv
    : computeCameraFitGeometry({
        sourceWidth: 1,
        sourceHeight: 1,
        slotRect: { x: 0, y: 0, width: 1, height: 1 },
        fit: "cover",
        focalX: clamped.cx,
        focalY: clamped.cy,
        zoom: clamped.zoom,
      }).sourceUv;
  const du = uv.u1 - uv.u0;
  const dv = uv.v1 - uv.v0;
  return {
    "--slot-media-left": formatSlotPct((-uv.u0 / du) * 100),
    "--slot-media-top": formatSlotPct((-uv.v0 / dv) * 100),
    "--slot-media-width": formatSlotPct(100 / du),
    "--slot-media-height": formatSlotPct(100 / dv),
  };
}
