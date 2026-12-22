import { afterEach, describe, expect, it, vi } from "vitest";
import {
  isDeliverListenShare,
  mapReviewShareToPicture,
  quantizeReviewTimeSec,
  readNavigatorConnectionSignals,
} from "./mapReviewShareToPicture";
import type { RawGuestVideoManifest } from "./reviewPicture";

const SAFE_MANIFEST: RawGuestVideoManifest = {
  manifestVersion: "rev-v1",
  entries: [
    {
      tier: "proxy_360p",
      uri: "review/tok-99/360p/seg-0.mp4",
      segmentIndex: 0,
      segmentHash: "hash-360-0",
      bytes: 1_000_000,
      startSec: 0,
      endSec: 10,
    },
  ],
};

describe("isDeliverListenShare", () => {
  it("flags deliver_listen, listen, and capability lists lacking view", () => {
    expect(isDeliverListenShare("deliver_listen", ["view", "play"])).toBe(true);
    expect(isDeliverListenShare("listen", ["view"])).toBe(true);
    expect(isDeliverListenShare("view", ["play", "view"], true)).toBe(true);
    expect(isDeliverListenShare("view", ["play"])).toBe(true);
    expect(isDeliverListenShare("view", [])).toBe(true);
    expect(isDeliverListenShare("view", ["play", "view"])).toBe(false);
    expect(isDeliverListenShare("comment", ["view", "comment"])).toBe(false);
    expect(isDeliverListenShare("view", null)).toBe(false);
  });
});

describe("quantizeReviewTimeSec", () => {
  it("quantizes finite non-negative times to 10s segment boundaries", () => {
    expect(quantizeReviewTimeSec(undefined)).toBe(0);
    expect(quantizeReviewTimeSec(null)).toBe(0);
    expect(quantizeReviewTimeSec(-5)).toBe(0);
    expect(quantizeReviewTimeSec(Number.NaN)).toBe(0);
    expect(quantizeReviewTimeSec(9.99)).toBe(0);
    expect(quantizeReviewTimeSec(10)).toBe(10);
    expect(quantizeReviewTimeSec(27.4)).toBe(20);
  });
});

describe("readNavigatorConnectionSignals", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("reads navigator.onLine and valid connection properties safely", () => {
    const navSpy = vi.spyOn(window, "navigator", "get").mockReturnValue({
      onLine: true,
      connection: {
        saveData: true,
        effectiveType: "3g",
        downlink: 1.5,
      },
    } as unknown as Navigator);

    expect(readNavigatorConnectionSignals()).toEqual({
      online: true,
      networkSaveData: true,
      effectiveType: "3g",
      bandwidthMbps: 1.5,
    });
    navSpy.mockRestore();
  });

  it("calls mobile data metered, and says nothing when the browser doesn't", () => {
    const read = (connection: object) => {
      vi.spyOn(window, "navigator", "get").mockReturnValue({
        onLine: true,
        connection,
      } as unknown as Navigator);
      return readNavigatorConnectionSignals().metered;
    };
    expect(read({ type: "cellular" })).toBe(true);
    expect(read({ type: "wifi" })).toBe(false);
    expect(read({ effectiveType: "4g" })).toBeUndefined();
  });
});

describe("mapReviewShareToPicture", () => {
  it("enforces PODCAST_VIDEO, Deliver Listen, and unpinned frozen-review fail-closed sovereignty", () => {
    const disabled = mapReviewShareToPicture({
      videoEnabled: false,
      guestMode: "view",
      shareCapabilities: ["play", "view"],
      projectPath: "share:tok-1",
      rawManifest: SAFE_MANIFEST,
    });
    expect(disabled.videoEnabled).toBe(false);
    expect(disabled.pictureEnabled).toBe(false);
    expect(disabled.rawManifest).toBeNull();
    expect(disabled.storageKeyScope).toBe("");

    const deliverListen = mapReviewShareToPicture({
      videoEnabled: true,
      pictureEnabled: true,
      guestMode: "deliver_listen",
      shareCapabilities: ["play", "view"],
      projectPath: "share:tok-listen",
      rawManifest: SAFE_MANIFEST,
    });
    expect(deliverListen.videoEnabled).toBe(false);
    expect(deliverListen.pictureEnabled).toBe(false);
    expect(deliverListen.rawManifest).toBeNull();
    expect(deliverListen.storageKeyScope).toBe("");

    const noViewCap = mapReviewShareToPicture({
      videoEnabled: true,
      guestMode: "view",
      shareCapabilities: ["play"],
      projectPath: "share:tok-playonly",
      rawManifest: SAFE_MANIFEST,
    });
    expect(noViewCap.pictureEnabled).toBe(false);
    expect(noViewCap.rawManifest).toBeNull();

    const unpinnedFrozen = mapReviewShareToPicture({
      videoEnabled: true,
      guestMode: "view",
      shareCapabilities: ["play", "view"],
      projectPath: "share:tok-frozen",
      frozenReview: true,
      rawManifest: SAFE_MANIFEST,
    });
    expect(unpinnedFrozen.pictureEnabled).toBe(false);
    expect(unpinnedFrozen.rawManifest).toBeNull();
  });

  it("maps active review shares with share-scoped storage, playback time, and pinned version", () => {
    const mapped = mapReviewShareToPicture({
      videoEnabled: true,
      guestMode: "comment",
      shareCapabilities: ["play", "view", "comment"],
      projectPath: "share:tok-abc",
      rawManifest: SAFE_MANIFEST,
      frozenReview: true,
      pinnedVersion: {
        versionId: "ver-1",
        versionLabel: "Cut 1",
        manifestVersion: "rev-v1",
        expectedSegmentHashes: ["hash-360-0"],
      },
      bandwidthMbps: 4.5,
      quantizedTimeSec: 18.7,
      sourceSec: 18.7,
      cameraId: "cam-a",
    });

    expect(mapped.videoEnabled).toBe(true);
    expect(mapped.pictureEnabled).toBe(true);
    expect(mapped.storageKeyScope).toBe("share:tok-abc");
    expect(mapped.quantizedTimeSec).toBe(18.7);
    expect(mapped.sourceSec).toBe(18.7);
    expect(mapped.pinnedVersion?.versionId).toBe("ver-1");
    expect(mapped.cameraId).toBe("cam-a");
  });
});
