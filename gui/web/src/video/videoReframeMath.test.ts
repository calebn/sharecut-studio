import { describe, expect, it } from "vitest";
import type { CropReframeAspect } from "../api";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import {
  cameraFramingScopeKey,
  clampNextCaptionLines,
  clampNormalizedFrameBox,
  DEFAULT_SOURCE_ASPECT,
  deriveSourceAspect,
  extractCaptionPreviewLines,
  framingToNormalizedBox,
  hydrateCaptionsDraft,
  MIN_CROP_SPAN,
  nextCaptionsAfterSave,
  normalizedBoxToFraming,
  patchCameraFramingDefault,
  patchCaptionsOverrideMap,
  resolveSavedCameraFraming,
  splitHighlightWord,
  TARGET_ASPECT_RATIOS,
  targetAspectRatio,
} from "./videoReframeMath";

describe("videoReframeMath", () => {
  describe("deriveSourceAspect", () => {
    it("returns width / height from the first media entry with finite positive dimensions", () => {
      const cam16x9 = videoCamera({
        media: [videoCameraMedia({ width: 1920, height: 1080 })],
      });
      expect(deriveSourceAspect(cam16x9)).toBeCloseTo(16 / 9, 6);

      const cam9x16 = videoCamera({
        media: [
          videoCameraMedia({ width: 0, height: 1080 }),
          videoCameraMedia({ media_id: "media-b", width: 1080, height: 1920 }),
        ],
      });
      expect(deriveSourceAspect(cam9x16)).toBeCloseTo(9 / 16, 6);

      const rotated90 = videoCamera({
        media: [
          videoCameraMedia({
            width: 1920,
            height: 1080,
            rotation: 90,
            display_width: undefined,
            display_height: undefined,
          }),
        ],
      });
      expect(deriveSourceAspect(rotated90)).toBeCloseTo(9 / 16, 6);

      const displayWins = videoCamera({
        media: [
          videoCameraMedia({
            width: 1920,
            height: 1080,
            rotation: 0,
            display_width: 1080,
            display_height: 1920,
          }),
        ],
      });
      expect(deriveSourceAspect(displayWins)).toBeCloseTo(9 / 16, 6);

      const rotated180 = videoCamera({
        media: [videoCameraMedia({ width: 1920, height: 1080, rotation: 180 })],
      });
      expect(deriveSourceAspect(rotated180)).toBeCloseTo(16 / 9, 6);
    });

    it("falls back to DEFAULT_SOURCE_ASPECT when camera or media dimensions are missing/invalid", () => {
      expect(deriveSourceAspect(null)).toBe(DEFAULT_SOURCE_ASPECT);
      expect(deriveSourceAspect(undefined)).toBe(DEFAULT_SOURCE_ASPECT);
      expect(deriveSourceAspect(videoCamera({ media: [] }))).toBe(
        DEFAULT_SOURCE_ASPECT,
      );
      expect(
        deriveSourceAspect(
          videoCamera({
            media: [videoCameraMedia({ width: -10, height: 1080 })],
          }),
        ),
      ).toBe(DEFAULT_SOURCE_ASPECT);
      expect(
        deriveSourceAspect(
          videoCamera({
            media: [videoCameraMedia({ width: Number.NaN, height: 1080 })],
          }),
        ),
      ).toBe(DEFAULT_SOURCE_ASPECT);
    });
  });

  describe("clampNormalizedFrameBox", () => {
    it("preserves default 1-arg minSpan = 1/MAX_ZOOM for legacy callers", () => {
      expect(clampNormalizedFrameBox({ x: -1, y: -1, w: 0, h: 0 })).toEqual({
        x: 0,
        y: 0,
        w: 0.25,
        h: 0.25,
      });
    });

    it("permits narrow boxes with MIN_CROP_SPAN and prevents FP overshoot past 1.0", () => {
      const clamped = clampNormalizedFrameBox(
        { x: 0.99, y: 0.8, w: 0.079, h: 0.25 },
        MIN_CROP_SPAN,
      );
      expect(clamped).toEqual({ x: 0.921, y: 0.75, w: 0.079, h: 0.25 });
      expect(clamped.x + clamped.w).toBeLessThanOrEqual(1);
      expect(clamped.y + clamped.h).toBeLessThanOrEqual(1);
    });
  });

  describe("framingToNormalizedBox", () => {
    it("keeps 1-arg backward compatibility with 16:9 on 16:9", () => {
      expect(framingToNormalizedBox({ cx: 0.5, cy: 0.5, zoom: 1 })).toEqual({
        x: 0,
        y: 0,
        w: 1,
        h: 1,
      });
      expect(framingToNormalizedBox({ cx: 0.5, cy: 0.5, zoom: 2 })).toEqual({
        x: 0.25,
        y: 0.25,
        w: 0.5,
        h: 0.5,
      });
    });

    it("computes accurate crop dimensions across 16:9, 9:16, 1:1, and 4:5 on 16:9 and 9:16 sources", () => {
      const aspects: readonly CropReframeAspect[] = [
        "16:9",
        "9:16",
        "1:1",
        "4:5",
      ];
      expect(targetAspectRatio("4:5")).toBe(TARGET_ASPECT_RATIOS["4:5"]);

      for (const sourceAspect of [16 / 9, 9 / 16]) {
        for (const targetAspect of aspects) {
          for (const zoom of [1, 2, 4]) {
            const box = framingToNormalizedBox(
              { cx: 0.5, cy: 0.5, zoom },
              { targetAspect, sourceAspect },
            );
            expect(box.w).toBeGreaterThan(0);
            expect(box.h).toBeGreaterThan(0);
            expect(box.w).toBeLessThanOrEqual(1);
            expect(box.h).toBeLessThanOrEqual(1);
            expect(box.x).toBeGreaterThanOrEqual(0);
            expect(box.y).toBeGreaterThanOrEqual(0);
            expect(box.x + box.w).toBeLessThanOrEqual(1);
            expect(box.y + box.h).toBeLessThanOrEqual(1);
            const expectedRatio = TARGET_ASPECT_RATIOS[targetAspect];
            const realizedPixelAspect = (box.w * sourceAspect) / box.h;
            expect(realizedPixelAspect).toBeCloseTo(expectedRatio, 1);
          }
        }
      }

      // Specific geometry check: 9:16 crop on 16:9 source at zoom=1 and zoom=4.
      const portraitOnLandscape = framingToNormalizedBox(
        { cx: 0.5, cy: 0.5, zoom: 1 },
        { targetAspect: "9:16", sourceAspect: 16 / 9 },
      );
      expect(portraitOnLandscape).toEqual({
        x: 0.342,
        y: 0,
        w: 0.316,
        h: 1,
      });

      const narrowZoomed = framingToNormalizedBox(
        { cx: 0.99, cy: 0.99, zoom: 4 },
        { targetAspect: "9:16", sourceAspect: 16 / 9 },
      );
      expect(narrowZoomed.w).toBe(0.079);
      expect(narrowZoomed.h).toBe(0.25);
      expect(narrowZoomed.x).toBe(0.921);
      expect(narrowZoomed.y).toBe(0.75);
      expect(narrowZoomed.x + narrowZoomed.w).toBeLessThanOrEqual(1);
      expect(narrowZoomed.y + narrowZoomed.h).toBeLessThanOrEqual(1);

      // Specific geometry check: 16:9 crop on 9:16 source at zoom=1.
      const landscapeOnPortrait = framingToNormalizedBox(
        { cx: 0.5, cy: 0.5, zoom: 1 },
        { targetAspect: "16:9", sourceAspect: 9 / 16 },
      );
      expect(landscapeOnPortrait).toEqual({
        x: 0,
        y: 0.342,
        w: 1,
        h: 0.316,
      });
    });

    it("clamps edge centers cleanly within [0, 1]", () => {
      for (const cx of [0, 1]) {
        for (const cy of [0, 1]) {
          const box = framingToNormalizedBox(
            { cx, cy, zoom: 3 },
            { targetAspect: "4:5", sourceAspect: 16 / 9 },
          );
          expect(box.x).toBeGreaterThanOrEqual(0);
          expect(box.y).toBeGreaterThanOrEqual(0);
          expect(box.x + box.w).toBeLessThanOrEqual(1);
          expect(box.y + box.h).toBeLessThanOrEqual(1);
        }
      }
    });
  });

  describe("extractCaptionPreviewLines", () => {
    it("falls back when text is null, empty, or header-only", () => {
      expect(extractCaptionPreviewLines(null, 2)).toEqual([
        "Sample live caption preview",
      ]);
      expect(extractCaptionPreviewLines("   ", 2)).toEqual([
        "Sample live caption preview",
      ]);
      expect(
        extractCaptionPreviewLines(
          "[Script Info]\nTitle: ShareCut Captions\n",
          2,
        ),
      ).toEqual(["Sample live caption preview"]);
      expect(
        extractCaptionPreviewLines("WEBVTT\nKind: captions\nLanguage: en\n", 2),
      ).toEqual(["Sample live caption preview"]);
    });

    it("parses ASS Dialogue lines, preserves commas in text, splits \\N/\\n, and strips {...} tags", () => {
      const ass = [
        "[Script Info]",
        "Title: ShareCut Captions",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        "Dialogue: 0,0:00:00.00,0:00:02.00,Default,Host,0,0,0,,{\\b1}Hello, world\\N{\\k20}Second {\\c&HFFFFFF&}line\\nThird line",
      ].join("\n");
      expect(extractCaptionPreviewLines(ass, 2)).toEqual([
        "Hello, world",
        "Second line",
      ]);
      expect(extractCaptionPreviewLines(ass, 4)).toEqual([
        "Hello, world",
        "Second line",
        "Third line",
      ]);
      expect(extractCaptionPreviewLines(ass, 0)).toEqual(["Hello, world"]);
      expect(extractCaptionPreviewLines(ass, 10)).toEqual([
        "Hello, world",
        "Second line",
        "Third line",
      ]);
    });

    it("parses VTT and SRT cues, skips headers/NOTE/indices/timestamps, and strips markup tags", () => {
      const vtt = [
        "WEBVTT",
        "Kind: captions",
        "Language: en",
        "",
        "NOTE comment block",
        "still comment",
        "",
        "1",
        "00:00:01.000 --> 00:00:03.500",
        "<c.active>First</c> cue line",
        "<i>Second</i> cue line",
        "",
        "2",
        "00:00:04.000 --> 00:00:06.000",
        "Next cue should not mix",
      ].join("\n");
      expect(extractCaptionPreviewLines(vtt, 1)).toEqual(["First cue line"]);
      expect(extractCaptionPreviewLines(vtt, 3)).toEqual([
        "First cue line",
        "Second cue line",
      ]);

      const srt = [
        "1",
        "00:00:00,500 --> 00:00:02,000",
        "<b>Line one</b>",
        "Line two",
        "Line three",
        "Line four",
        "Line five",
      ].join("\n");
      expect(extractCaptionPreviewLines(srt, 4)).toEqual([
        "Line one",
        "Line two",
        "Line three",
        "Line four",
      ]);
    });

    it("preserves spoken digit-only cue lines and decodes VTT character entities", () => {
      const digitsOnlyVtt = [
        "WEBVTT",
        "",
        "1",
        "00:00:01.000 --> 00:00:02.500",
        "2026",
        "",
        "2",
        "00:00:03.000 --> 00:00:04.000",
        "Next cue",
      ].join("\n");
      expect(extractCaptionPreviewLines(digitsOnlyVtt, 2)).toEqual(["2026"]);

      const multiLineDigitsSrt = [
        "7",
        "00:00:01,000 --> 00:00:03,000",
        "Episode",
        "42",
        "Q&amp;A &lt;live&gt;",
      ].join("\n");
      expect(extractCaptionPreviewLines(multiLineDigitsSrt, 3)).toEqual([
        "Episode",
        "42",
        "Q&A <live>",
      ]);
    });

    it("handles plain text fallback and splitHighlightWord", () => {
      expect(
        extractCaptionPreviewLines("{\\an2}Plain <b>caption</b>\nLine 2", 2),
      ).toEqual(["Plain caption", "Line 2"]);
      expect(splitHighlightWord("Hello world today")).toEqual({
        active: "Hello",
        rest: " world today",
      });
      expect(splitHighlightWord("Solo")).toEqual({ active: "Solo", rest: "" });
      expect(splitHighlightWord("   ")).toEqual({ active: "", rest: "" });
    });
  });

  describe("normalizedBoxToFraming", () => {
    it("preserves legacy 1-arg behavior and round-trips framingToNormalizedBox across aspects and sources", () => {
      expect(
        normalizedBoxToFraming({ x: 0.25, y: 0.25, w: 0.5, h: 0.5 }),
      ).toEqual({ cx: 0.5, cy: 0.5, zoom: 2 });

      const aspects: readonly CropReframeAspect[] = [
        "16:9",
        "9:16",
        "1:1",
        "4:5",
      ];
      for (const sourceAspect of [16 / 9, 9 / 16]) {
        for (const targetAspect of aspects) {
          for (const zoom of [1, 1.5, 2.5, 4]) {
            const box = framingToNormalizedBox(
              { cx: 0.5, cy: 0.5, zoom },
              { targetAspect, sourceAspect },
            );
            const roundTrip = normalizedBoxToFraming(box, {
              targetAspect,
              sourceAspect,
            });
            expect(roundTrip.cx).toBeCloseTo(0.5, 2);
            expect(roundTrip.cy).toBeCloseTo(0.5, 2);
            expect(roundTrip.zoom).toBeCloseTo(zoom, 1);
          }
        }
      }

      const offCenter = framingToNormalizedBox(
        { cx: 0.4, cy: 0.65, zoom: 2.5 },
        { targetAspect: "9:16", sourceAspect: 16 / 9 },
      );
      const offCenterRoundTrip = normalizedBoxToFraming(offCenter, {
        targetAspect: "9:16",
        sourceAspect: 16 / 9,
      });
      expect(offCenterRoundTrip.cx).toBeCloseTo(0.4, 2);
      expect(offCenterRoundTrip.cy).toBeCloseTo(0.65, 2);
      expect(offCenterRoundTrip.zoom).toBe(2.5);
    });
  });

  describe("camera framing_default helpers", () => {
    it("resolves, clamps, scopes, and immutably patches persisted camera framing", () => {
      expect(cameraFramingScopeKey("/ep.sharecut", "cam-a")).toBe(
        "/ep.sharecut\0cam-a",
      );
      expect(resolveSavedCameraFraming(null)).toBeNull();
      expect(resolveSavedCameraFraming(videoCamera())).toBeNull();
      expect(
        resolveSavedCameraFraming(
          videoCamera({
            framing_default: {
              aspect: "4:5" as "16:9",
              cx: 0.5,
              cy: 0.5,
              zoom: 1,
            },
          }),
        ),
      ).toBeNull();
      expect(
        resolveSavedCameraFraming(
          videoCamera({
            framing_default: { aspect: "9:16", cx: 1.4, cy: -0.2, zoom: 6 },
          }),
        ),
      ).toEqual({
        aspect: "9:16",
        framing: { cx: 1, cy: 0, zoom: 4 },
      });

      const list = [
        videoCamera({ camera_id: "cam-a" }),
        videoCamera({ camera_id: "cam-b" }),
      ];
      const patched = patchCameraFramingDefault(list, "cam-b", {
        aspect: "1:1",
        cx: 0.4,
        cy: 0.6,
        zoom: 1.75,
      });
      expect(patched).not.toBe(list);
      expect(patched[0]?.framing_default).toBeUndefined();
      expect(patched[1]?.framing_default).toEqual({
        aspect: "1:1",
        cx: 0.4,
        cy: 0.6,
        zoom: 1.75,
      });
      expect(patchCameraFramingDefault(list, "missing", null)).toBe(list);
    });
  });

  describe("captions hydration helpers", () => {
    const defaults = {
      enabled: true,
      styleId: "default",
      maxLines: 2,
      fmt: "ass" as const,
      highlightActiveWord: false,
    };

    it("hydrates persisted captions config onto base with clamping and local-only reconciliation", () => {
      expect(hydrateCaptionsDraft(null, defaults)).toBe(defaults);
      expect(
        hydrateCaptionsDraft(
          { enabled: false, style_id: "  bold_gold ", max_lines: 1 },
          defaults,
        ),
      ).toEqual({
        enabled: false,
        styleId: "bold_gold",
        maxLines: 1,
        fmt: "ass",
        highlightActiveWord: false,
      });

      // Blank/null style falls back to base; out-of-range max_lines clamps to [1, 4].
      expect(
        hydrateCaptionsDraft(
          { enabled: true, style_id: "   ", max_lines: 9 },
          defaults,
        ),
      ).toEqual({
        enabled: true,
        styleId: "default",
        maxLines: 4,
        fmt: "ass",
        highlightActiveWord: false,
      });
      expect(clampNextCaptionLines(1, -5)).toBe(1);
      expect(clampNextCaptionLines(3, 5)).toBe(4);
      expect(clampNextCaptionLines(2, Number.NaN)).toBe(2);

      // Reconcile drops override when local-only fmt/highlightActiveWord match defaults.
      const saved = { enabled: false, style_id: "clean", max_lines: 3 };
      expect(
        nextCaptionsAfterSave(
          { ...defaults, enabled: false, styleId: "clean", maxLines: 3 },
          saved,
          defaults,
        ),
      ).toBeNull();
      expect(
        patchCaptionsOverrideMap(
          {
            "/ep-a": {
              ...defaults,
              enabled: false,
              styleId: "clean",
              maxLines: 3,
            },
          },
          "/ep-a",
          saved,
          defaults,
        ),
      ).toEqual({});

      // Preserves non-default fmt / highlightActiveWord while syncing server fields.
      expect(
        patchCaptionsOverrideMap(
          {
            "/ep-a": {
              enabled: true,
              styleId: "stale",
              maxLines: 1,
              fmt: "srt",
              highlightActiveWord: true,
            },
          },
          "/ep-a",
          saved,
          defaults,
        ),
      ).toEqual({
        "/ep-a": {
          enabled: false,
          styleId: "clean",
          maxLines: 3,
          fmt: "srt",
          highlightActiveWord: true,
        },
      });
    });
  });
});
