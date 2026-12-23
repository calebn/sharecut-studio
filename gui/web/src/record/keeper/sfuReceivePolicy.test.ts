import { describe, expect, it } from "vitest";
import {
  layerForTileWidth,
  PHONE_LIVE_VIDEO_RECEIVE_CAP,
  pickShownCameras,
  SMALL_LAYER_HEIGHT_PX,
  SPEAKER_SWAP_HOLD_MS,
  sameVideoWants,
  sfuVideoWants,
} from "./sfuReceivePolicy";

const ten = Array.from({ length: 10 }, (_, i) => `p${String(i)}`);

describe("which layer a tile takes (#6557)", () => {
  it("a tile no taller than the small picture takes the small layer", () => {
    expect(SMALL_LAYER_HEIGHT_PX).toBe(180);
    expect(layerForTileWidth(180)).toBe("small"); // a phone's two-across tile
    expect(layerForTileWidth(240)).toBe("small"); // exactly 180 tall
    expect(layerForTileWidth(248)).toBe("full");
    expect(layerForTileWidth(300)).toBe("full"); // four across on a laptop
  });

  it("an unmeasured tile takes the full picture", () => {
    expect(layerForTileWidth(null)).toBe("full");
    expect(layerForTileWidth(0)).toBe("full");
    expect(layerForTileWidth(Number.NaN)).toBe("full");
  });
});

describe("which cameras a phone shows (#6557)", () => {
  const base = {
    cap: PHONE_LIVE_VIDEO_RECEIVE_CAP,
    lastSpokeAtMs: new Map<string, number>(),
    shown: new Map<string, number>(),
    nowMs: 10_000,
  };

  it("everyone shows while they fit", () => {
    const picked = pickShownCameras({ ...base, ids: ten.slice(0, 4) });
    expect(picked).toEqual({ ids: ten.slice(0, 4), retryAtMs: null });
  });

  it("past the cap the last speakers show first, then grid order", () => {
    const picked = pickShownCameras({
      ...base,
      ids: ten,
      lastSpokeAtMs: new Map([
        ["p7", 9_000],
        ["p5", 8_000],
      ]),
    });
    expect(picked.ids).toEqual(["p0", "p1", "p5", "p7"]);
  });

  it("the cameras showing stay, so one more person joining changes nothing", () => {
    const shown = new Map(ten.slice(0, 4).map((id) => [id, 0]));
    const picked = pickShownCameras({ ...base, ids: ten.slice(0, 5), shown });
    expect(picked.ids).toEqual(ten.slice(0, 4));
  });

  it("a new speaker takes the place of whoever spoke longest ago", () => {
    const shown = new Map(ten.slice(0, 4).map((id) => [id, 0]));
    const picked = pickShownCameras({
      ...base,
      ids: ten,
      shown,
      lastSpokeAtMs: new Map([
        ["p0", 5_000],
        ["p1", 6_000],
        ["p2", 7_000],
        ["p8", 9_900],
      ]),
    });
    // p3 never spoke, so it goes.
    expect(picked.ids).toEqual(["p0", "p1", "p2", "p8"]);
  });

  it("a camera that just came in is held a moment, then swapped", () => {
    const shown = new Map([
      ["p0", 0],
      ["p1", 0],
      ["p2", 0],
      ["p3", 9_000], // came in a second ago
    ]);
    const spoke = new Map([
      ["p0", 5_000],
      ["p1", 6_000],
      ["p2", 7_000],
      ["p3", 8_000],
      ["p9", 9_500],
    ]);
    // Everyone shown spoke before p9, but only p0 has been shown long enough.
    expect(
      pickShownCameras({ ...base, ids: ten, shown, lastSpokeAtMs: spoke }).ids,
    ).toEqual(["p1", "p2", "p3", "p9"]);
    const allNew = new Map(ten.slice(0, 4).map((id) => [id, 9_000]));
    const held = pickShownCameras({
      ...base,
      ids: ten,
      shown: allNew,
      lastSpokeAtMs: spoke,
    });
    expect(held.ids).toEqual(ten.slice(0, 4));
    expect(held.retryAtMs).toBe(9_000 + SPEAKER_SWAP_HOLD_MS);
  });

  it("someone who left gives up their place", () => {
    const shown = new Map(["p0", "p1", "p2", "gone"].map((id) => [id, 0]));
    const picked = pickShownCameras({ ...base, ids: ten, shown });
    expect(picked.ids).toEqual(["p0", "p1", "p2", "p3"]);
  });
});

describe("what the screen asks of each camera", () => {
  it("the shown ones at the tile's layer, the rest off", () => {
    const wants = sfuVideoWants(["a", "b", "c"], new Set(["a", "c"]), "small");
    expect([...wants]).toEqual([
      ["a", "small"],
      ["b", "off"],
      ["c", "small"],
    ]);
    expect(sameVideoWants(wants, new Map(wants))).toBe(true);
    expect(sameVideoWants(wants, null)).toBe(false);
    expect(sameVideoWants(null, null)).toBe(true);
    expect(
      sameVideoWants(wants, sfuVideoWants(["a", "b", "c"], new Set(), "small")),
    ).toBe(false);
  });
});
