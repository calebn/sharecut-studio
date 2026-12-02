import { describe, expect, it } from "vitest";
import { heightMatches } from "./coverHeights";

describe("heightMatches", () => {
  it("accepts a height within half a pixel", () => {
    expect(heightMatches(40, 40)).toBe(true);
    expect(heightMatches(40.4, 40)).toBe(true);
    expect(heightMatches(39.6, 40)).toBe(true);
  });

  it("rejects the 26 px button the cover had before", () => {
    expect(heightMatches(26, 32)).toBe(false);
    expect(heightMatches(26, 36)).toBe(false);
    expect(heightMatches(26, 40)).toBe(false);
  });

  it("rejects a token read as rem", () => {
    expect(heightMatches(26, 2.5)).toBe(false);
  });
});
