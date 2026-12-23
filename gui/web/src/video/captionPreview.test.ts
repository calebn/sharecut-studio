import { describe, expect, it } from "vitest";
import {
  captionToShow,
  clampNextCaptionLines,
  shownCaptionSettings,
} from "./captionPreview";

describe("captionPreview", () => {
  it("shows saved caption settings within the panel's line limit", () => {
    expect(shownCaptionSettings(null)).toEqual({
      enabled: false,
      styleId: "default",
      maxLines: 2,
    });
    expect(
      shownCaptionSettings({ enabled: true, style_id: "bold", max_lines: 9 }),
    ).toEqual({ enabled: true, styleId: "bold", maxLines: 4 });
    expect(
      shownCaptionSettings({ enabled: true, style_id: "gold", max_lines: 1 })
        .styleId,
    ).toBe("default");
    expect(clampNextCaptionLines(1, -5)).toBe(1);
    expect(clampNextCaptionLines(3, 5)).toBe(4);
    expect(clampNextCaptionLines(2, Number.NaN)).toBe(2);
  });

  it("shows the caption at a moment, the next one, or a sample for a show without words", () => {
    const cue = (start_sec: number, end_sec: number, line: string) => ({
      start_sec,
      end_sec,
      lines: [line],
      margin_v: 0,
    });
    const cues = [cue(1, 2, "one"), cue(4, 5, "two")];
    const lineAt = (sec: number) => captionToShow(cues, sec, 2).lines;
    expect([0, 1.5, 2, 9].map(lineAt)).toEqual([
      ["one"],
      ["one"],
      ["two"],
      ["two"],
    ]);
    expect(captionToShow([], 0, 1).lines).toEqual(["Captions look like this"]);
    expect(captionToShow([], 0, 2).lines).toEqual([
      "Captions look",
      "like this",
    ]);
  });
});
