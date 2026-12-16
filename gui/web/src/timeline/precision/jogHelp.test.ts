import { describe, expect, it } from "vitest";
import { jogHelp } from "./precisionController";

describe("jogHelp", () => {
  it("tells a trim what to do, in plain words", () => {
    expect(
      jogHelp({ kind: "trim", trackId: "t", clipId: "c", edge: "in" }),
    ).toBe(
      "Drag in the box below to trim. Slide up to go slower. Tap Done when finished.",
    );
  });

  it("says move it for another target", () => {
    expect(
      jogHelp({ kind: "fade", trackId: "t", clipId: "c", edge: "in" }),
    ).toBe(
      "Drag in the box below to move it. Slide up to go slower. Tap Done when finished.",
    );
  });
});
