import { describe, expect, it } from "vitest";
import { readableOnBox, USUAL_VIDEO_COLORS } from "./videoColors";

describe("readableOnBox", () => {
  it.each([
    ["#FFFFFF", "#0F172A", true],
    ["#000000", "#FFFFFF", true],
    ["#777777", "#0F172A", true],
    ["#FFFF00", "#FFFFFF", false],
    ["#222222", "#0F172A", false],
  ])("%s on %s: %s", (text, box, readable) => {
    expect(readableOnBox({ ...USUAL_VIDEO_COLORS, text, box })).toBe(readable);
  });
});
