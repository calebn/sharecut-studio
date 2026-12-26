import { describe, expect, it } from "vitest";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoPrepareRow,
} from "../test/videoMonitorFixtures";
import {
  cameraFilesKey,
  hasFullHdPreviews,
  layoutForCameras,
  needsNewManifest,
} from "./monitorHelpers";

describe("hasFullHdPreviews", () => {
  it.each([
    [1920, 1080, true],
    [1024, 576, true],
    [960, 540, false],
    [540, 960, false],
    [null, null, true],
  ])("%s x %s: %s", (display_width, display_height, expected) => {
    expect(hasFullHdPreviews({ display_width, display_height })).toBe(expected);
  });
});

describe("cameraFilesKey", () => {
  const key = (file_state: "present" | "changed", quick_fp = "fp-1") =>
    cameraFilesKey([
      videoCamera({ media: [videoCameraMedia({ quick_fp, file_state })] }),
    ]);

  it("changes with a camera's file, and when the imported one is back", () => {
    expect(key("present")).toBe(key("present"));
    expect(key("present")).not.toBe(key("present", "fp-2"));
    expect(key("present")).not.toBe(key("changed"));
    expect(key("present", " ")).toBe("");
  });
});

describe("needsNewManifest", () => {
  // The fixture lists three previews: one sheet, and 0 to 60 s of each tier of a 120 s camera.
  it.each([
    ["ready", 3, 30, false],
    ["ready", 4, 30, true],
    ["cancelled", 4, 30, true],
    ["building", 4, 30, false],
    ["building", 5, 30, true],
    ["building", 3, 90, false],
    // Clearing the cache took one that the list still has.
    ["ready", 2, 30, true],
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

  it("sees that previews made room for others, whatever the count", () => {
    const row = videoPrepareRow({ state: "building", dropped: 20 });
    expect(needsNewManifest(videoManifest(), row, 30)).toBe(true);
    const newer = videoManifest({ dropped: 20 });
    expect(needsNewManifest(newer, row, 30)).toBe(false);
    expect(needsNewManifest(newer, videoPrepareRow(), 30)).toBe(true);
  });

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

  it("counts the 1080p files only where the host counts them too", () => {
    const { tiers } = videoManifest();
    const manifest = videoManifest({
      tiers: { ...tiers, "1080p_local": tiers["540p"] ?? [] },
    });
    const row = videoPrepareRow({ state: "ready", done: 4 });
    expect(needsNewManifest(manifest, row, 30, true)).toBe(false);
    expect(needsNewManifest(manifest, row, 30)).toBe(true);
  });

  it("waits for the 1080p file at the playhead only once the host builds those", () => {
    // One sheet and 20 files of each size: the 1080p ones start after 41.
    const segment = { ...videoManifest().tiers["540p"]![0]! };
    const listed = Array.from({ length: 15 }, (_, index) => ({
      ...segment,
      index,
    }));
    const manifest = videoManifest({
      tiers: { "540p": listed, "360p": listed },
    });
    const at = (done: number) =>
      videoPrepareRow({ state: "building", done, total: 61 });
    expect(needsNewManifest(manifest, at(41), 30, true)).toBe(false);
    expect(needsNewManifest(manifest, at(42), 30, true)).toBe(true);
    expect(needsNewManifest(manifest, at(42), 30)).toBe(false);
  });

  it("loads a manifest it does not have as soon as something is built", () => {
    const building = videoPrepareRow({ state: "building" });
    expect(needsNewManifest(null, building, 0)).toBe(true);
    expect(needsNewManifest(null, videoPrepareRow({ done: 0 }), 0)).toBe(false);
  });
});

describe("layoutForCameras", () => {
  it.each([
    ["grid_9up", 6, "grid_6up"],
    ["grid_9up", 2, "split_2up"],
    ["grid_9up", 12, "grid_9up"],
    ["grid_4up", 2, "grid_4up"],
    ["grid_5up", 1, "single"],
    ["pip", 1, "single"],
    ["pip", 3, "pip"],
    ["wide", 0, "wide"],
  ] as const)("draws %s with %s cameras as %s", (layout, count, drawn) => {
    expect(layoutForCameras(layout, count)).toBe(drawn);
  });
});
