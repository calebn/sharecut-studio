import { describe, expect, it } from "vitest";
import { captionMoment } from "./captionCues";

const cues = [
  { start_sec: 1, end_sec: 2, lines: ["a"], margin_v: 0 },
  { start_sec: 2, end_sec: 3.5, lines: ["b"], margin_v: 0 },
  { start_sec: 6, end_sec: 7, lines: ["c"], margin_v: 0 },
];

describe("captionMoment", () => {
  it.each([
    [0, -1, 0],
    [1, 0, 1],
    [1.99, 0, 1],
    [2, 1, 2],
    [3.5, -1, 2],
    [6.5, 2, 3],
    [9, -1, 3],
  ])("at %d s shows %d and has %d next", (sec, shown, next) => {
    expect(captionMoment(cues, sec)).toEqual({ shown, next });
  });

  it("has nothing in a show without words", () => {
    expect(captionMoment([], 4)).toEqual({ shown: -1, next: 0 });
  });
});
