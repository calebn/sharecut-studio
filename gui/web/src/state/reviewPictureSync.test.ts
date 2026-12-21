import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { GuestReviewPictureResponse } from "../types/api.generated";
import type { GuestReviewPicturePayload } from "../types/project";
import {
  normalizeGuestReviewPicture,
  readGuestReviewPictureSeed,
  rememberGuestReviewPicture,
  resetReviewPictureSync,
  useGuestReviewPictureSeed,
} from "./reviewPictureSync";

const SAMPLE_PAYLOAD: GuestReviewPicturePayload = {
  enabled: true,
  deliver_listen: false,
  cameraId: "cam-a",
  manifest: {
    manifestVersion: "mv-1",
    entries: [
      {
        tier: "proxy_360p",
        uri: "/api/review/tok-a/picture/fp1/proxies/360p/seg_00000.mp4",
        segmentIndex: 0,
        segmentHash: "h360",
        bytes: 120_000,
        startSec: 0,
        endSec: 10,
      },
    ],
  },
};

describe("reviewPictureSync", () => {
  it("normalizes OpenAPI nullable optional fields and drops null manifest", () => {
    expect(normalizeGuestReviewPicture(null)).toBeNull();
    expect(normalizeGuestReviewPicture(undefined)).toBeNull();

    const apiResponse: GuestReviewPictureResponse = {
      enabled: true,
      deliver_listen: false,
      cameraId: null,
      pinnedVersion: {
        versionId: "ver-1",
        versionLabel: null,
        manifestVersion: "mv-1",
        expectedSegmentHashes: ["h-0"],
      },
      versionedManifests: {
        frozenManifest: {
          versionId: null,
          manifestVersion: "mv-1",
          segments: [
            { index: 0, hash: "h-0", bytes: 100, startSec: 0, endSec: 10 },
          ],
        },
        liveManifest: null,
      },
      egressBudget: {
        capBytes: 1000,
        consumedBytes: 100,
        nextSegmentBytes: null,
      },
      egressExhausted: null,
      manifest: {
        manifestVersion: "mv-1",
        entries: [
          {
            tier: "full_res_still",
            uri: "/api/review/tok/picture/fp/stills/still_0000000000.jpg",
            segmentIndex: null,
            segmentHash: null,
            bytes: null,
            startSec: null,
            endSec: null,
          },
        ],
      },
    };

    const normalized = normalizeGuestReviewPicture(apiResponse);
    expect(normalized).toEqual({
      enabled: true,
      deliver_listen: false,
      pinnedVersion: {
        versionId: "ver-1",
        manifestVersion: "mv-1",
        expectedSegmentHashes: ["h-0"],
      },
      versionedManifests: {
        frozenManifest: {
          manifestVersion: "mv-1",
          segments: [
            { index: 0, hash: "h-0", bytes: 100, startSec: 0, endSec: 10 },
          ],
        },
      },
      egressBudget: { capBytes: 1000, consumedBytes: 100 },
      manifest: {
        manifestVersion: "mv-1",
        entries: [
          {
            tier: "full_res_still",
            uri: "/api/review/tok/picture/fp/stills/still_0000000000.jpg",
          },
        ],
      },
    });
    expect("cameraId" in normalized!).toBe(false);
    expect("versionLabel" in normalized!.pinnedVersion!).toBe(false);
  });

  it("isolates seeds per projectKey, notifies hook subscribers on set/clear, and resets", () => {
    const { result: hookA } = renderHook(() =>
      useGuestReviewPictureSeed("share:tok-a"),
    );
    const { result: hookB } = renderHook(() =>
      useGuestReviewPictureSeed("share:tok-b"),
    );
    expect(hookA.current).toBeNull();
    expect(hookB.current).toBeNull();

    act(() => {
      rememberGuestReviewPicture("share:tok-a", SAMPLE_PAYLOAD);
    });
    expect(readGuestReviewPictureSeed("share:tok-a")).toEqual(SAMPLE_PAYLOAD);
    expect(readGuestReviewPictureSeed("share:tok-b")).toBeNull();
    expect(hookA.current).toEqual(SAMPLE_PAYLOAD);
    expect(hookB.current).toBeNull();

    act(() => {
      rememberGuestReviewPicture("share:tok-a", null);
    });
    expect(readGuestReviewPictureSeed("share:tok-a")).toBeNull();
    expect(hookA.current).toBeNull();

    act(() => {
      rememberGuestReviewPicture("share:tok-b", SAMPLE_PAYLOAD);
    });
    expect(hookB.current).toEqual(SAMPLE_PAYLOAD);

    act(() => {
      resetReviewPictureSync();
    });
    expect(readGuestReviewPictureSeed("share:tok-b")).toBeNull();
    expect(hookB.current).toBeNull();
  });

  it("normalizes valid aspectRatio literals fail-closed and omits unknown values", () => {
    for (const valid of ["16:9", "9:16", "1:1", "4:5"] as const) {
      const normalized = normalizeGuestReviewPicture({
        ...SAMPLE_PAYLOAD,
        aspectRatio: valid,
      });
      expect(normalized?.aspectRatio).toBe(valid);
    }

    for (const invalid of ["21:9", "", " 9:16 ", 123, null, undefined]) {
      const normalized = normalizeGuestReviewPicture({
        ...SAMPLE_PAYLOAD,
        aspectRatio: invalid as GuestReviewPicturePayload["aspectRatio"],
      });
      expect(normalized).not.toBeNull();
      expect("aspectRatio" in (normalized ?? {})).toBe(false);
    }
  });
});
