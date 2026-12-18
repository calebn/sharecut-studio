import { describe, expect, it } from "vitest";
import { FILMSTRIP_TRACK_HEIGHT_PX, planFilmstripTiles } from "./filmstripPlan";

describe("planFilmstripTiles", () => {
  it("computes exact sheetIndex, col, row, srcX, and srcY across multi-sheet sprites", () => {
    expect(FILMSTRIP_TRACK_HEIGHT_PX).toBe(40);
    // 2s per tile width (80px @ 40 px/s), 2s sprite interval, 2x2 sheets = 4 sprites/sheet.
    const plan = planFilmstripTiles({
      visibleStartSec: 0,
      visibleEndSec: 10,
      pixelsPerSec: 40,
      tileWidthPx: 80,
      tileHeightPx: 40,
      spriteIntervalSec: 2,
      sheetCols: 2,
      sheetRows: 2,
      mediaDurationSec: 20,
    });

    expect(plan.capped).toBe(false);
    expect(plan.tiles).toHaveLength(5);
    expect(
      plan.tiles.map((t) => ({
        xPx: t.xPx,
        sheet: t.sheetIndex,
        col: t.col,
        row: t.row,
        srcX: t.srcX,
        srcY: t.srcY,
      })),
    ).toEqual([
      { xPx: 0, sheet: 0, col: 0, row: 0, srcX: 0, srcY: 0 },
      { xPx: 80, sheet: 0, col: 1, row: 0, srcX: 80, srcY: 0 },
      { xPx: 160, sheet: 0, col: 0, row: 1, srcX: 0, srcY: 40 },
      { xPx: 240, sheet: 0, col: 1, row: 1, srcX: 80, srcY: 40 },
      { xPx: 320, sheet: 1, col: 0, row: 0, srcX: 0, srcY: 0 },
    ]);
  });

  it("caps emitted tiles safely under maxTiles on huge zoomed-out ranges", () => {
    const plan = planFilmstripTiles({
      visibleStartSec: 0,
      visibleEndSec: 7_200,
      pixelsPerSec: 100,
      tileWidthPx: 64,
      tileHeightPx: 40,
      spriteIntervalSec: 1,
      sheetCols: 10,
      sheetRows: 10,
      mediaDurationSec: 7_200,
      maxTiles: 64,
    });

    expect(plan.capped).toBe(true);
    expect(plan.tiles.length).toBeLessThanOrEqual(64);
    expect(plan.tiles.length).toBeGreaterThan(0);
    expect(plan.tileStrideSec).toBeGreaterThan(64 / 100);
  });

  it("fails closed on empty, negative, or non-finite inputs", () => {
    const invalidCases = [
      { visibleStartSec: 10, visibleEndSec: 5 },
      { visibleStartSec: 25, visibleEndSec: 30 },
      { pixelsPerSec: 0 },
      { tileWidthPx: -1 },
      { spriteIntervalSec: Number.NaN },
      { sheetCols: 0 },
      { mediaDurationSec: 0 },
    ];

    for (const overrides of invalidCases) {
      const plan = planFilmstripTiles({
        visibleStartSec: 0,
        visibleEndSec: 10,
        pixelsPerSec: 40,
        tileWidthPx: 80,
        tileHeightPx: 40,
        spriteIntervalSec: 2,
        sheetCols: 4,
        sheetRows: 4,
        mediaDurationSec: 20,
        ...overrides,
      });
      expect(plan.tiles).toEqual([]);
    }
  });
});
