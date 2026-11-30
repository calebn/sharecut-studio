import { describe, expect, it } from "vitest";
import { timeLeftText } from "./timeLeft";

describe("timeLeftText", () => {
  it.each([
    [null, undefined],
    [undefined, undefined],
    [-3, undefined],
    [Number.NaN, undefined],
    [0, "a few seconds left"],
    [9, "a few seconds left"],
    [10, "about 10 s left"],
    [27, "about 25 s left"],
    [28, "about 30 s left"],
    [57, "about 55 s left"],
    [58, "about 1 min left"],
    [92, "about 2 min left"],
    [149, "about 2 min left"],
    [150, "about 3 min left"],
  ])("says %s as %s", (sec, text) => {
    expect(timeLeftText(sec)).toBe(text);
  });
});
