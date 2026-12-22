import { describe, expect, it } from "vitest";
import {
  clampNextCaptionLines,
  extractCaptionPreviewLines,
  shownCaptionSettings,
  splitHighlightWord,
} from "./captionPreview";

describe("captionPreview", () => {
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

  it("shows saved caption settings within the panel's line limit", () => {
    expect(shownCaptionSettings(null)).toEqual({
      enabled: false,
      styleId: "default",
      maxLines: 2,
    });
    expect(
      shownCaptionSettings({ enabled: true, style_id: "bold", max_lines: 9 }),
    ).toEqual({ enabled: true, styleId: "bold", maxLines: 4 });
    expect(clampNextCaptionLines(1, -5)).toBe(1);
    expect(clampNextCaptionLines(3, 5)).toBe(4);
    expect(clampNextCaptionLines(2, Number.NaN)).toBe(2);
  });
});
