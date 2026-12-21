/**
 * Pure helper utilities extracted from `useVideoMonitor` (`#6347`, VID-08).
 * Zero React, DOM, storage, or network dependencies.
 */

import type { VideoCameraResponse, VideoManifestResponse } from "../api";
import type { AspectRatio, CompositorLayoutKind } from "./compositorLayout";
import type { AvailableVideoTiers } from "./frameSourceTiers";
import {
  audioClockToVideoTargetSec,
  clampLipOffsetMs,
} from "./lipSyncCalibration";
import { manifestTierSegments } from "./monitorSlotMedia";

export const MIN_MONITOR_LIP_OFFSET_MS = -150;
export const MAX_MONITOR_LIP_OFFSET_MS = 150;

const VALID_ASPECT_RATIOS: readonly AspectRatio[] = [
  "16:9",
  "9:16",
  "1:1",
  "4:5",
];
const MONITOR_LAYOUTS: readonly CompositorLayoutKind[] = [
  "single",
  "split_2up",
  "grid_3up",
  "grid_4up",
  "pip",
];

export function parseStoredAspectRatio(raw: string | null): AspectRatio {
  for (const candidate of VALID_ASPECT_RATIOS) {
    if (raw === candidate) return candidate;
  }
  return "16:9";
}

export function parseStoredLayout(raw: string | null): CompositorLayoutKind {
  for (const candidate of MONITOR_LAYOUTS) {
    if (raw === candidate) return candidate;
  }
  return "single";
}

export function clampMonitorLipOffsetMs(value: number): number {
  const clamped = clampLipOffsetMs(value);
  return Math.max(
    MIN_MONITOR_LIP_OFFSET_MS,
    Math.min(MAX_MONITOR_LIP_OFFSET_MS, Math.round(clamped)),
  );
}

export function parseStoredLipOffset(raw: string | null): number {
  if (raw === null) return 0;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) return 0;
  return clampMonitorLipOffsetMs(parsed);
}

export function liveTargetVideoSec(
  getPlayheadSec: (() => number) | undefined,
  playheadSec: number,
  lipOffsetMs: number,
): number {
  const livePlayhead = getPlayheadSec ? getPlayheadSec() : playheadSec;
  const safeSec = Number.isFinite(livePlayhead) ? Math.max(0, livePlayhead) : 0;
  return Math.max(0, audioClockToVideoTargetSec(safeSec, lipOffsetMs));
}

export function primaryQuickFp(camera: VideoCameraResponse): string | null {
  for (const item of camera.media) {
    if (typeof item.quick_fp === "string") {
      const clean = item.quick_fp.trim();
      if (clean.length > 0) return clean;
    }
  }
  return null;
}

export function primaryMediaDimensions(camera: VideoCameraResponse): {
  width: number;
  height: number;
} {
  for (const item of camera.media) {
    if (
      typeof item.display_width === "number" &&
      Number.isFinite(item.display_width) &&
      item.display_width > 0 &&
      typeof item.display_height === "number" &&
      Number.isFinite(item.display_height) &&
      item.display_height > 0
    ) {
      return { width: item.display_width, height: item.display_height };
    }
    if (
      typeof item.width === "number" &&
      Number.isFinite(item.width) &&
      item.width > 0 &&
      typeof item.height === "number" &&
      Number.isFinite(item.height) &&
      item.height > 0
    ) {
      return item.rotation === 90 || item.rotation === 270
        ? { width: item.height, height: item.width }
        : { width: item.width, height: item.height };
    }
  }
  return { width: 16, height: 9 };
}

export function ownGet<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

export function omitRecordKey<V>(
  record: Readonly<Record<string, V>>,
  key: string,
): Readonly<Record<string, V>> {
  const next: Record<string, V> = {};
  for (const [k, v] of Object.entries(record)) {
    if (k !== key) {
      next[k] = v;
    }
  }
  return next;
}

export function availableTiersFor(
  manifest: VideoManifestResponse | null,
  hasMedia: boolean,
): AvailableVideoTiers {
  if (!manifest) {
    return {
      proxy360p: false,
      proxy540p: false,
      proxy1080pLocal: false,
      fullResStill: hasMedia,
      spriteScrub: false,
    };
  }
  return {
    proxy360p: manifestTierSegments(manifest, "proxy_360p").length > 0,
    proxy540p: manifestTierSegments(manifest, "proxy_540p").length > 0,
    proxy1080pLocal:
      manifestTierSegments(manifest, "proxy_1080p_local").length > 0,
    fullResStill: hasMedia || manifest.stills.length > 0,
    spriteScrub: manifest.sprites.length > 0,
  };
}
