import { describe, expect, it } from "vitest";
import { videoManifest, videoPrepareRow } from "../test/videoMonitorFixtures";
import { needsNewManifest } from "./monitorHelpers";

describe("needsNewManifest", () => {
  // The fixture lists three previews: one sheet, and 0 to 60 s of each tier of a 120 s camera.
  it.each([
    ["ready", 3, 30, false],
    ["ready", 4, 30, true],
    ["cancelled", 4, 30, true],
    ["building", 4, 30, false],
    ["building", 5, 30, true],
    ["building", 3, 90, false],
    ["building", 4, 90, true],
  ] as const)(
    "%s with %i built, looking at %i s: %s",
    (state, done, targetSec, expected) => {
      expect(
        needsNewManifest(
          videoManifest(),
          videoPrepareRow({ state, done }),
          targetSec,
        ),
      ).toBe(expected);
    },
  );

  it("takes the last segment for a playhead past the camera's end", () => {
    const { tiers } = videoManifest();
    const row = videoPrepareRow({ state: "building", done: 4 });
    const whole = videoManifest({ duration_sec: 60, tiers });
    expect(needsNewManifest(whole, row, 500)).toBe(false);
    expect(needsNewManifest(videoManifest(), row, 500)).toBe(true);
  });

  it("does not wait for a segment that may have failed", () => {
    const row = videoPrepareRow({ state: "building", done: 4, failed: 1 });
    expect(needsNewManifest(videoManifest(), row, 90)).toBe(false);
  });

  it("wants the phone's own size there too before it waits", () => {
    const { tiers } = videoManifest();
    const manifest = videoManifest({ tiers: { "540p": tiers["540p"] ?? [] } });
    const row = videoPrepareRow({ state: "building", done: 3 });
    expect(needsNewManifest(manifest, row, 30)).toBe(true);
  });

  it("loads a manifest it does not have as soon as something is built", () => {
    const building = videoPrepareRow({ state: "building" });
    expect(needsNewManifest(null, building, 0)).toBe(true);
    expect(needsNewManifest(null, videoPrepareRow({ done: 0 }), 0)).toBe(false);
  });
});
