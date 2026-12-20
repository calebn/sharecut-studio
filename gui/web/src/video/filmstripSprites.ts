/**
 * Pure sprite-sheet filmstrip resolver (`#6035` VID-08, `#6260`).
 *
 * Maps a camera's proxy manifest + `planFilmstripTiles` output into fail-closed
 * sprite URLs/asset keys and percentage CSS coordinates without touching DOM,
 * window, or store APIs.
 */

import type {
  VideoManifestResponse,
  VideoManifestSpriteResponse,
} from "../api/videoMonitor";
import {
  FILMSTRIP_TRACK_HEIGHT_PX,
  type FilmstripTileSlot,
  planFilmstripTiles,
} from "./filmstripPlan";

export const DEFAULT_SPRITE_INTERVAL_SEC = 2;
export const DEFAULT_SPRITE_TILE_WIDTH_PX = 160;
export const DEFAULT_SPRITE_TILE_HEIGHT_PX = 90;
export const DEFAULT_SPRITE_COLS = 10;
export const DEFAULT_SPRITE_ROWS = 10;
export const DEFAULT_FILMSTRIP_BAR_WIDTH_PX = 960;
export const DEFAULT_MAX_BAR_TILES = 64;

const SCHEME_OR_DRIVE_RE = /^(?:[a-z][a-z0-9+.-]*:|\/\/|[a-z]:[\\/])/i;
const HOST_ROOT_RE =
  /^\/(?:Users|home|Volumes|var|tmp|private|etc|opt|root|mnt|media|srv)(?:\/|$)/i;

export type SafeSpriteSheet = {
  readonly sheetIndex: number;
  readonly assetKey: string;
  readonly sheetUrl: string | null;
};

export type ResolvedFilmstripTile = FilmstripTileSlot & {
  readonly leftPct: number;
  readonly widthPct: number;
  readonly assetKey: string | null;
  readonly sheetUrl: string | null;
  readonly bgSizeXPct: number;
  readonly bgSizeYPct: number;
  readonly bgPosXPct: number;
  readonly bgPosYPct: number;
  readonly hasSpriteSheet: boolean;
};

export type FilmstripTrackModel = {
  readonly durationSec: number;
  readonly tileStrideSec: number;
  readonly capped: boolean;
  readonly sheetCols: number;
  readonly sheetRows: number;
  readonly spriteIntervalSec: number;
  readonly spriteSheetCount: number;
  readonly missingSheetCount: number;
  readonly tiles: readonly ResolvedFilmstripTile[];
};

export type BuildCameraFilmstripInput = {
  readonly manifest: VideoManifestResponse | null;
  readonly viewportWidthPx?: number;
  readonly maxTiles?: number;
  readonly spriteIntervalSec?: number;
  readonly sheetCols?: number;
  readonly sheetRows?: number;
  readonly resolveSpriteUrl?: (
    safeAssetKey: string,
    sheetIndex: number,
  ) => string | null;
};

function hasControlChars(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

function hasCleanPathSegments(value: string): boolean {
  const collapsed = value.replace(/\/+/g, "/");
  return (
    !value.includes("\\") &&
    !HOST_ROOT_RE.test(collapsed) &&
    !collapsed.split(/[/?#]/).includes("..")
  );
}

/**
 * Validates relative sprite `asset_key` / web `/api/...` paths and rejects
 * URL schemes, protocol-relative URLs, drive roots, traversal, and host paths.
 */
export function sanitizeSpriteAssetPath(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;

  let cur = trimmed;
  for (let depth = 0; depth <= 8; depth += 1) {
    if (!cur || hasControlChars(cur) || SCHEME_OR_DRIVE_RE.test(cur)) {
      return null;
    }
    if (!hasCleanPathSegments(cur)) {
      return null;
    }
    if (!cur.includes("%")) {
      return trimmed;
    }
    if (depth === 8) return null;
    try {
      const next = decodeURIComponent(cur).trim();
      if (next === cur) {
        return trimmed;
      }
      cur = next;
    } catch {
      return null;
    }
  }
  return null;
}

function isDirectWebSpriteUrl(safePath: string): boolean {
  return safePath.startsWith("/api/") || safePath.startsWith("/sprites/");
}

/** Sanitizes a manifest sprite sheet entry and resolves an optional HTTP URL. */
export function resolveSpriteSheet(
  sprite: VideoManifestSpriteResponse,
  resolveSpriteUrl?: (
    safeAssetKey: string,
    sheetIndex: number,
  ) => string | null,
): SafeSpriteSheet | null {
  if (!Number.isInteger(sprite.sheet_index) || sprite.sheet_index < 0) {
    return null;
  }
  const safeKey = sanitizeSpriteAssetPath(sprite.asset_key);
  if (safeKey === null) {
    return null;
  }
  let sheetUrl: string | null = null;
  if (resolveSpriteUrl) {
    const candidate = sanitizeSpriteAssetPath(
      resolveSpriteUrl(safeKey, sprite.sheet_index),
    );
    sheetUrl =
      candidate !== null && candidate.startsWith("/") ? candidate : null;
  } else if (isDirectWebSpriteUrl(safeKey)) {
    sheetUrl = safeKey;
  }
  return {
    sheetIndex: sprite.sheet_index,
    assetKey: safeKey,
    sheetUrl,
  };
}

/** Converts grid `(col, row)` into CSS percentage `background-position` + `size`. */
export function spriteCellPercentLayout(
  col: number,
  row: number,
  cols: number,
  rows: number,
): {
  readonly bgSizeXPct: number;
  readonly bgSizeYPct: number;
  readonly bgPosXPct: number;
  readonly bgPosYPct: number;
} {
  const safeCols = Number.isInteger(cols) && cols > 0 ? cols : 1;
  const safeRows = Number.isInteger(rows) && rows > 0 ? rows : 1;
  const clampedCol = Math.max(0, Math.min(safeCols - 1, Math.floor(col)));
  const clampedRow = Math.max(0, Math.min(safeRows - 1, Math.floor(row)));

  return {
    bgSizeXPct: safeCols * 100,
    bgSizeYPct: safeRows * 100,
    bgPosXPct: safeCols > 1 ? (clampedCol / (safeCols - 1)) * 100 : 0,
    bgPosYPct: safeRows > 1 ? (clampedRow / (safeRows - 1)) * 100 : 0,
  };
}

function emptyTrackModel(
  sheetCols: number,
  sheetRows: number,
  spriteIntervalSec: number,
): FilmstripTrackModel {
  return {
    durationSec: 0,
    tileStrideSec: 0,
    capped: false,
    sheetCols,
    sheetRows,
    spriteIntervalSec,
    spriteSheetCount: 0,
    missingSheetCount: 0,
    tiles: [],
  };
}

/** Builds deterministic, fail-closed filmstrip scrub bar tiles from a camera manifest. */
export function buildCameraFilmstrip(
  input: BuildCameraFilmstripInput,
): FilmstripTrackModel {
  const cols =
    input.sheetCols !== undefined &&
    Number.isInteger(input.sheetCols) &&
    input.sheetCols > 0
      ? input.sheetCols
      : DEFAULT_SPRITE_COLS;
  const rows =
    input.sheetRows !== undefined &&
    Number.isInteger(input.sheetRows) &&
    input.sheetRows > 0
      ? input.sheetRows
      : DEFAULT_SPRITE_ROWS;
  const intervalSec =
    input.spriteIntervalSec !== undefined &&
    Number.isFinite(input.spriteIntervalSec) &&
    input.spriteIntervalSec > 0
      ? input.spriteIntervalSec
      : DEFAULT_SPRITE_INTERVAL_SEC;

  const manifest = input.manifest;
  if (
    !manifest ||
    !Number.isFinite(manifest.duration_sec) ||
    manifest.duration_sec <= 0
  ) {
    return emptyTrackModel(cols, rows, intervalSec);
  }

  const sheetMap = new Map<number, SafeSpriteSheet>();
  for (const rawSheet of manifest.sprites) {
    const resolved = resolveSpriteSheet(rawSheet, input.resolveSpriteUrl);
    if (resolved && !sheetMap.has(resolved.sheetIndex)) {
      sheetMap.set(resolved.sheetIndex, resolved);
    }
  }

  const viewportWidthPx =
    input.viewportWidthPx !== undefined &&
    Number.isFinite(input.viewportWidthPx) &&
    input.viewportWidthPx > 0
      ? input.viewportWidthPx
      : null;
  const durationSec = manifest.duration_sec;
  const tileWidthPx =
    (DEFAULT_SPRITE_TILE_WIDTH_PX / DEFAULT_SPRITE_TILE_HEIGHT_PX) *
    FILMSTRIP_TRACK_HEIGHT_PX;
  const pixelsPerSec =
    viewportWidthPx !== null
      ? viewportWidthPx / durationSec
      : tileWidthPx / intervalSec;
  const totalWidthPx = Math.max(1e-6, durationSec * pixelsPerSec);

  const plan = planFilmstripTiles({
    visibleStartSec: 0,
    visibleEndSec: durationSec,
    pixelsPerSec,
    tileWidthPx,
    tileHeightPx: FILMSTRIP_TRACK_HEIGHT_PX,
    spriteIntervalSec: intervalSec,
    sheetCols: cols,
    sheetRows: rows,
    mediaDurationSec: durationSec,
    maxTiles: input.maxTiles ?? DEFAULT_MAX_BAR_TILES,
  });

  let missingSheetCount = 0;
  const tiles: ResolvedFilmstripTile[] = plan.tiles.map((slot) => {
    const sheet = sheetMap.get(slot.sheetIndex) ?? null;
    if (sheet === null) {
      missingSheetCount += 1;
    }
    const leftPct = Math.max(0, Math.min(100, (slot.xPx / totalWidthPx) * 100));
    const maxRemainingWidth = Math.max(0, 100 - leftPct);
    const widthPct = Math.max(
      0,
      Math.min(maxRemainingWidth, (slot.widthPx / totalWidthPx) * 100),
    );
    const layout = spriteCellPercentLayout(slot.col, slot.row, cols, rows);

    return {
      ...slot,
      leftPct,
      widthPct,
      assetKey: sheet?.assetKey ?? null,
      sheetUrl: sheet?.sheetUrl ?? null,
      ...layout,
      hasSpriteSheet: sheet !== null,
    };
  });

  return {
    durationSec,
    tileStrideSec: plan.tileStrideSec,
    capped: plan.capped,
    sheetCols: cols,
    sheetRows: rows,
    spriteIntervalSec: intervalSec,
    spriteSheetCount: sheetMap.size,
    missingSheetCount,
    tiles,
  };
}

/** Clamps a `[0, 1]` horizontal pointer ratio to `[0, durationSec]`. */
export function scrubSecFromRatio(ratio: number, durationSec: number): number {
  if (
    !Number.isFinite(ratio) ||
    !Number.isFinite(durationSec) ||
    durationSec <= 0
  ) {
    return 0;
  }
  const clampedRatio = Math.max(0, Math.min(1, ratio));
  return clampedRatio * durationSec;
}

/** Finds the closest resolved tile for a timestamp readout. */
export function filmstripTileAtSec(
  track: FilmstripTrackModel,
  sec: number,
): ResolvedFilmstripTile | null {
  if (track.tiles.length === 0 || !Number.isFinite(sec)) {
    return null;
  }
  let best = track.tiles[0] ?? null;
  let bestDist = best ? Math.abs(best.sourceSec - sec) : Infinity;
  for (let i = 1; i < track.tiles.length; i += 1) {
    const candidate = track.tiles[i];
    if (!candidate) continue;
    const dist = Math.abs(candidate.sourceSec - sec);
    if (dist < bestDist) {
      best = candidate;
      bestDist = dist;
    }
  }
  return best;
}
