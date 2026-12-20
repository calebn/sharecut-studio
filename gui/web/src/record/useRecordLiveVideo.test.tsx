import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type {
  GuestVideoPreflightInput,
  LiveVideoParticipantInput,
} from "./keeper/liveVideoPolicy";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./keeper/videoCapabilities";
import type { VideoSegmentReclaimInput } from "./keeper/videoReclaim";
import {
  sanitizeParticipantDisplayName,
  useRecordLiveVideo,
} from "./useRecordLiveVideo";

const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);

function makeParticipants(count: number): LiveVideoParticipantInput[] {
  const list: LiveVideoParticipantInput[] = [];
  for (let i = 0; i < count; i += 1) {
    list.push({
      id: `p-${String(i + 1)}`,
      displayName: i === 1 ? "   \n\t " : `Speaker ${String(i + 1)}`,
      cameraEnabled: true,
      videoConsentGranted: true,
      speaking: i === 0,
      isLocal: i === 0,
    });
  }
  return list;
}

const PREFLIGHT_INPUT: GuestVideoPreflightInput = {
  tier: "K2",
  camera: { width: 1280, height: 720, fps: 30 },
  durationMinutes: 20,
  availableStorageBytes: AUDIO_STORAGE_RESERVE_BYTES + 20 * 1024 * 1024,
  storagePersisted: false,
  batteryLevel: 0.15,
  charging: false,
};

const KEEPER_SEGMENTS: readonly VideoSegmentReclaimInput[] = [
  {
    segmentIndex: 0,
    byteLength: 1_048_576,
    localSha256: SHA_A,
    landedSha256: SHA_A,
    fileAckReceived: true,
    landed: true,
    held: false,
    reclaimed: false,
  },
  {
    segmentIndex: 1,
    byteLength: 2_097_152,
    localSha256: SHA_B,
    landedSha256: null,
    fileAckReceived: false,
    landed: false,
    held: false,
    reclaimed: false,
  },
];

describe("useRecordLiveVideo", () => {
  afterEach(() => {
    window.localStorage.clear();
  });

  it("enforces PODCAST_VIDEO and room capability sovereignty on audio-only rooms", () => {
    const { result: flagOff } = renderHook(() =>
      useRecordLiveVideo({
        videoEnabled: false,
        roomCapabilityVideo: true,
        participants: makeParticipants(3),
        preflightInput: PREFLIGHT_INPUT,
        keeperSegments: KEEPER_SEGMENTS,
        storageKeyScope: "room-sovereignty",
      }),
    );
    expect(flagOff.current.visible).toBe(false);
    expect(flagOff.current.roomPlan).toBeNull();
    expect(flagOff.current.tilePlan).toBeNull();
    expect(flagOff.current.preflight).toBeNull();
    expect(flagOff.current.preflightWarnings).toEqual([]);
    expect(flagOff.current.backlog).toBeNull();

    const { result: capOff } = renderHook(() =>
      useRecordLiveVideo({
        videoEnabled: true,
        roomCapabilityVideo: false,
        participants: makeParticipants(3),
        preflightInput: PREFLIGHT_INPUT,
        keeperSegments: KEEPER_SEGMENTS,
        storageKeyScope: "room-sovereignty",
      }),
    );
    expect(capOff.current.visible).toBe(false);
    expect(capOff.current.tilePlan).toBeNull();
  });

  it("caps live video at 4 participants, sanitizes names, and computes preflight & backlog", () => {
    const { result } = renderHook(() =>
      useRecordLiveVideo({
        videoEnabled: true,
        roomCapabilityVideo: true,
        participants: makeParticipants(6),
        prefersReducedMotion: true,
        preflightInput: PREFLIGHT_INPUT,
        keeperSegments: KEEPER_SEGMENTS,
        cameraPermissionState: "denied",
        unsupportedCodec: true,
        storageKeyScope: "room-6-peers",
      }),
    );

    expect(result.current.visible).toBe(true);
    expect(result.current.error).toBeNull();
    expect(result.current.roomPlan?.activeVideoParticipants).toBe(4);
    expect(result.current.roomPlan?.cappedAudioOnlyExtras).toBe(2);
    expect(result.current.roomPlan?.audioProtected).toBe(true);
    expect(result.current.tilePlan?.videoTiles).toHaveLength(4);
    expect(result.current.tilePlan?.videoTiles[1]?.displayName).toBe("Guest");
    expect(result.current.tilePlan?.videoTiles[0]?.autoplayPulse).toBe(false);
    expect(result.current.tilePlan?.audioTiles).toHaveLength(2);
    expect(result.current.tilePlan?.audioTiles[0]?.reason).toBe(
      "participant_cap_reached",
    );
    expect(
      result.current.preflightWarnings.map((warning) => warning.code),
    ).toEqual(
      expect.arrayContaining([
        "camera_permission_denied",
        "unsupported_codec",
        "storage_not_persisted",
        "low_battery",
        "low_storage",
      ]),
    );
    expect(result.current.backlog?.pendingAckBytes).toBe(2_097_152);
    expect(result.current.backlog?.reclaimableNowBytes).toBe(1_048_576);
    expect(result.current.landedSegmentCount).toBe(1);
    expect(result.current.reclaimableSegmentCount).toBe(1);
  });

  it("persists local audio-only toggle per storageKeyScope via storage.ts", () => {
    const { result, unmount } = renderHook(
      (props: { readonly scope: string }) =>
        useRecordLiveVideo({
          videoEnabled: true,
          roomCapabilityVideo: true,
          participants: makeParticipants(2),
          preflightInput: null,
          storageKeyScope: props.scope,
        }),
      { initialProps: { scope: "room-a" } },
    );

    expect(result.current.localMode).toBe("camera_on");
    expect(result.current.tilePlan?.videoTileCount).toBe(2);

    act(() => {
      result.current.setLocalMode("audio_only");
    });

    expect(result.current.localMode).toBe("audio_only");
    expect(result.current.audioPriorityOnly).toBe(true);
    expect(result.current.tilePlan?.videoTileCount).toBe(1);
    expect(result.current.tilePlan?.audioTiles[0]?.reason).toBe(
      "camera_disabled",
    );
    expect(
      window.localStorage.getItem("sharecut:record-live-video-mode:room-a"),
    ).toBe("audio_only");

    unmount();

    const { result: reloaded } = renderHook(() =>
      useRecordLiveVideo({
        videoEnabled: true,
        roomCapabilityVideo: true,
        participants: makeParticipants(2),
        preflightInput: null,
        storageKeyScope: "room-a",
      }),
    );
    expect(reloaded.current.localMode).toBe("audio_only");
  });

  it("respects audioPriorityOnlyOverride and sanitizes control characters", () => {
    expect(sanitizeParticipantDisplayName("  \u0007Ada\n  Lovelace  ")).toBe(
      "Ada Lovelace",
    );
    expect(sanitizeParticipantDisplayName("   ", true)).toBe("Host");

    const { result } = renderHook(() =>
      useRecordLiveVideo({
        videoEnabled: true,
        roomCapabilityVideo: true,
        participants: makeParticipants(2),
        preflightInput: null,
        audioPriorityOnlyOverride: true,
        storageKeyScope: "room-locked",
      }),
    );

    expect(result.current.audioOnlyLocked).toBe(true);
    expect(result.current.localMode).toBe("audio_only");
    act(() => {
      result.current.setLocalMode("camera_on");
    });
    expect(result.current.localMode).toBe("audio_only");
  });
});
