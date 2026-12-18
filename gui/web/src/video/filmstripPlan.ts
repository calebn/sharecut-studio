/**
 * Pure deterministic filmstrip tile planner (`#6035` VID-08: 40 px filmstrips).
 *
 * Computes visible sprite-sheet tile slots for a timeline viewport without
 * touching DOM or canvas APIs, clamping extreme zooms safely and failing closed
 * on invalid or empty ranges.
 */

export const FILMSTRIP_TRACK_HEIGHT_PX = 40;
export const DEFAULT_MAX_FILMSTRIP_TILES = 512;

export type FilmstripPlanInput = {
  readonly visibleStartSec: number;
  readonly visibleEndSec: number;
  readonly pixelsPerSec: number;
  readonly tileWidthPx: number;
  readonly tileHeightPx: number;
  readonly spriteIntervalSec: number;
  readonly sheetCols: number;
  readonly sheetRows: number;
  readonly mediaDurationSec: number;
  readonly maxTiles?: number;
};

export type FilmstripTileSlot = {
  readonly xPx: number;
  readonly widthPx: number;
  readonly sourceSec: number;
  readonly spriteIndex: number;
  readonly sheetIndex: number;
  readonly col: number;
  readonly row: number;
  readonly srcX: number;
  readonly srcY: number;
};

export type FilmstripPlan = {
  readonly tiles: readonly FilmstripTileSlot[];
  readonly tileWidthPx: number;
  readonly tileHeightPx: number;
  readonly capped: boolean;
  readonly tileStrideSec: number;
};

function isPositiveFinite(value: number): boolean {
  return Number.isFinite(value) && value > 0;
}

export function planFilmstripTiles(input: FilmstripPlanInput): FilmstripPlan {
  const safeMaxTiles =
    input.maxTiles !== undefined && Number.isFinite(input.maxTiles)
      ? Math.max(1, Math.floor(input.maxTiles))
      : DEFAULT_MAX_FILMSTRIP_TILES;

  const tileWidth = isPositiveFinite(input.tileWidthPx) ? input.tileWidthPx : 0;
  const tileHeight = isPositiveFinite(input.tileHeightPx)
    ? input.tileHeightPx
    : 0;

  if (
    !Number.isFinite(input.visibleStartSec) ||
    !Number.isFinite(input.visibleEndSec) ||
    !isPositiveFinite(input.pixelsPerSec) ||
    tileWidth <= 0 ||
    tileHeight <= 0 ||
    !isPositiveFinite(input.spriteIntervalSec) ||
    !isPositiveFinite(input.sheetCols) ||
    !isPositiveFinite(input.sheetRows) ||
    !isPositiveFinite(input.mediaDurationSec)
  ) {
    return {
      tiles: [],
      tileWidthPx: tileWidth,
      tileHeightPx: tileHeight,
      capped: false,
      tileStrideSec: 0,
    };
  }

  const startSec = Math.max(0, input.visibleStartSec);
  const endSec = Math.min(input.mediaDurationSec, input.visibleEndSec);
  if (endSec <= startSec) {
    return {
      tiles: [],
      tileWidthPx: tileWidth,
      tileHeightPx: tileHeight,
      capped: false,
      tileStrideSec: 0,
    };
  }

  const cols = Math.floor(input.sheetCols);
  const rows = Math.floor(input.sheetRows);
  if (cols <= 0 || rows <= 0) {
    return {
      tiles: [],
      tileWidthPx: tileWidth,
      tileHeightPx: tileHeight,
      capped: false,
      tileStrideSec: 0,
    };
  }

  const baseTileSec = tileWidth / input.pixelsPerSec;
  const rawFirstIdx = Math.floor(startSec / baseTileSec);
  const rawLastIdx = Math.max(rawFirstIdx, Math.ceil(endSec / baseTileSec) - 1);
  const rawCount = rawLastIdx - rawFirstIdx + 1;
  const stepSlots = Math.max(1, Math.ceil(rawCount / safeMaxTiles));
  const capped = rawCount > safeMaxTiles;
  const tileStrideSec = baseTileSec * stepSlots;
  const spritesPerSheet = cols * rows;
  const maxMediaSec = Math.max(0, input.mediaDurationSec - 1e-6);

  const tiles: FilmstripTileSlot[] = [];
  for (
    let slotIdx = rawFirstIdx;
    slotIdx <= rawLastIdx && tiles.length < safeMaxTiles;
    slotIdx += stepSlots
  ) {
    const slotStartSec = slotIdx * baseTileSec;
    const slotEndSec = Math.min(endSec, slotStartSec + tileStrideSec);
    if (slotEndSec <= startSec) continue;

    const clampedStart = Math.max(startSec, slotStartSec);
    const xPx = (slotStartSec - input.visibleStartSec) * input.pixelsPerSec;
    const rawWidthPx = (slotEndSec - slotStartSec) * input.pixelsPerSec;
    const widthPx = Math.max(0, Math.min(tileWidth * stepSlots, rawWidthPx));
    if (widthPx <= 0) continue;

    const sampleSec = Math.min(
      maxMediaSec,
      Math.max(0, (clampedStart + slotEndSec) / 2),
    );
    const spriteIndex = Math.max(
      0,
      Math.floor(sampleSec / input.spriteIntervalSec),
    );
    const sheetIndex = Math.floor(spriteIndex / spritesPerSheet);
    const inSheet = spriteIndex % spritesPerSheet;
    const row = Math.floor(inSheet / cols);
    const col = inSheet % cols;

    tiles.push({
      xPx,
      widthPx,
      sourceSec: sampleSec,
      spriteIndex,
      sheetIndex,
      col,
      row,
      srcX: col * tileWidth,
      srcY: row * tileHeight,
    });
  }

  return {
    tiles,
    tileWidthPx: tileWidth,
    tileHeightPx: tileHeight,
    capped,
    tileStrideSec,
  };
}
