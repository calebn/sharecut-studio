import { describe, expect, it } from "vitest";
import { videoManifest } from "../test/videoMonitorFixtures";
import {
  buildCameraFilmstrip,
  filmstripTileAtSec,
  resolveSpriteSheet,
  sanitizeSpriteAssetPath,
  scrubSecFromRatio,
  spriteCellPercentLayout,
} from "./filmstripSprites";

describe("filmstripSprites", () => {
  it("fails closed on unsafe sprite URLs and path traversal", () => {
    const unsafeInputs = [
      "",
      "   ",
      "javascript:alert(1)",
      "JAVASCRIPT:alert(1)",
      "data:image/jpeg;base64,abc",
      "https://evil.example/sprite.jpg",
      "//evil.example/sprite.jpg",
      "sprites/../../secret.jpg",
      "sprites/%2e%2e/secret.jpg",
      "%6a%61%76%61%73%63%72%69%70%74:alert(1)",
      "C:\\sprites\\0000.jpg",
      "/Users/caleb/sprites/0000.jpg",
      "/etc/passwd",
      "sprites/bad\u0000key.jpg",
    ];
    for (const raw of unsafeInputs) {
      expect(sanitizeSpriteAssetPath(raw)).toBeNull();
    }

    expect(sanitizeSpriteAssetPath("sprites/fp-cam-a/0000.jpg")).toBe(
      "sprites/fp-cam-a/0000.jpg",
    );
    expect(
      sanitizeSpriteAssetPath("/api/video/sprites/fp-cam-a/0000.jpg"),
    ).toBe("/api/video/sprites/fp-cam-a/0000.jpg");
  });

  it("maps valid manifests via planFilmstripTiles with percentage CSS coords and handles out-of-range sheets", () => {
    // 2x2 grid at 2s interval => sheet 0 covers 0-8s, sheet 1 covers 8-16s (missing sheet 1 in manifest)
    const manifest = videoManifest({
      duration_sec: 16,
      sprites: [
        {
          sheet_index: 0,
          sha256: "spr0",
          byte_size: 1000,
          asset_key: "/api/video/sprites/fp-cam-a/0000.jpg",
        },
        {
          sheet_index: 2,
          sha256: "spr2",
          byte_size: 1000,
          asset_key: "javascript:alert(1)",
        },
      ],
    });

    const track = buildCameraFilmstrip({
      manifest,
      viewportWidthPx: 800,
      spriteIntervalSec: 2,
      sheetCols: 2,
      sheetRows: 2,
    });

    expect(track.durationSec).toBe(16);
    expect(track.spriteSheetCount).toBe(1);
    expect(track.capped).toBe(false);
    expect(track.tiles.length).toBeGreaterThan(0);

    const sheetZeroTile = track.tiles.find((t) => t.sheetIndex === 0);
    expect(sheetZeroTile).toBeDefined();
    expect(sheetZeroTile?.hasSpriteSheet).toBe(true);
    expect(sheetZeroTile?.sheetUrl).toBe(
      "/api/video/sprites/fp-cam-a/0000.jpg",
    );
    expect(sheetZeroTile?.assetKey).toBe(
      "/api/video/sprites/fp-cam-a/0000.jpg",
    );

    const sheetOneTile = track.tiles.find((t) => t.sheetIndex >= 1);
    expect(sheetOneTile).toBeDefined();
    expect(sheetOneTile?.hasSpriteSheet).toBe(false);
    expect(sheetOneTile?.assetKey).toBeNull();
    expect(sheetOneTile?.sheetUrl).toBeNull();
    expect(track.missingSheetCount).toBeGreaterThan(0);
  });

  it("caps emitted tiles cleanly for multi-hour media and exposes sprite percentage layout", () => {
    const manifest = videoManifest({ duration_sec: 7_200 });
    const track = buildCameraFilmstrip({
      manifest,
      maxTiles: 8,
    });

    expect(track.capped).toBe(true);
    expect(track.tiles.length).toBeLessThanOrEqual(8);
    expect(track.tiles.length).toBeGreaterThan(0);

    expect(spriteCellPercentLayout(0, 0, 10, 10)).toEqual({
      bgSizeXPct: 1000,
      bgSizeYPct: 1000,
      bgPosXPct: 0,
      bgPosYPct: 0,
    });
    expect(spriteCellPercentLayout(9, 9, 10, 10)).toEqual({
      bgSizeXPct: 1000,
      bgSizeYPct: 1000,
      bgPosXPct: 100,
      bgPosYPct: 100,
    });
    expect(spriteCellPercentLayout(0, 0, 1, 1)).toEqual({
      bgSizeXPct: 100,
      bgSizeYPct: 100,
      bgPosXPct: 0,
      bgPosYPct: 0,
    });
  });

  it("handles missing manifests, zero duration, resolveSpriteUrl hooks, and scrubbing helpers", () => {
    expect(buildCameraFilmstrip({ manifest: null }).tiles).toEqual([]);
    expect(
      buildCameraFilmstrip({
        manifest: videoManifest({ duration_sec: 0 }),
      }).tiles,
    ).toEqual([]);
    expect(
      buildCameraFilmstrip({
        manifest: videoManifest({ duration_sec: Number.NaN }),
      }).tiles,
    ).toEqual([]);

    const safeResolved = resolveSpriteSheet(
      {
        sheet_index: 0,
        sha256: "abc",
        byte_size: 123,
        asset_key: "sprites/fp-cam-a/0000.jpg",
      },
      (key) => `/api/video/cache/${key}`,
    );
    expect(safeResolved?.sheetUrl).toBe(
      "/api/video/cache/sprites/fp-cam-a/0000.jpg",
    );

    const rejectedResolved = resolveSpriteSheet(
      {
        sheet_index: 0,
        sha256: "abc",
        byte_size: 123,
        asset_key: "sprites/fp-cam-a/0000.jpg",
      },
      () => "javascript:alert(1)",
    );
    expect(rejectedResolved?.sheetUrl).toBeNull();

    expect(scrubSecFromRatio(-0.2, 120)).toBe(0);
    expect(scrubSecFromRatio(0.5, 120)).toBe(60);
    expect(scrubSecFromRatio(1.5, 120)).toBe(120);
    expect(scrubSecFromRatio(0.5, 0)).toBe(0);

    const track = buildCameraFilmstrip({
      manifest: videoManifest({ duration_sec: 60 }),
    });
    const nearest = filmstripTileAtSec(track, 30);
    expect(nearest).not.toBeNull();
    expect(Math.abs((nearest?.sourceSec ?? 0) - 30)).toBeLessThanOrEqual(
      track.tileStrideSec,
    );
  });
});
