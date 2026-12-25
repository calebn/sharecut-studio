import { describe, expect, it } from "vitest";
import { ASPECT_RATIOS, type AspectRatio } from "./compositorLayout";
import {
  computeOverlayAlpha,
  createMediaOverlay,
  createSpeakerLowerThird,
  DEFAULT_LOWER_THIRD_DURATION_SEC,
  type LowerThirdAlignment,
  PHONE_MAX_OVERLAY_ROWS,
  PORTRAIT_BOTTOM_SAFE_MARGIN_FRAC,
  planOverlayFrameLayers,
  resolveOverlayRect,
  type VideoOverlay,
} from "./videoOverlaysModel";

function makeBroll(
  overlayId: string,
  startSec: number,
  endSec: number,
  row = 0,
  sourceStartSec = 0,
  opacity = 1,
): VideoOverlay {
  return createMediaOverlay({
    overlayId,
    kind: "broll",
    assetId: "broll-1",
    startSec,
    endSec,
    row,
    sourceStartSec,
    opacity,
  });
}

function makeStill(
  overlayId: string,
  startSec: number,
  endSec: number,
  row = 0,
): VideoOverlay {
  return createMediaOverlay({
    overlayId,
    kind: "still",
    assetId: "slide-1",
    startSec,
    endSec,
    row,
    fitMode: "contain",
  });
}

describe("videoOverlaysModel", () => {
  describe("constants", () => {
    it("exports the canonical values", () => {
      expect(PHONE_MAX_OVERLAY_ROWS).toBe(1);
      expect(DEFAULT_LOWER_THIRD_DURATION_SEC).toBe(4.0);
      expect(PORTRAIT_BOTTOM_SAFE_MARGIN_FRAC).toBeGreaterThanOrEqual(0.28);
    });
  });

  describe("builders: lower thirds and media overlays", () => {
    it("creates speaker lower third with slugified ID and its own duration", () => {
      const lt = createSpeakerLowerThird({
        speakerId: "host/alice",
        displayName: "Alice Rivera",
        subtitle: "Host",
        startSec: 12.5,
        durationSec: 5,
        alignment: "center",
        pinned: true,
      });
      expect(lt.overlayId).toBe("lt-host-alice-12500");
      expect(lt.kind).toBe("lower_third");
      expect(lt.startSec).toBe(12.5);
      expect(lt.endSec).toBe(17.5);
      expect(lt.pinned).toBe(true);
      expect(lt.content).toEqual({
        kind: "lower_third",
        speakerId: "host/alice",
        displayName: "Alice Rivera",
        subtitle: "Host",
        alignment: "center",
        fadeInSec: 0.25,
        fadeOutSec: 0.25,
      });

      const fallbackSlug = createSpeakerLowerThird({
        speakerId: "///",
        displayName: "Guest",
        startSec: 0,
      });
      expect(fallbackSlug.overlayId).toBe("lt-speaker-0");
    });

    it("rejects blank strings and C0/DEL/C1 control characters in lower thirds", () => {
      const badInputs: unknown[] = [
        { speakerId: "  ", displayName: "Alice", startSec: 0 },
        { speakerId: "alice", displayName: "", startSec: 0 },
        { speakerId: "a\x01b", displayName: "Alice", startSec: 0 },
        { speakerId: "alice", displayName: "Alice\r\nBad", startSec: 0 },
        {
          speakerId: "alice",
          displayName: "Alice",
          subtitle: "ok\x80",
          startSec: 0,
        },
        {
          overlayId: "bad\x7fid",
          speakerId: "alice",
          displayName: "Alice",
          startSec: 0,
        },
      ];
      for (const bad of badInputs) {
        expect(() =>
          createSpeakerLowerThird(
            bad as Parameters<typeof createSpeakerLowerThird>[0],
          ),
        ).toThrow(RangeError);
      }
    });

    it("enforces broll muteAudio default and still sourceStartSec === 0", () => {
      const broll = createMediaOverlay({
        overlayId: "b1",
        kind: "broll",
        assetId: "clip-1",
        startSec: 1,
        endSec: 4,
      });
      expect(broll.content.kind).toBe("broll");
      if (broll.content.kind === "broll") {
        expect(broll.content.muteAudio).toBe(true);
        expect(broll.content.fitMode).toBe("cover");
      }

      expect(() =>
        createMediaOverlay({
          overlayId: "s-bad",
          kind: "still",
          assetId: "img-1",
          startSec: 0,
          endSec: 2,
          sourceStartSec: 1.5,
        }),
      ).toThrow(RangeError);

      expect(() =>
        createMediaOverlay({
          overlayId: "b-bad-op",
          kind: "broll",
          assetId: "clip-1",
          startSec: 0,
          endSec: 2,
          opacity: 0,
        }),
      ).toThrow(RangeError);
    });
  });

  describe("aspect-aware geometry, fade alpha, z-order, and audio sovereignty", () => {
    it("computes even-aligned contained rects for all 4 aspects x 3 alignments", () => {
      const dims: Record<AspectRatio, readonly [number, number]> = {
        "16:9": [1920, 1080],
        "9:16": [1080, 1920],
        "1:1": [1080, 1080],
        "4:5": [1080, 1350],
      };
      for (const aspectRatio of Object.keys(ASPECT_RATIOS) as AspectRatio[]) {
        const [cw, ch] = dims[aspectRatio];
        for (const alignment of [
          "left",
          "center",
          "right",
        ] as const satisfies readonly LowerThirdAlignment[]) {
          const rect = resolveOverlayRect({
            kind: "lower_third",
            aspectRatio,
            canvasWidth: cw,
            canvasHeight: ch,
            alignment,
          });
          expect(rect.x % 2).toBe(0);
          expect(rect.y % 2).toBe(0);
          expect(rect.width % 2).toBe(0);
          expect(rect.height % 2).toBe(0);
          expect(rect.x).toBeGreaterThanOrEqual(0);
          expect(rect.y).toBeGreaterThanOrEqual(0);
          expect(rect.x + rect.width).toBeLessThanOrEqual(cw);
          expect(rect.y + rect.height).toBeLessThanOrEqual(ch);
        }

        const cover = resolveOverlayRect({
          kind: "broll",
          aspectRatio,
          canvasWidth: cw,
          canvasHeight: ch,
          fitMode: "cover",
        });
        expect(cover).toEqual({ x: 0, y: 0, width: cw, height: ch });

        const contain = resolveOverlayRect({
          kind: "still",
          aspectRatio,
          canvasWidth: cw,
          canvasHeight: ch,
          fitMode: "contain",
          sourceWidth: 3840,
          sourceHeight: 2160,
        });
        expect(contain.width % 2).toBe(0);
        expect(contain.height % 2).toBe(0);
        expect(contain.x + contain.width).toBeLessThanOrEqual(cw);
        expect(contain.y + contain.height).toBeLessThanOrEqual(ch);
      }

      // 9:16 portrait lower-third clears >= 28% social bottom chrome
      const portrait = resolveOverlayRect({
        kind: "lower_third",
        aspectRatio: "9:16",
        canvasWidth: 1080,
        canvasHeight: 1920,
      });
      const clearance = 1920 - (portrait.y + portrait.height);
      expect(clearance / 1920).toBeGreaterThanOrEqual(0.28);

      // Odd canvas size still produces even-aligned rects strictly inside canvas
      const odd = resolveOverlayRect({
        kind: "still",
        aspectRatio: "16:9",
        canvasWidth: 1921,
        canvasHeight: 1081,
        fitMode: "cover",
      });
      expect(odd).toEqual({ x: 0, y: 0, width: 1920, height: 1080 });
    });

    it("computes half-open [startSec, endSec) alpha with proportional fade clamping", () => {
      const lt = createSpeakerLowerThird({
        overlayId: "lt1",
        speakerId: "alice",
        displayName: "Alice",
        startSec: 1.0,
        durationSec: 4.0,
        fadeInSec: 0.25,
        fadeOutSec: 0.25,
      });
      expect(computeOverlayAlpha(lt, 0.99)).toBe(0);
      expect(computeOverlayAlpha(lt, 1.0)).toBe(0);
      expect(computeOverlayAlpha(lt, 1.125)).toBeCloseTo(0.5);
      expect(computeOverlayAlpha(lt, 2.5)).toBeCloseTo(1.0);
      expect(computeOverlayAlpha(lt, 4.875)).toBeCloseTo(0.5);
      expect(computeOverlayAlpha(lt, 5.0)).toBe(0);

      // Overlapping fades: duration=0.2, fadeIn=0.3, fadeOut=0.1 -> scaled to 0.15 & 0.05
      const short = createMediaOverlay({
        overlayId: "short",
        kind: "broll",
        assetId: "b1",
        startSec: 10,
        endSec: 10.2,
        opacity: 0.8,
        fadeInSec: 0.3,
        fadeOutSec: 0.1,
      });
      expect(computeOverlayAlpha(short, 10.075)).toBeCloseTo(0.4);
      expect(computeOverlayAlpha(short, 10.15)).toBeCloseTo(0.8);
      expect(computeOverlayAlpha(short, 10.175)).toBeCloseTo(0.4);
    });

    it("plans active layers in deterministic (row, startSec, overlayId) z-order", () => {
      const b0 = makeBroll("b-row0", 1, 5, 0, 0, 0.8);
      const s0 = makeStill("a-row0-same", 1, 5, 0);
      const lt1 = createSpeakerLowerThird({
        overlayId: "lt-row1",
        speakerId: "alice",
        displayName: "Alice",
        startSec: 1,
        durationSec: 4,
        row: 1,
      });
      const later = makeStill("later", 5, 8, 0);

      const layers = planOverlayFrameLayers({
        overlays: [lt1, b0, later, s0],
        tSec: 2.5,
        aspectRatio: "16:9",
        canvasWidth: 1920,
        canvasHeight: 1080,
        sourceDims: { "slide-1": [1080, 1920] },
      });
      expect(layers.map((l) => l.overlay.overlayId)).toEqual([
        "a-row0-same",
        "b-row0",
        "lt-row1",
      ]);
      expect(layers.map((l) => l.zIndex)).toEqual([0, 1, 2]);
      expect(layers[0]?.rect.width).toBeLessThan(1920);
      expect(layers[1]?.alpha).toBeCloseTo(0.8);
      expect(layers[2]?.alpha).toBeCloseTo(1.0);
    });
  });

  describe("runtime RangeError guards", () => {
    it("rejects malformed objects, non-arrays, bad enums, NaN/Infinity/-1, and prototype keys", () => {
      const protoPolluted = JSON.parse('{"__proto__":{"x":1}}') as unknown;
      const badConstructor = { constructor: "x" } as unknown;

      for (const input of [protoPolluted, badConstructor, new Map(), []]) {
        expect(() =>
          createSpeakerLowerThird(
            input as Parameters<typeof createSpeakerLowerThird>[0],
          ),
        ).toThrow(RangeError);
      }

      expect(() =>
        createMediaOverlay({
          overlayId: "constructor",
          kind: "broll",
          assetId: "a1",
          startSec: 0,
          endSec: 1,
        }),
      ).toThrow(RangeError);
      expect(() =>
        createMediaOverlay({
          overlayId: "b1",
          kind: "lower_third" as unknown as "broll",
          assetId: "a1",
          startSec: 0,
          endSec: 1,
        }),
      ).toThrow(RangeError);
      expect(() =>
        createMediaOverlay({
          overlayId: "b1",
          kind: "broll",
          assetId: "a1",
          startSec: -1,
          endSec: 1,
        }),
      ).toThrow(RangeError);
      expect(() =>
        createMediaOverlay({
          overlayId: "b1",
          kind: "broll",
          assetId: "a1",
          startSec: 0,
          endSec: 1,
          row: true as unknown as number,
        }),
      ).toThrow(RangeError);

      expect(() =>
        resolveOverlayRect({
          kind: "broll",
          aspectRatio: "21:9" as AspectRatio,
          canvasWidth: 1920,
          canvasHeight: 1080,
        }),
      ).toThrow(RangeError);
      expect(() =>
        resolveOverlayRect({
          kind: "broll",
          aspectRatio: "16:9",
          canvasWidth: Number.NaN,
          canvasHeight: 1080,
        }),
      ).toThrow(RangeError);
      expect(() =>
        computeOverlayAlpha(makeBroll("b1", 0, 2), Number.POSITIVE_INFINITY),
      ).toThrow(RangeError);
      expect(() =>
        planOverlayFrameLayers({
          overlays: [makeBroll("b1", 0, 2)],
          tSec: 1,
          aspectRatio: "16:9",
          canvasWidth: 1920,
          canvasHeight: 1080,
          sourceDims: { toString: [100, 100] } as unknown as Record<
            string,
            readonly [number, number]
          >,
        }),
      ).toThrow(RangeError);
    });
  });
});
