import { describe, expect, it } from "vitest";
import { formatSpan } from "../utils/formatSpan";
import { formatClock, formatCutsSaved, formatSeconds } from "./seconds";

describe("formatCutsSaved", () => {
  it.each([
    [0, "No cuts yet"],
    [-1, "No cuts yet"],
    [Number.NaN, "No cuts yet"],
    [Number.POSITIVE_INFINITY, "No cuts yet"],
    [Number.NEGATIVE_INFINITY, "No cuts yet"],
    [0.04, "No cuts yet"],
    [0.05, "0.1 s shorter"],
    [3.2, "3.2 s shorter"],
    [4.5, "4.5 s shorter"],
    [9.94, "9.9 s shorter"],
    [9.96, "10 s shorter"],
    [10, "10 s shorter"],
    [12.4, "12 s shorter"],
    [23.6, "24 s shorter"],
    [59.4, "59 s shorter"],
    [59.6, "1 min shorter"],
    [72, "1 min 12 s shorter"],
    [119.5, "2 min shorter"],
    [3725, "62 min 5 s shorter"],
  ])("%s reads %j", (sec, text) => {
    expect(formatCutsSaved(sec)).toBe(text);
  });

  it("never shows a trailing .0 or a 60 s", () => {
    for (const sec of [9.96, 10, 59.6, 119.5, 3600]) {
      expect(formatCutsSaved(sec)).not.toMatch(/\.0|60 s/);
    }
  });
});

describe("formatSpan", () => {
  it.each([
    [0.05, "0.1 s"],
    [3.2, "3.2 s"],
    [9.94, "9.9 s"],
    [9.96, "10 s"],
    [12.4, "12 s"],
    [59.6, "1 min"],
    [72, "1 min 12 s"],
    [119.5, "2 min"],
  ])("%s reads %j", (sec, text) => {
    expect(formatSpan(sec)).toBe(text);
  });
});

describe("formatSeconds", () => {
  it("keeps one decimal for the clips row", () => {
    expect(formatSeconds(2.94)).toBe("2.9 s");
    expect(formatSeconds(0)).toBe("0.0 s");
  });
});

describe("formatClock", () => {
  it.each([
    [83.5, "1:23.5", "1:23"],
    [59.96, "1:00.0", "1:00"],
    [0, "0:00.0", "0:00"],
    [-3, "0:00.0", "0:00"],
    [3119.99, "52:00.0", "52:00"],
    [3599.96, "1:00:00.0", "1:00:00"],
    [3725, "1:02:05.0", "1:02:05"],
    [Number.NaN, "0:00.0", "0:00"],
    [Number.POSITIVE_INFINITY, "0:00.0", "0:00"],
    [1e12, "277777777:46:40.0", "277777777:46:40"],
    [1e12 + 3600, "277777777:46:40.0", "277777777:46:40"],
    [1e308, "277777777:46:40.0", "277777777:46:40"],
  ])("shows %f s as %s, or %s whole", (seconds, tenths, whole) => {
    expect(formatClock(seconds)).toBe(tenths);
    expect(formatClock(seconds, true)).toBe(whole);
  });
});
