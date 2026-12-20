import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import type { RawGuestVideoManifest } from "../video/reviewPicture";
import { useReviewPicture } from "./useReviewPicture";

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
});
