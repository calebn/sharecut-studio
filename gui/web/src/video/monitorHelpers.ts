/**
 * Pure helper utilities extracted from `useVideoMonitor` (`#6347`, VID-08).
 * Zero React, DOM, storage, or network dependencies.
 */

import type {
  VideoCameraPrepareResponse,
  VideoCameraResponse,
  VideoManifestResponse,
} from "../api";
import type { AspectRatio, CompositorLayoutKind } from "./compositorLayout";
import type { AvailableVideoTiers } from "./frameSourceTiers";
import {
  audioClockToVideoTargetSec,
  clampLipOffsetMs,
} from "./lipSyncCalibration";
import { findMatchingSegment, manifestTierSegments } from "./monitorSlotMedia";
import { gridOf, gridSize, isGrid, PROGRAM_GRIDS } from "./programGrids";

export const MIN_MONITOR_LIP_OFFSET_MS = -150;
export const MAX_MONITOR_LIP_OFFSET_MS = 150;

const VALID_ASPECT_RATIOS: readonly AspectRatio[] = [
  "16:9",
  "9:16",
  "1:1",
  "4:5",
];
/** "program" plays the edited show; the others show cameras the person picked. */
export type MonitorLayout = CompositorLayoutKind | "program";

const MONITOR_LAYOUTS: readonly MonitorLayout[] = [
  "program",
  "single",
  ...PROGRAM_GRIDS,
  "pip",
];

export function parseStoredAspectRatio(raw: string | null): AspectRatio {
  for (const candidate of VALID_ASPECT_RATIOS) {
    if (raw === candidate) return candidate;
  }
  return "16:9";
}

export function parseStoredLayout(raw: string | null): MonitorLayout | null {
  return MONITOR_LAYOUTS.find((candidate) => candidate === raw) ?? null;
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

/** Like {@link primaryQuickFp}, but a file that is in sync comes first. */
export function syncedQuickFp(
  camera: VideoCameraResponse | null,
): string | null {
  if (!camera) return null;
  const synced = camera.media.filter((item) => item.synced);
  return primaryQuickFp({ ...camera, media: synced }) ?? primaryQuickFp(camera);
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

/** *map* without the keys of *projectPath* (`path\0rest`); the same object when it has none. */
export function dropProjectKeys<T>(
  map: Readonly<Record<string, T>>,
  projectPath: string,
): Readonly<Record<string, T>> {
  const prefix = `${projectPath}\0`;
  let changed = false;
  const next: Record<string, T> = {};
  for (const [k, v] of Object.entries(map)) {
    if (k.startsWith(prefix)) {
      changed = true;
    } else {
      next[k] = v;
    }
  }
  return changed ? next : map;
}

/**
 * Whether *row* counts enough new previews to load the camera's manifest again.
 * While a build runs, any new preview is enough until there is video to play at
 * *targetSec*, which the host builds first. After that, and when a file failed
 * and may be the one missing there, it is each time the previews grow by half, so
 * a long camera does not reload its list on every poll. *fullHd* says that *row*
 * counts the 1080p files too, which the host builds after all the others.
 */
export function needsNewManifest(
  manifest: VideoManifestResponse | null,
  row: VideoCameraPrepareResponse,
  targetSec: number,
  fullHd = false,
): boolean {
  if (!manifest) return row.done > 0;
  const small = [
    manifestTierSegments(manifest, "proxy_540p"),
    manifestTierSegments(manifest, "proxy_360p"),
  ];
  const large = fullHd
    ? [manifestTierSegments(manifest, "proxy_1080p_local")]
    : [];
  const sheets = manifest.sprites.length;
  const listed = [...small, ...large].reduce(
    (count, segments) => count + segments.length,
    sheets,
  );
  if (row.done < listed) return true; // Clearing the cache took some away.
  if (row.done === listed) return false;
  if (row.state !== "building" || row.done > listed * 1.5) return true;
  // The sheets and two of the three sizes: past that, 1080p files are being built.
  const smallTotal = (sheets + 2 * row.total) / 3;
  const expected = row.done > smallTotal ? [...small, ...large] : small;
  const sec = Math.min(targetSec, manifest.duration_sec);
  return (
    row.failed === 0 &&
    expected.some(
      (segments) => !findMatchingSegment(segments, sec, manifest.duration_sec),
    )
  );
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

/** The layout to draw with `count` cameras: a big grid shrinks to fit them. */
export function layoutForCameras(
  layout: CompositorLayoutKind,
  count: number,
): CompositorLayoutKind {
  if (count <= 1) return layout === "wide" ? layout : "single";
  if (!isGrid(layout)) return layout;
  const size = gridSize(layout);
  return size > 4 && size > count ? (gridOf(count) ?? layout) : layout;
}
