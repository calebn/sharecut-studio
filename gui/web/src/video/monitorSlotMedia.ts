/**
 * Pure compositor slot media resolver and audio-clock drift sync planner
 * (`#6035` VID-08 Slice 6). Maps `CameraMonitorState` + `targetVideoSec` into
 * fail-closed still/video asset URLs and computes segment-local `<video>`
 * playback corrections over `lipSyncCalibration.ts`.
 */

import type {
  VideoManifestResponse,
  VideoManifestSegmentResponse,
  VideoManifestStillResponse,
  VideoStillResponse,
} from "../api";
import {
  type CameraTimeline,
  type FileTime,
  fileTimeAt,
} from "./cameraTimeline";
import {
  computeCameraFitGeometry,
  type NormalizedUvRect,
} from "./compositorLayout";
import type { VideoFrameSourceTier } from "./frameSourceTiers";
import {
  type AVSyncAction,
  audioClockToVideoTargetSec,
  evaluateAVSyncError,
} from "./lipSyncCalibration";
import { clampFramingDraft } from "./videoReframeMath";

export type MonitorSlotMediaInput = {
  readonly quickFp: string | null;
  readonly manifest: VideoManifestResponse | null;
  readonly still: VideoStillResponse | null;
  readonly tierDecision: { readonly tier: VideoFrameSourceTier };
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
  | "proxy_360p"
  | "proxy_540p"
  | "proxy_1080p_local";

export type MonitorSlotMediaSurface =
  | {
      readonly kind: "still";
      readonly url: string;
      readonly assetKey: string;
      readonly ptsMs: number;
    }
  | {
      readonly kind: "video";
      readonly url: string;
      readonly assetKey: string;
      readonly segmentStartSec: number;
      readonly segmentEndSec: number;
      readonly tier: MonitorProxyTier;
      readonly quickFp?: string | null;
    }
  | { readonly kind: "none" };

const SCHEME_OR_DRIVE_RE = /^(?:[a-z][a-z0-9+.-]*:|\/\/|[a-z]:[\\/])/i;
const HOST_ROOT_RE =
  /^\/(?:Users|home|Volumes|var|tmp|private|etc|opt|root|mnt|media|srv)(?:\/|$)/i;
const DURATION_END_EPSILON_SEC = 1e-6;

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

function isProxyTier(tier: string): tier is MonitorProxyTier {
  return (
    tier === "proxy_360p" ||
    tier === "proxy_540p" ||
    tier === "proxy_1080p_local"
  );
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

function pickManifestStill(
  stills: readonly VideoManifestStillResponse[],
  targetVideoSec: number,
): VideoManifestStillResponse | null {
  if (stills.length === 0) {
    return null;
  }
  const targetMs =
    Number.isFinite(targetVideoSec) && targetVideoSec >= 0
      ? targetVideoSec * 1000
      : 0;
  let best: VideoManifestStillResponse | null = null;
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

function resolveStillSurface(
  entry: MonitorSlotMediaInput,
  entryQuickFp: string | null,
  targetVideoSec: number,
): MonitorSlotMediaSurface {
  if (entry.still) {
    const assetKey = sanitizeMonitorAssetPath(entry.still.asset_key);
    const url = buildMonitorAssetUrl(
      entry.still.quick_fp || entryQuickFp,
      entry.still.asset_key,
    );
    if (
      !assetKey ||
      !url ||
      !Number.isFinite(entry.still.pts_ms) ||
      entry.still.pts_ms < 0
    ) {
      return { kind: "none" };
    }
    return {
      kind: "still",
      url,
      assetKey,
      ptsMs: entry.still.pts_ms,
    };
  }

  const candidate = entry.manifest
    ? pickManifestStill(entry.manifest.stills, targetVideoSec)
    : null;
  if (!candidate) {
    return { kind: "none" };
  }
  const assetKey = sanitizeMonitorAssetPath(candidate.asset_key);
  const url = buildMonitorAssetUrl(entryQuickFp, candidate.asset_key);
  if (!assetKey || !url) {
    return { kind: "none" };
  }
  return {
    kind: "still",
    url,
    assetKey,
    ptsMs: candidate.pts_ms,
  };
}

/**
 * The surface a slot shows at `showSec`, after cuts, moves and camera sync. The
 * entry holds one file, so there is none while the show reads another.
 */
export function resolveSlotSurfaceAt(
  entry: MonitorSlotMediaInput | undefined,
  showSec: number,
): MonitorSlotMediaSurface {
  const file = slotFileTime(entry, showSec);
  return file && file.quickFp === (entry?.quickFp ?? null)
    ? resolveMonitorSlotMedia(entry, file.sec)
    : { kind: "none" };
}

/**
 * Resolves the active renderable media surface (`still`, `video`, or `none`)
 * for a compositor slot from its tier decision, manifest, and target time.
 */
export function resolveMonitorSlotMedia(
  entry: MonitorSlotMediaInput | undefined,
  targetVideoSec: number,
): MonitorSlotMediaSurface {
  if (!entry) {
    return { kind: "none" };
  }
  const quickFp = entry.quickFp ?? entry.manifest?.quick_fp ?? null;
  const tier = entry.tierDecision.tier;

  if (
    tier === "no_camera_slate" ||
    tier === "offline_slate" ||
    tier === "sprite_scrub"
  ) {
    return { kind: "none" };
  }

  if (tier === "full_res_still") {
    return resolveStillSurface(entry, quickFp, targetVideoSec);
  }

  if (isProxyTier(tier)) {
    const manifest = entry.manifest;
    if (manifest) {
      const segments = manifestTierSegments(manifest, tier);
      const seg = findMatchingSegment(
        segments,
        targetVideoSec,
        manifest.duration_sec,
      );
      if (seg) {
        const assetKey = sanitizeMonitorAssetPath(seg.asset_key);
        const url = buildMonitorAssetUrl(quickFp, seg.asset_key);
        if (assetKey && url) {
          return {
            kind: "video",
            url,
            assetKey,
            segmentStartSec: seg.start_sec,
            segmentEndSec: seg.end_sec,
            tier,
            quickFp,
          };
        }
      }
    }
    return { kind: "none" };
  }

  return { kind: "none" };
}

export type MonitorVideoSyncInput = {
  readonly audioSec: number;
  readonly lipOffsetMs: number;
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
  const safeOffsetMs = Number.isFinite(input.lipOffsetMs)
    ? input.lipOffsetMs
    : 0;
  const safeStartSec =
    Number.isFinite(input.segmentStartSec) && input.segmentStartSec >= 0
      ? input.segmentStartSec
      : 0;
  const safeEndSec =
    Number.isFinite(input.segmentEndSec) && input.segmentEndSec >= safeStartSec
      ? input.segmentEndSec
      : safeStartSec;
  const segmentDurationSec = Math.max(0, safeEndSec - safeStartSec);

  const globalTargetSec = Math.max(
    0,
    audioClockToVideoTargetSec(safeAudioSec, safeOffsetMs),
  );
  const mediaStartSec = nonNegativeOr(input.mediaStartSec, 0);
  const mediaRate = nonNegativeOr(input.mediaRate, 1);
  const mediaEndSec = mediaStartSec + segmentDurationSec * mediaRate;
  const localTargetSec =
    mediaStartSec +
    Math.max(0, Math.min(segmentDurationSec, globalTargetSec - safeStartSec)) *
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
