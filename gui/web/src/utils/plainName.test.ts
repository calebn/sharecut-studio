import { describe, expect, it } from "vitest";
import { plainName } from "./plainName";

describe("plainName", () => {
  // As in tests/test_video_program_commands.py.
  it.each([
    ["Ann\r\n Side\u2028cam\u0000", "Ann Side cam"],
    ["Ann\uffff", "Ann"],
    ["Ann\t \u0085Side", "Ann Side"],
    ["\u200fדנה (Side)\u200e", "\u200fדנה (Side)\u200e"],
    ["👩\u200d💻", "👩\u200d💻"],
    ["Two  blanks", "Two  blanks"],
  ])("puts %j on one line and keeps its marks", (typed, saved) => {
    expect(plainName(typed)).toBe(saved);
  });
});
