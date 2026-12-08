import { describe, expect, it } from "vitest";
import { pendingCutsAudio } from "./pendingOffersCut";

describe("pendingCutsAudio", () => {
  it.each([
    ["cut", true],
    ["shorten", false],
    ["lower", false],
    [null, true],
    [undefined, true],
    ["leave", false],
  ] as const)("a remove suggesting %s: %s", (suggested_action, expected) => {
    expect(pendingCutsAudio({ type: "remove", suggested_action })).toBe(
      expected,
    );
  });

  it.each(["shorten", "lower"] as const)(
    "an exact-range or timeline remove suggesting %s still cuts",
    (suggested_action) => {
      expect(
        pendingCutsAudio({
          type: "remove",
          suggested_action,
          exact_range: { intervals: [] } as never,
        }),
      ).toBe(true);
      expect(
        pendingCutsAudio({
          type: "remove",
          suggested_action,
          timebase: "timeline",
        }),
      ).toBe(true);
    },
  );

  it.each(["mute", "split", "add_chapter", "apply_ducking", "set_envelope"])(
    "%s removes no audio",
    (type) => {
      expect(pendingCutsAudio({ type, suggested_action: null })).toBe(false);
    },
  );
});
