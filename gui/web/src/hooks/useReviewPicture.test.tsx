import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import type {
  CommentFrameAttachment,
  RawGuestVideoManifest,
} from "../video/reviewPicture";
import {
  type UseReviewPictureOptions,
  useReviewPicture,
} from "./useReviewPicture";

const SAMPLE_MANIFEST: RawGuestVideoManifest = {
  manifestVersion: "rev-v1",
  entries: [
    {
      tier: "proxy_1080p_local",
      uri: "/var/host/local-1080p.mp4",
      localOnly: true,
    },
    {
      tier: "original",
      uri: "file:///Volumes/RAW/4k.mov",
    },
    {
      tier: "proxy_360p",
      uri: "review/share-tok/360p/seg-0.mp4",
      segmentIndex: 0,
      segmentHash: "hash-360-0",
      bytes: 1_024_000,
      startSec: 0,
      endSec: 10,
    },
    {
      tier: "proxy_540p",
      uri: "review/share-tok/540p/seg-0.mp4",
      segmentIndex: 0,
      segmentHash: "hash-540-0",
      bytes: 2_048_000,
      startSec: 0,
      endSec: 10,
    },
    {
      tier: "full_res_still",
      uri: "review/share-tok/stills/still-0.jpg",
      segmentIndex: 0,
      segmentHash: "hash-still-0",
      startSec: 0,
      endSec: 10,
    },
  ],
};

describe("useReviewPicture", () => {
  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("enforces audio-only and PODCAST_VIDEO sovereignty", () => {
    const { result: off } = renderHook(() =>
      useReviewPicture({
        videoEnabled: false,
        pictureEnabled: true,
        rawManifest: SAMPLE_MANIFEST,
      }),
    );
    expect(off.current.visible).toBe(false);
    expect(off.current.sanitizedManifest).toBeNull();

    const { result: unsafeOnly } = renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        rawManifest: {
          manifestVersion: "rev-unsafe",
          entries: [
            { tier: "proxy_1080p_local", uri: "local.mp4", localOnly: true },
            { tier: "proxy_360p", uri: "/var/secret/raw.mp4" },
          ],
        },
      }),
    );
    expect(unsafeOnly.current.visible).toBe(false);
    expect(unsafeOnly.current.sanitizedManifest?.strippedCount).toBe(2);
  });

  it("strips unsafe tiers, adapts 360p/540p/egress-cap, and persists Save-Data preference per scope", () => {
    const { result, rerender } = renderHook(
      ({ scope, mbps }: { readonly scope: string; readonly mbps: number }) =>
        useReviewPicture({
          videoEnabled: true,
          pictureEnabled: true,
          rawManifest: SAMPLE_MANIFEST,
          bandwidthMbps: mbps,
          storageKeyScope: scope,
        }),
      { initialProps: { scope: "share-1", mbps: 5.0 } },
    );

    expect(result.current.visible).toBe(true);
    expect(result.current.sanitizedManifest?.strippedCount).toBe(2);
    expect(result.current.tierSelection.tier).toBe("proxy_540p");
    expect(result.current.activeEntry?.uri).toBe(
      "review/share-tok/540p/seg-0.mp4",
    );

    act(() => {
      result.current.setSaveDataChoice("save_data");
    });
    expect(result.current.saveDataChoice).toBe("save_data");
    expect(result.current.tierSelection.tier).toBe("proxy_360p");
    expect(
      window.localStorage.getItem("sharecut:review-picture:save-data:share-1"),
    ).toBe("save_data");

    rerender({ scope: "share-2", mbps: 5.0 });
    expect(result.current.saveDataChoice).toBe("auto");
    expect(result.current.tierSelection.tier).toBe("proxy_540p");
  });

  it("stays on the size it plays while the connection sits near the limit", () => {
    const { result, rerender } = renderHook(
      ({ mbps, scope }: { readonly mbps: number; readonly scope: string }) =>
        useReviewPicture({
          videoEnabled: true,
          pictureEnabled: true,
          rawManifest: SAMPLE_MANIFEST,
          bandwidthMbps: mbps,
          storageKeyScope: scope,
        }),
      { initialProps: { mbps: 3.2, scope: "share-1" } },
    );
    const tierAt = (mbps: number, scope = "share-1") => {
      rerender({ mbps, scope });
      return result.current.tierSelection.tier;
    };
    expect([3.2, 2.8, 3.1, 1.9, 2.8, 3.1].map((mbps) => tierAt(mbps))).toEqual([
      "proxy_540p",
      "proxy_540p",
      "proxy_540p",
      "proxy_360p",
      "proxy_360p",
      "proxy_540p",
    ]);
    // Another link starts over.
    expect(tierAt(2.8, "share-2")).toBe("proxy_360p");
  });

  it("fails closed when pinned ReviewMixVersion is missing without falling back to live", () => {
    const { result } = renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        rawManifest: SAMPLE_MANIFEST,
        pinnedVersion: {
          versionId: "ver-99",
          manifestVersion: "rev-v99",
          expectedSegmentHashes: ["hash-seg-99"],
        },
        versionedManifests: {
          liveManifest: {
            manifestVersion: "rev-live",
            segments: [
              {
                index: 0,
                hash: "hash-live",
                bytes: 1000,
                startSec: 0,
                endSec: 10,
              },
            ],
          },
        },
      }),
    );

    expect(result.current.pinnedUnavailable).toBe(true);
    expect(result.current.manifestResolution?.ok).toBe(false);
    expect(result.current.activeEntry).toBeNull();
    expect(result.current.tierSelection.tier).toBe("none");
  });

  it("builds sanitized comment frame anchors from explicit time or imperative playheadSec read", () => {
    useDawStore.setState({ playheadSec: 4.25 });
    const { result } = renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        rawManifest: SAMPLE_MANIFEST,
        cameraId: "cam-host",
        pinnedVersion: {
          versionId: "ver-1",
          versionLabel: "Cut 1",
          manifestVersion: "rev-v1",
          expectedSegmentHashes: ["hash-still-0"],
        },
        versionedManifests: {
          frozenManifest: {
            versionId: "ver-1",
            manifestVersion: "rev-v1",
            segments: [
              {
                index: 0,
                hash: "hash-still-0",
                bytes: 512_000,
                startSec: 0,
                endSec: 10,
              },
            ],
          },
        },
      }),
    );

    let attached: ReturnType<typeof result.current.attachFrameAnchor> = null;
    act(() => {
      attached = result.current.attachFrameAnchor();
    });

    expect(attached).toEqual({
      timelineSec: 4.25,
      sourceSec: 4.25,
      cameraId: "cam-host",
      manifestVersion: "rev-v1",
      thumbnailStillKey: "review/share-tok/stills/still-0.jpg",
      segmentHash: "hash-still-0",
    });
    expect(result.current.lastAttachment).toEqual(attached);
  });

  it("never reads video storage when disabled and refuses attachFrameAnchor without a safe still or active entry", () => {
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem");

    renderHook(() =>
      useReviewPicture({
        videoEnabled: false,
        pictureEnabled: true,
        rawManifest: SAMPLE_MANIFEST,
        storageKeyScope: "share-disabled",
      }),
    );
    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:review-picture:save-data:"),
      ),
    ).toEqual([]);

    const { result } = renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        egressExhausted: true,
        rawManifest: {
          manifestVersion: "rev-proxy-only",
          entries: [
            {
              tier: "proxy_360p",
              uri: "review/share-tok/360p/seg-0.mp4",
              segmentIndex: 0,
              segmentHash: "hash-360-0",
            },
          ],
        },
      }),
    );
    expect(result.current.activeEntry).toBeNull();
    let attached: ReturnType<typeof result.current.attachFrameAnchor> = null;
    act(() => {
      attached = result.current.attachFrameAnchor(2);
    });
    expect(attached).toBeNull();
    expect(result.current.error).toBe("No safe guest frame is available.");
  });

  it("fails closed on manifestVersion mismatch and uses quantizedTimeSec + sourceSec without hot playhead subscription", () => {
    const { result: mismatch } = renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        rawManifest: {
          manifestVersion: "rev-live-other",
          entries: SAMPLE_MANIFEST.entries,
        },
        pinnedVersion: {
          versionId: "ver-1",
          manifestVersion: "rev-v1",
          expectedSegmentHashes: ["hash-still-0"],
        },
        versionedManifests: {
          frozenManifest: {
            versionId: "ver-1",
            manifestVersion: "rev-v1",
            segments: [
              {
                index: 0,
                hash: "hash-still-0",
                bytes: 512_000,
                startSec: 0,
                endSec: 10,
              },
            ],
          },
        },
      }),
    );
    expect(mismatch.current.pinnedUnavailable).toBe(true);
    expect(mismatch.current.manifestResolution?.ok).toBe(false);
    expect(mismatch.current.manifestResolution?.usedLiveFallback).toBe(false);
    expect(mismatch.current.activeEntry).toBeNull();

    const { result: seg2 } = renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        bandwidthMbps: 5.0,
        quantizedTimeSec: 10,
        sourceSec: 14.5,
        pinnedVersion: {
          versionId: "ver-2",
          manifestVersion: "rev-segs",
          expectedSegmentHashes: ["h0", "h1"],
        },
        versionedManifests: {
          frozenManifest: {
            versionId: "ver-2",
            manifestVersion: "rev-segs",
            segments: [
              { index: 0, hash: "h0", bytes: 400_000, startSec: 0, endSec: 10 },
              {
                index: 1,
                hash: "h1",
                bytes: 400_000,
                startSec: 10,
                endSec: 20,
              },
            ],
          },
        },
        rawManifest: {
          manifestVersion: "rev-segs",
          entries: [
            {
              tier: "proxy_540p",
              uri: "review/share-tok/540p/seg-0.mp4",
              segmentIndex: 0,
              segmentHash: "h0",
              startSec: 0,
              endSec: 10,
            },
            {
              tier: "proxy_540p",
              uri: "review/share-tok/540p/seg-1.mp4",
              segmentIndex: 1,
              segmentHash: "h1",
              startSec: 10,
              endSec: 20,
            },
            {
              tier: "full_res_still",
              uri: "review/share-tok/stills/still-0.jpg",
              segmentIndex: 0,
              segmentHash: "h0",
              startSec: 0,
              endSec: 10,
            },
            {
              tier: "full_res_still",
              uri: "review/share-tok/stills/still-1.jpg",
              segmentIndex: 1,
              segmentHash: "h1",
              startSec: 10,
              endSec: 20,
            },
          ],
        },
      }),
    );
    expect(seg2.current.activeEntry?.uri).toBe(
      "review/share-tok/540p/seg-1.mp4",
    );
    let attached: CommentFrameAttachment | null = null;
    act(() => {
      attached = seg2.current.attachFrameAnchor();
    });
    expect(attached).toEqual(
      expect.objectContaining({
        timelineSec: 10,
        sourceSec: 14.5,
        thumbnailStillKey: "review/share-tok/stills/still-1.jpg",
        segmentHash: "h1",
      }),
    );
  });

  const only = (...tiers: readonly string[]): RawGuestVideoManifest => ({
    manifestVersion: "rev-v1",
    entries: SAMPLE_MANIFEST.entries.filter((e) => tiers.includes(e.tier)),
  });

  it.each([
    ["phone", ["proxy_540p"], {}, "proxy_540p"],
    ["phone", ["proxy_360p", "proxy_540p"], {}, "proxy_360p"],
    ["phone", ["full_res_still"], {}, "full_res_still"],
    ["desktop", ["full_res_still"], {}, "full_res_still"],
    [
      "phone",
      ["proxy_540p", "full_res_still"],
      { networkSaveData: true },
      "full_res_still",
    ],
  ] as const)(
    "plays what there is on a %s with only %j",
    (deviceClass, tiers, network, shown) => {
      const { result } = renderHook(() =>
        useReviewPicture({
          videoEnabled: true,
          pictureEnabled: true,
          rawManifest: only(...tiers),
          deviceClass,
          quantizedTimeSec: 1,
          ...network,
        }),
      );
      expect(result.current.activeEntry?.tier).toBe(shown);
      expect(result.current.pictureGap).toBe(false);
    },
  );

  const seen = (
    rawManifest: RawGuestVideoManifest,
    quantizedTimeSec: number,
    options: Partial<UseReviewPictureOptions> = {},
  ) =>
    renderHook(() =>
      useReviewPicture({
        videoEnabled: true,
        pictureEnabled: true,
        rawManifest,
        quantizedTimeSec,
        ...options,
      }),
    ).result.current;

  it.each([
    ["the data saver", { networkSaveData: true }],
    ["the traffic cap", { egressExhausted: true }],
  ])("tells a missing picture from one %s holds back", (_name, options) => {
    const video = only("proxy_540p");
    const heldBack = seen(video, 1, options);
    expect(heldBack.activeEntry).toBeNull();
    expect(heldBack.pictureGap).toBe(false);
    expect(seen(video, 12, options).pictureGap).toBe(true);
    expect(seen(only("full_res_still"), 12).pictureGap).toBe(true);
  });

  it("keeps the still when the reviewer goes offline", () => {
    const offline = { online: false };
    const still = only("full_res_still");
    expect(seen(still, 1, offline).activeEntry?.tier).toBe("full_res_still");
    expect(seen(still, 12, offline).pictureGap).toBe(true);
  });

  it("picks the size per moment, since cameras can have different ones", () => {
    const [small, big] = [only("proxy_360p"), only("proxy_540p")];
    const mixed: RawGuestVideoManifest = {
      manifestVersion: "rev-v1",
      entries: [
        ...small.entries,
        ...big.entries.map((e) => ({
          ...e,
          segmentIndex: 1,
          startSec: 10,
          endSec: 20,
        })),
      ],
    };
    for (const deviceClass of ["phone", "desktop"] as const) {
      const at = (sec: number) =>
        seen(mixed, sec, { deviceClass }).activeEntry?.tier;
      expect(at(1)).toBe("proxy_360p");
      expect(at(12)).toBe("proxy_540p");
    }
    const saving = seen(mixed, 12, { networkSaveData: true });
    expect(saving.activeEntry).toBeNull();
    expect(saving.pictureGap).toBe(false);
  });
});
