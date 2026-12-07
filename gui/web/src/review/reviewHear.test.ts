import { beforeEach, describe, expect, it, vi } from "vitest";
import { hearsSide, reviewHear } from "./reviewHear";

beforeEach(() => reviewHear.clear());

describe("hearsSide", () => {
  const filler = { kind: "filler" };
  it("is false with nothing selected", () => {
    expect(hearsSide(null, { waveform: true, change: true })).toBe(false);
  });
  it("is false for an unsure word, whatever it carries", () => {
    expect(
      hearsSide({ kind: "unsure-word" }, { waveform: true, change: true }),
    ).toBe(false);
  });
  it("is false for an item with neither a waveform nor a change", () => {
    expect(hearsSide(filler, { waveform: false, change: false })).toBe(false);
  });
  it.each([
    { waveform: true, change: false },
    { waveform: false, change: true },
  ])("is true for a filler with %o", (carries) => {
    expect(hearsSide(filler, carries)).toBe(true);
  });
});

describe("reviewHear", () => {
  it("holds what the stage published and forgets it on clear", () => {
    const hear = vi.fn();
    reviewHear.publish({ canHear: true, hear });
    expect(reviewHear.get().canHear).toBe(true);
    reviewHear.get().hear("B");
    expect(hear).toHaveBeenCalledWith("B");
    reviewHear.clear();
    expect(reviewHear.get().canHear).toBe(false);
    reviewHear.get().hear("A");
    expect(hear).toHaveBeenCalledTimes(1);
  });
});
