import { describe, expect, it } from "vitest";
import {
  buildCommentFrameAttachment,
  type ContentAddressedSegment,
  diffContentAddressedSegments,
  evaluateEgressBudget,
  MAX_ONE_WORD_EDIT_SEGMENTS,
  REVIEW_10MIN_360P_MAX_BYTES,
  REVIEW_SEGMENT_DURATION_SEC,
  resolveReviewManifestSource,
  resolveReviewPicturePolicy,
  sanitizeGuestVideoManifest,
  selectReviewVideoTier,
} from "./reviewPicture.ts";

const ALL_TIERS = {
  proxy360p: true,
  proxy540p: true,
  proxy1080pLocal: true,
  fullResStill: true,
  spriteScrub: true,
} as const;

function makeSegments(
  count: number,
  bytesPerSegment: number,
  hashPrefix = "seg",
): ContentAddressedSegment[] {
  const result: ContentAddressedSegment[] = [];
  for (let i = 0; i < count; i += 1) {
    result.push({
      index: i,
      hash: `${hashPrefix}-${String(i).padStart(3, "0")}`,
      bytes: bytesPerSegment,
      startSec: i * REVIEW_SEGMENT_DURATION_SEC,
      endSec: (i + 1) * REVIEW_SEGMENT_DURATION_SEC,
    });
  }
  return result;
}

describe("resolveReviewPicturePolicy", () => {
  it("enforces audio-first default with zero video bytes when picture is off", () => {
    const policy = resolveReviewPicturePolicy({
      pictureEnabled: false,
      plannedSegmentBytes: 1_200_000,
    });

    expect(policy.pictureEnabled).toBe(false);
    expect(policy.shouldFetchVideo).toBe(false);
    expect(policy.selectedTier).toBe("none");
    expect(policy.maxAllowedTier).toBe("none");
    expect(policy.scheduledBytes).toBe(0);
    expect(policy.audioUnaffected).toBe(true);
    expect(policy.reason).toBe("picture_disabled");
  });

  it.each(["slow-2g", "2g", "3g"])(
    "defaults Save Data on metered effectiveType=%s and caps at 360p",
    (effectiveType) => {
      const policy = resolveReviewPicturePolicy({
        pictureEnabled: true,
        effectiveType,
        plannedSegmentBytes: 640_000,
      });

      expect(policy.saveData).toBe(true);
      expect(policy.saveDataSource).toBe("network_signal");
      expect(policy.selectedTier).toBe("proxy_360p");
      expect(policy.maxAllowedTier).toBe("proxy_360p");
      expect(policy.shouldFetchVideo).toBe(true);
      expect(policy.scheduledBytes).toBe(640_000);
    },
  );

  it("defaults Save Data when networkSaveData or metered is true and respects user override", () => {
    const meteredPolicy = resolveReviewPicturePolicy({
      pictureEnabled: true,
      metered: true,
      plannedSegmentBytes: 500_000,
    });
    expect(meteredPolicy.saveData).toBe(true);
    expect(meteredPolicy.maxAllowedTier).toBe("proxy_360p");

    const overriddenOff = resolveReviewPicturePolicy({
      pictureEnabled: true,
      networkSaveData: true,
      effectiveType: "3g",
      userSaveDataOverride: false,
      plannedSegmentBytes: 1_100_000,
    });
    expect(overriddenOff.saveData).toBe(false);
    expect(overriddenOff.saveDataSource).toBe("user_override");
    expect(overriddenOff.maxAllowedTier).toBe("proxy_540p");
  });

  it("falls back to stills-only with zero streaming bytes when egress is exhausted", () => {
    const policy = resolveReviewPicturePolicy({
      pictureEnabled: true,
      egressExhausted: true,
      plannedSegmentBytes: 900_000,
    });

    expect(policy.shouldFetchVideo).toBe(false);
    expect(policy.selectedTier).toBe("full_res_still");
    expect(policy.maxAllowedTier).toBe("full_res_still");
    expect(policy.scheduledBytes).toBe(0);
    expect(policy.audioUnaffected).toBe(true);
  });
});

describe("sanitizeGuestVideoManifest", () => {
  it("strips proxy_1080p_local, raw/source paths, unsafe URIs, and metadata leaks", () => {
    const sanitized = sanitizeGuestVideoManifest({
      manifestVersion: "rev-42",
      entries: [
        {
          tier: "proxy_360p",
          uri: "/api/review/share-1/video/360p/seg-000.mp4?h=abc",
          segmentIndex: 0,
          segmentHash: "sha256-aaa",
          bytes: 512_000,
          startSec: 0,
          endSec: 10,
          rawPath: "/Users/host/media/camA.mov",
          sourcePath: "/Volumes/RAID/camA.mov",
          originalUri: "file:///Users/host/media/camA.mov",
        },
        {
          tier: "proxy_540p",
          uri: "/api/review/share-1/video/540p/seg-000.mp4?h=bbb",
          segmentIndex: 0,
          segmentHash: "sha256-bbb",
          bytes: 920_000,
        },
        {
          tier: "proxy_1080p_local",
          uri: "/api/review/share-1/video/1080p/seg-000.mp4",
        },
        {
          tier: "source_4k",
          uri: "/Users/host/raw/camA.mov",
        },
        {
          tier: "proxy_360p",
          uri: "file:///Users/host/secret.mp4",
        },
        {
          tier: "proxy_360p",
          uri: "/api/review/share-1/video/%2e%2e/%2e%2e/private.mp4",
        },
        {
          tier: "proxy_360p",
          uri: "%252e%252e/%252e%252e/secret.mp4",
        },
        {
          tier: "proxy_360p",
          uri: "%2fUsers%2fhost%2fraw.mov",
        },
        {
          tier: "proxy_360p",
          uri: "https://evil.example/track.mp4",
        },
        {
          tier: "proxy_360p",
          uri: "//evil.example/exfil.mp4",
        },
        {
          tier: "proxy_360p",
          uri: "//Users/caleb/raw.mov",
        },
        {
          tier: "proxy_360p",
          uri: "/root/private/raw.mp4",
        },
        {
          tier: "proxy_360p",
          uri: "/api/review/share-1/video/360p/seg-000.mp4?dup=1",
          segmentIndex: 0,
        },
        {
          tier: "proxy_360p",
          uri: "/api/review/share-1/video/local.mp4",
          localOnly: true,
        },
        {
          tier: "sprite_scrub",
          uri: "/api/review/share-1/sprites/sheet-0.jpg",
        },
        {
          tier: "full_res_still",
          uri: "/api/review/share-1/stills/frame-12.jpg",
        },
      ],
    });

    expect(sanitized.manifestVersion).toBe("rev-42");
    expect(sanitized.availableTiers.proxy1080pLocal).toBe(false);
    expect(sanitized.availableTiers.proxy360p).toBe(true);
    expect(sanitized.availableTiers.proxy540p).toBe(true);
    expect(sanitized.allowedTiers).toEqual([
      "proxy_360p",
      "proxy_540p",
      "sprite_scrub",
      "full_res_still",
    ]);
    expect(sanitized.strippedCount).toBe(12);
    expect(sanitized.entries).toHaveLength(4);
    const first = sanitized.entries[0];
    expect(first).toEqual({
      tier: "proxy_360p",
      uri: "/api/review/share-1/video/360p/seg-000.mp4?h=abc",
      segmentIndex: 0,
      segmentHash: "sha256-aaa",
      bytes: 512_000,
      startSec: 0,
      endSec: 10,
    });
    expect("rawPath" in (first ?? {})).toBe(false);
    expect("sourcePath" in (first ?? {})).toBe(false);
    expect("originalUri" in (first ?? {})).toBe(false);
  });
});

describe("evaluateEgressBudget and selectReviewVideoTier", () => {
  it("tracks per-link egress cap and blocks video without touching audio", () => {
    const within = evaluateEgressBudget({
      capBytes: REVIEW_10MIN_360P_MAX_BYTES,
      consumedBytes: 40 * 1024 * 1024,
      nextSegmentBytes: 1_000_000,
    });
    expect(within.allowed).toBe(true);
    expect(within.remainingBytes).toBe(40 * 1024 * 1024);
    expect(within.audioUnaffected).toBe(true);

    const exceeds = evaluateEgressBudget({
      capBytes: 10_000_000,
      consumedBytes: 9_600_000,
      nextSegmentBytes: 600_000,
    });
    expect(exceeds.allowed).toBe(false);
    expect(exceeds.remainingBytes).toBe(400_000);
    expect(exceeds.reason).toBe("segment_exceeds_remaining_cap");
    expect(exceeds.audioUnaffected).toBe(true);

    const exhausted = evaluateEgressBudget({
      capBytes: 10_000_000,
      consumedBytes: 10_500_000,
      nextSegmentBytes: 100_000,
    });
    expect(exhausted.allowed).toBe(false);
    expect(exhausted.remainingBytes).toBe(0);
    expect(exhausted.reason).toBe("egress_cap_reached");
    expect(exhausted.audioUnaffected).toBe(true);
  });

  it("never selects proxy_1080p_local and applies desktop downlink hysteresis for 360p/540p", () => {
    const upgrade540 = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      downlinkMbps: 3.5,
      previousVideoTier: "proxy_360p",
    });
    expect(upgrade540.tier).toBe("proxy_540p");
    expect(upgrade540.localOnlyAllowed).toBe(false);
    expect(upgrade540.shouldFetchVideo).toBe(true);

    const hold540 = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      downlinkMbps: 2.3,
      previousVideoTier: "proxy_540p",
    });
    expect(hold540.tier).toBe("proxy_540p");

    const drop360 = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      downlinkMbps: 1.5,
      previousVideoTier: "proxy_540p",
    });
    expect(drop360.tier).toBe("proxy_360p");

    const saveDataCaps360 = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      networkSaveData: true,
      downlinkMbps: 50,
    });
    expect(saveDataCaps360.tier).toBe("proxy_360p");
    expect(saveDataCaps360.saveData).toBe(true);

    const phoneCaps360 = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "phone",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      downlinkMbps: 50,
    });
    expect(phoneCaps360.tier).toBe("proxy_360p");
  });

  it("drops to stills or none when egress cap is hit while keeping audio unaffected", () => {
    const stillFallback = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      downlinkMbps: 20,
      egressBudget: {
        capBytes: 1_000_000,
        consumedBytes: 1_000_000,
        nextSegmentBytes: 250_000,
      },
    });
    expect(stillFallback.shouldFetchVideo).toBe(false);
    expect(stillFallback.tier).toBe("full_res_still");
    expect(stillFallback.audioUnaffected).toBe(true);

    const disabled = selectReviewVideoTier({
      pictureEnabled: false,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: ALL_TIERS,
      downlinkMbps: 20,
    });
    expect(disabled.tier).toBe("none");
    expect(disabled.shouldFetchVideo).toBe(false);
    expect(disabled.audioUnaffected).toBe(true);

    const exhaustedNoStill = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "playing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      availableTiers: {
        proxy360p: true,
        proxy540p: true,
        proxy1080pLocal: true,
        fullResStill: false,
        spriteScrub: false,
      },
      egressBudget: {
        capBytes: 1000,
        consumedBytes: 1000,
        nextSegmentBytes: 100,
      },
    });
    expect(exhaustedNoStill.tier).toBe("none");
    expect(exhaustedNoStill.reason).toBe("egress_cap_reached");
    expect(exhaustedNoStill.shouldFetchVideo).toBe(false);
    expect(exhaustedNoStill.audioUnaffected).toBe(true);

    const exhaustedFlag = selectReviewVideoTier({
      pictureEnabled: true,
      mode: "scrubbing",
      deviceClass: "desktop",
      hasCameraMedia: true,
      egressExhausted: true,
      availableTiers: {
        proxy360p: true,
        proxy540p: true,
        proxy1080pLocal: true,
        fullResStill: true,
        spriteScrub: false,
      },
      downlinkMbps: 25,
    });
    expect(exhaustedFlag.tier).toBe("full_res_still");
    expect(exhaustedFlag.shouldFetchVideo).toBe(false);
    expect(exhaustedFlag.audioUnaffected).toBe(true);
  });
});

describe("diffContentAddressedSegments", () => {
  it("proves a 10-minute 360p session stays <= 80 MiB and a 1-word edit re-sends <= 2 segments", () => {
    const segmentCount = 60; // 60 * 10 s = 600 s (10 minutes)
    const bytesPer360pSeg = 1_100_000; // ~880 kbps => 66 MB (< 80 MiB)
    const previous = makeSegments(segmentCount, bytesPer360pSeg, "v1");

    const fullSession = diffContentAddressedSegments([], previous);
    expect(fullSession.toFetch).toHaveLength(60);
    expect(fullSession.fetchBytes).toBeLessThanOrEqual(
      REVIEW_10MIN_360P_MAX_BYTES,
    );

    // Edit touching a boundary spanning 2 segments (indices 14 and 15)
    const next = previous.map((seg) =>
      seg.index === 14 || seg.index === 15
        ? { ...seg, hash: `v2-edited-${seg.index}` }
        : seg,
    );
    const editDiff = diffContentAddressedSegments(previous, next);
    expect(editDiff.toFetch.length).toBeLessThanOrEqual(
      MAX_ONE_WORD_EDIT_SEGMENTS,
    );
    expect(editDiff.toFetch.map((s) => s.index)).toEqual([14, 15]);
    expect(editDiff.reused).toHaveLength(58);
    expect(editDiff.fetchBytes).toBe(2 * bytesPer360pSeg);
    expect(editDiff.reusedBytes).toBe(58 * bytesPer360pSeg);
  });

  it("throws RangeError on duplicate indices or invalid segment bounds", () => {
    expect(() =>
      diffContentAddressedSegments(
        [
          { index: 0, hash: "a", bytes: 100, startSec: 0, endSec: 10 },
          { index: 0, hash: "b", bytes: 100, startSec: 10, endSec: 20 },
        ],
        [],
      ),
    ).toThrow(RangeError);
  });
});

describe("resolveReviewManifestSource", () => {
  it("pins frozen ReviewMixVersion strictly and never falls back to live edits", () => {
    const frozenSegments = makeSegments(3, 500_000, "frozen");
    const liveSegments = makeSegments(3, 550_000, "live-edited");

    const ok = resolveReviewManifestSource({
      pinned: true,
      pinnedVersion: {
        versionId: "ver-2",
        versionLabel: "RC1",
        manifestVersion: "mv-2",
        expectedSegmentHashes: frozenSegments.map((s) => s.hash),
      },
      frozenManifest: {
        versionId: "ver-2",
        manifestVersion: "mv-2",
        segments: frozenSegments,
      },
      liveManifest: {
        manifestVersion: "mv-99",
        segments: liveSegments,
      },
    });

    expect(ok.ok).toBe(true);
    if (ok.ok) {
      expect(ok.mode).toBe("frozen");
      expect(ok.manifestVersion).toBe("mv-2");
      expect(ok.usedLiveFallback).toBe(false);
      expect(ok.segments.map((s) => s.hash)).toEqual([
        "frozen-000",
        "frozen-001",
        "frozen-002",
      ]);
    }

    const tampered = resolveReviewManifestSource({
      pinned: true,
      pinnedVersion: {
        versionId: "ver-2",
        manifestVersion: "mv-2",
        expectedSegmentHashes: frozenSegments.map((s) => s.hash),
      },
      frozenManifest: {
        versionId: "ver-2",
        manifestVersion: "mv-2",
        segments: liveSegments,
      },
      liveManifest: {
        manifestVersion: "mv-99",
        segments: liveSegments,
      },
    });
    expect(tampered.ok).toBe(false);
    if (!tampered.ok) {
      expect(tampered.errorCode).toBe("frozen_review_view_unavailable");
      expect(tampered.usedLiveFallback).toBe(false);
      expect(tampered.segments).toEqual([]);
    }

    const liveRes = resolveReviewManifestSource({
      pinned: false,
      liveManifest: { manifestVersion: "mv-99", segments: liveSegments },
    });
    expect(liveRes.ok).toBe(true);
    if (liveRes.ok) {
      expect(liveRes.mode).toBe("live");
      expect(liveRes.manifestVersion).toBe("mv-99");
      expect(liveRes.segments).toHaveLength(3);
    }

    const gappedFrozen = resolveReviewManifestSource({
      pinned: true,
      pinnedVersion: {
        versionId: "ver-gap",
        manifestVersion: "mv-gap",
        expectedSegmentHashes: ["h0", "h1"],
      },
      frozenManifest: {
        versionId: "ver-gap",
        manifestVersion: "mv-gap",
        segments: [
          { index: 0, hash: "h0", bytes: 100, startSec: 0, endSec: 10 },
          { index: 5, hash: "h1", bytes: 100, startSec: 50, endSec: 60 },
        ],
      },
    });
    expect(gappedFrozen.ok).toBe(false);
    if (!gappedFrozen.ok) {
      expect(gappedFrozen.errorCode).toBe("frozen_review_view_unavailable");
    }
  });
});

describe("buildCommentFrameAttachment", () => {
  it("constructs a validated comment frame thumbnail descriptor and rejects invalid inputs", () => {
    const attachment = buildCommentFrameAttachment({
      timelineSec: 124.5,
      sourceSec: 131.2,
      cameraId: "cam-host",
      manifestVersion: "mv-7",
      thumbnailStillKey: "stills/cam-host/f-131200.jpg",
      segmentHash: "sha256-1234",
    });
    expect(attachment).toEqual({
      timelineSec: 124.5,
      sourceSec: 131.2,
      cameraId: "cam-host",
      manifestVersion: "mv-7",
      thumbnailStillKey: "stills/cam-host/f-131200.jpg",
      segmentHash: "sha256-1234",
    });

    expect(() =>
      buildCommentFrameAttachment({
        timelineSec: -1,
        sourceSec: 10,
        cameraId: "cam-host",
        manifestVersion: "mv-7",
        thumbnailStillKey: "stills/a.jpg",
        segmentHash: "h1",
      }),
    ).toThrow(RangeError);

    expect(() =>
      buildCommentFrameAttachment({
        timelineSec: Number.NaN,
        sourceSec: 10,
        cameraId: "cam-host",
        manifestVersion: "mv-7",
        thumbnailStillKey: "stills/a.jpg",
        segmentHash: "h1",
      }),
    ).toThrow(RangeError);

    expect(() =>
      buildCommentFrameAttachment({
        timelineSec: 5,
        sourceSec: 5,
        cameraId: "cam-host",
        manifestVersion: "mv-7",
        thumbnailStillKey: "/Users/host/raw/still.jpg",
        segmentHash: "h1",
      }),
    ).toThrow(RangeError);

    expect(() =>
      buildCommentFrameAttachment({
        timelineSec: 5,
        sourceSec: 5,
        cameraId: "cam-host",
        manifestVersion: "mv-7",
        thumbnailStillKey: "%2e%2e/%2fUsers%2fraw/still.jpg",
        segmentHash: "h1",
      }),
    ).toThrow(RangeError);

    expect(() =>
      buildCommentFrameAttachment({
        timelineSec: 5,
        sourceSec: 5,
        cameraId: "cam-host",
        manifestVersion: "mv-7",
        thumbnailStillKey: "stills/%zz/bad.jpg",
        segmentHash: "h1",
      }),
    ).toThrow(RangeError);
  });
});
