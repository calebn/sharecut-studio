import { describe, expect, it } from "vitest";
import {
  AUDIO_PRIORITY_RESERVE_BPS,
  evaluateGuestVideoPreflight,
  LIVE_VIDEO_FPS,
  LIVE_VIDEO_HEIGHT,
  LIVE_VIDEO_MAX_BPS,
  LIVE_VIDEO_MIN_BPS,
  LIVE_VIDEO_WIDTH,
  type LiveVideoParticipantInput,
  liveVideoParticipantCap,
  localLiveVideoSendCaps,
  MAX_LIVE_VIDEO_PARTICIPANTS,
  MEDIA_SERVER_LIVE_VIDEO_PARTICIPANTS,
  planLiveVideoRoom,
  planRecordRoomVideoTiles,
  SFU_SMALL_LAYER_DIVISOR,
} from "./liveVideoPolicy.ts";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./videoCapabilities.ts";

function makeParticipants(count: number): LiveVideoParticipantInput[] {
  const list: LiveVideoParticipantInput[] = [];
  for (let i = 0; i < count; i += 1) {
    list.push({
      id: `p-${i + 1}`,
      displayName: `Speaker ${i + 1}`,
      cameraEnabled: true,
      videoConsentGranted: true,
      speaking: i === 0,
      isLocal: i === 0,
    });
  }
  return list;
}

describe("planLiveVideoRoom", () => {
  it("caps live P2P video at 4 participants (360p15) inside paced budget and protects audio", () => {
    const plan = planLiveVideoRoom({
      availableUplinkBps: 2_500_000,
      audioBitrateBps: 64_000,
      keeperUploadReserveBps: 256_000,
      participants: makeParticipants(6),
    });

    expect(plan.liveVideoEnabled).toBe(true);
    expect(plan.audioProtected).toBe(true);
    expect(plan.localKeeperProtected).toBe(true);
    expect(plan.priorityOrder).toEqual(["heartbeat", "audio", "video"]);
    expect(plan.activeVideoParticipants).toBe(MAX_LIVE_VIDEO_PARTICIPANTS);
    expect(plan.cappedAudioOnlyExtras).toBe(2);
    // Every other peer gets each camera, people past the cap included.
    expect(plan.outboundStreams).toBe(5);
    expect(plan.width).toBe(LIVE_VIDEO_WIDTH);
    expect(plan.height).toBe(LIVE_VIDEO_HEIGHT);
    expect(plan.fps).toBe(LIVE_VIDEO_FPS);
    // (2.5 Mbps - 320 kbps reserve) / 5 peers, under the 500 kbps ceiling.
    expect(plan.perPeerBitrateBps).toBe(436_000);
    expect(plan.reservedAudioAndKeeperBps).toBe(320_000);
    expect(
      plan.admissions.filter((a) => a.reason === "participant_cap_reached"),
    ).toHaveLength(2);
  });

  it("enforces minimum AUDIO_PRIORITY_RESERVE_BPS and scales down or disables video before touching audio", () => {
    const tight = planLiveVideoRoom({
      availableUplinkBps: 700_000,
      participants: makeParticipants(4),
    });
    expect(tight.reservedAudioAndKeeperBps).toBe(AUDIO_PRIORITY_RESERVE_BPS);
    expect(tight.liveVideoEnabled).toBe(true);
    expect(tight.perPeerBitrateBps).toBeGreaterThanOrEqual(LIVE_VIDEO_MIN_BPS);
    expect(tight.fps).toBe(10);

    const starved = planLiveVideoRoom({
      availableUplinkBps: 350_000,
      participants: makeParticipants(4),
    });
    expect(starved.liveVideoEnabled).toBe(false);
    expect(starved.disableReason).toBe("insufficient_uplink_budget");
    expect(starved.audioProtected).toBe(true);
    expect(starved.localKeeperProtected).toBe(true);
    expect(starved.perPeerBitrateBps).toBe(0);
    expect(starved.fps).toBe(0);
  });

  it("steps down on pressureLevel and disables live preview on critical pressure or offline", () => {
    const serious = planLiveVideoRoom({
      availableUplinkBps: 5_000_000,
      participants: makeParticipants(2),
      pressureLevel: "serious",
    });
    expect(serious.liveVideoEnabled).toBe(true);
    expect(serious.perPeerBitrateBps).toBe(200_000);
    expect(serious.fps).toBe(10);

    const critical = planLiveVideoRoom({
      availableUplinkBps: 5_000_000,
      participants: makeParticipants(2),
      pressureLevel: "critical",
    });
    expect(critical.liveVideoEnabled).toBe(false);
    expect(critical.disableReason).toBe("pressure_audio_fallback");

    const offline = planLiveVideoRoom({
      availableUplinkBps: 5_000_000,
      participants: makeParticipants(6),
      online: false,
    });
    expect(offline.liveVideoEnabled).toBe(false);
    expect(offline.disableReason).toBe("offline");
    expect(offline.offlineNotice).toBe("Uploads when the host is online");
    expect(offline.cappedAudioOnlyExtras).toBe(0);
    expect(offline.admissions.every((a) => a.reason === "offline")).toBe(true);

    // 1 cam-on host + 3 cam-off guests still consumes 3 outbound P2P streams
    const mixedMesh = planLiveVideoRoom({
      availableUplinkBps: 500_000,
      participants: [
        ...makeParticipants(1),
        {
          id: "g-1",
          displayName: "G1",
          cameraEnabled: false,
          videoConsentGranted: true,
        },
        {
          id: "g-2",
          displayName: "G2",
          cameraEnabled: false,
          videoConsentGranted: true,
        },
        {
          id: "g-3",
          displayName: "G3",
          cameraEnabled: false,
          videoConsentGranted: true,
        },
      ],
    });
    expect(mixedMesh.liveVideoEnabled).toBe(false);
    expect(mixedMesh.disableReason).toBe("insufficient_uplink_budget");
    expect(mixedMesh.audioProtected).toBe(true);
  });
});

describe("planRecordRoomVideoTiles", () => {
  it("computes exact non-overlapping 4:3 tiles for <= 4 consented participants and audio tiles beyond 4 or unconsented", () => {
    const participants: LiveVideoParticipantInput[] = [
      ...makeParticipants(3),
      {
        id: "no-consent",
        displayName: "No Consent Guest",
        cameraEnabled: true,
        videoConsentGranted: false,
        speaking: true,
      },
      {
        id: "p-4",
        displayName: "Guest 4",
        cameraEnabled: true,
        videoConsentGranted: true,
      },
      {
        id: "p-5-extra",
        displayName: "Guest 5",
        cameraEnabled: true,
        videoConsentGranted: true,
      },
    ];

    const layout = planRecordRoomVideoTiles({
      participants,
      roomWidthPx: 1280,
      roomHeightPx: 720,
      gutterPx: 16,
      prefersReducedMotion: false,
    });

    expect(layout.videoTileCount).toBe(4);
    expect(layout.audioOnlyCount).toBe(2);
    expect(layout.videoTiles.some((t) => t.id === "no-consent")).toBe(false);
    expect(layout.audioTiles.map((t) => [t.id, t.reason])).toEqual([
      ["no-consent", "video_consent_required"],
      ["p-5-extra", "participant_cap_reached"],
    ]);

    for (const tile of layout.videoTiles) {
      expect(tile.aspectRatio).toBe("4:3");
      expect(tile.width * 3).toBe(tile.height * 4);
      expect(tile.x).toBeGreaterThanOrEqual(0);
      expect(tile.y).toBeGreaterThanOrEqual(0);
      expect(tile.x + tile.width).toBeLessThanOrEqual(1280);
      expect(tile.y + tile.height).toBeLessThanOrEqual(720);
      expect(tile.autoplayPulse).toBe(true);
    }

    for (let i = 0; i < layout.videoTiles.length; i += 1) {
      for (let j = i + 1; j < layout.videoTiles.length; j += 1) {
        const a = layout.videoTiles[i];
        const b = layout.videoTiles[j];
        if (!a || !b) continue;
        const separated =
          a.x + a.width + 16 <= b.x ||
          b.x + b.width + 16 <= a.x ||
          a.y + a.height + 16 <= b.y ||
          b.y + b.height + 16 <= a.y;
        expect(separated).toBe(true);
      }
    }
  });

  it("enforces reduced motion by disabling autoplayPulse and animateSpeakingRing on all tiles", () => {
    const layout = planRecordRoomVideoTiles({
      participants: [
        {
          id: "host",
          displayName: "Host",
          cameraEnabled: true,
          videoConsentGranted: true,
          speaking: true,
        },
        {
          id: "guest",
          displayName: "Guest",
          cameraEnabled: false,
          videoConsentGranted: true,
          speaking: true,
        },
      ],
      roomWidthPx: 800,
      roomHeightPx: 600,
      prefersReducedMotion: true,
    });

    expect(layout.videoTiles[0]?.autoplayPulse).toBe(false);
    expect(layout.videoTiles[0]?.animateSpeakingRing).toBe(false);
    expect(layout.videoTiles[0]?.staticSpeakingBorder).toBe(true);
    expect(layout.audioTiles[0]?.autoplayPulse).toBe(false);
    expect(layout.audioTiles[0]?.animateSpeakingRing).toBe(false);
    expect(layout.audioTiles[0]?.staticSpeakingBorder).toBe(true);
  });
});

describe("evaluateGuestVideoPreflight", () => {
  it("protects 700 MiB audio reserve, steps down on tight storage/battery, and handles K3/K4 badges", () => {
    const k2TightStorage = evaluateGuestVideoPreflight({
      tier: "K2",
      camera: { width: 1920, height: 1080, fps: 30 },
      durationMinutes: 60,
      availableStorageBytes: AUDIO_STORAGE_RESERVE_BYTES + 2_500_000_000,
      storagePersisted: false,
      batteryLevel: 0.12,
      charging: false,
    });
    expect(k2TightStorage.audioReserveBytes).toBe(AUDIO_STORAGE_RESERVE_BYTES);
    expect(k2TightStorage.audioReserveProtected).toBe(true);
    expect(k2TightStorage.recommendedMode).toBe("video");
    expect(k2TightStorage.recommendedRung).toBe("360p30");
    expect(k2TightStorage.reducedRecoveryBadge).toBe(false);
    expect(k2TightStorage.warnings).toContain("storage_not_persisted");
    expect(k2TightStorage.warnings).toContain("low_battery");
    expect(k2TightStorage.warnings).toContain("low_storage");

    // 4K30 camera stepping down on lowBattery must NOT jump to 1080p60 (fps=60 > 30)
    const k2_4k30LowBat = evaluateGuestVideoPreflight({
      tier: "K2",
      camera: { width: 3840, height: 2160, fps: 30 },
      durationMinutes: 10,
      availableStorageBytes: 50_000_000_000,
      storagePersisted: true,
      batteryLevel: 0.1,
      charging: false,
      pacedUplinkBps: 100_000_000,
      measured4kProbe: { fps: 30, maxQueueDepth: 1, durationSec: 12 },
    });
    expect(k2_4k30LowBat.recommendedRung).toBe("1080p30");

    // 720p30 camera clamps to 720p30 BEFORE applying lowBattery step -> 360p30
    const k2_720LowBat = evaluateGuestVideoPreflight({
      tier: "K2",
      camera: { width: 1280, height: 720, fps: 30 },
      durationMinutes: 10,
      availableStorageBytes: 50_000_000_000,
      storagePersisted: true,
      batteryLevel: 0.1,
      charging: false,
    });
    expect(k2_720LowBat.recommendedRung).toBe("360p30");

    // 360p15 camera clamps to 360p30 floor BEFORE lowBattery step -> audio-only
    const k2_360LowBat = evaluateGuestVideoPreflight({
      tier: "K2",
      camera: { width: 640, height: 360, fps: 15 },
      durationMinutes: 10,
      availableStorageBytes: 50_000_000_000,
      storagePersisted: true,
      batteryLevel: 0.1,
      charging: false,
    });
    expect(k2_360LowBat.recommendedRung).toBe("audio-only");

    const belowReserve = evaluateGuestVideoPreflight({
      tier: "K2",
      camera: { width: 1920, height: 1080, fps: 30 },
      durationMinutes: 30,
      availableStorageBytes: AUDIO_STORAGE_RESERVE_BYTES - 10_000_000,
      storagePersisted: true,
    });
    expect(belowReserve.recommendedMode).toBe("audio_only_fallback");
    expect(belowReserve.recommendedRung).toBe("audio-only");
    expect(belowReserve.projectedVideoBytes).toBe(0);
    expect(belowReserve.audioReserveProtected).toBe(false);
    expect(belowReserve.warnings).toContain("low_storage");

    const k3Ok = evaluateGuestVideoPreflight({
      tier: "K3",
      camera: { width: 1280, height: 720, fps: 30 },
      durationMinutes: 15,
      availableStorageBytes: 5_000_000_000,
      storagePersisted: true,
    });
    expect(k3Ok.reducedRecoveryBadge).toBe(true);
    expect(k3Ok.recommendedRung).toBe("720p30");
    expect(k3Ok.warnings).toEqual(["k3_reduced_recovery"]);

    const k4 = evaluateGuestVideoPreflight({
      tier: "K4",
      camera: { width: 1920, height: 1080, fps: 30 },
      durationMinutes: 30,
      availableStorageBytes: 4_000_000_000,
      storagePersisted: true,
    });
    expect(k4.recommendedMode).toBe("audio_only_fallback");
    expect(k4.recommendedRung).toBe("audio-only");
    expect(k4.warnings).toContain("k4_audio_only");
  });

  it("throws RangeError on invalid inputs", () => {
    expect(() =>
      planLiveVideoRoom({
        availableUplinkBps: Number.NaN,
        participants: [],
      }),
    ).toThrow(RangeError);

    expect(() =>
      planRecordRoomVideoTiles({
        participants: makeParticipants(1),
        roomWidthPx: 2,
        roomHeightPx: 2,
      }),
    ).toThrow(RangeError);

    expect(() =>
      evaluateGuestVideoPreflight({
        tier: "K2",
        camera: { width: 1280, height: 720, fps: 30 },
        durationMinutes: 10,
        availableStorageBytes: 1_000_000_000,
        batteryLevel: 1.5,
      }),
    ).toThrow(RangeError);

    expect(() =>
      evaluateGuestVideoPreflight({
        tier: "K2",
        camera: { width: 1280, height: 720, fps: 30 },
        durationMinutes: 10,
        availableStorageBytes: 1_000_000_000,
        pacedUplinkBps: -500,
      }),
    ).toThrow(RangeError);
  });
});

describe("localLiveVideoSendCaps", () => {
  const room = (count: number, extra = {}) =>
    planLiveVideoRoom({
      availableUplinkBps: 2_500_000,
      participants: makeParticipants(count),
      ...extra,
    });

  it("sends an admitted local camera at the plan's per-peer rate and 360p15", () => {
    expect(localLiveVideoSendCaps(room(3), "p-1")).toEqual({
      maxBitrateBps: LIVE_VIDEO_MAX_BPS,
      maxFramerate: LIVE_VIDEO_FPS,
      maxHeight: LIVE_VIDEO_HEIGHT,
    });
  });

  it("sends nothing past the 4-camera cap, without an id, or with video off", () => {
    expect(localLiveVideoSendCaps(room(6), "p-5")).toBeNull();
    expect(localLiveVideoSendCaps(room(3), undefined)).toBeNull();
    expect(localLiveVideoSendCaps(room(3), "  ")).toBeNull();
    expect(localLiveVideoSendCaps(null, "p-1")).toBeNull();
    expect(
      localLiveVideoSendCaps(room(3, { pressureLevel: "critical" }), "p-1"),
    ).toBeNull();
    expect(
      localLiveVideoSendCaps(room(3, { availableUplinkBps: 200_000 }), "p-1"),
    ).toBeNull();
  });

  it("shares the budget with producers, who receive every camera", () => {
    const alone = room(4);
    const watched = room(4, { receiveOnlyPeers: 2 });
    expect(watched.outboundStreams).toBe(alone.outboundStreams + 2);
    expect(watched.perPeerBitrateBps).toBe(
      Math.floor((2_500_000 - 192_000) / 5),
    );
    expect(watched.perPeerBitrateBps).toBeLessThan(LIVE_VIDEO_MAX_BPS);
    expect(() => room(2, { receiveOnlyPeers: -1 })).toThrow(RangeError);
  });

  it("follows pressure down to a lower rate and frame rate", () => {
    const caps = localLiveVideoSendCaps(
      room(3, { pressureLevel: "serious" }),
      "p-1",
    );
    expect(caps?.maxBitrateBps).toBe(200_000);
    expect(caps?.maxFramerate).toBe(10);
  });
});

describe("live video through the media server (#6557)", () => {
  const sfuRoom = (count: number, extra = {}) =>
    planLiveVideoRoom({
      availableUplinkBps: 2_500_000,
      participants: makeParticipants(count),
      topology: "sfu",
      ...extra,
    });

  it("sends every camera in a room of 10 and uploads each one once", () => {
    expect(liveVideoParticipantCap("sfu")).toBe(10);
    expect(liveVideoParticipantCap("mesh")).toBe(MAX_LIVE_VIDEO_PARTICIPANTS);
    expect(liveVideoParticipantCap()).toBe(MAX_LIVE_VIDEO_PARTICIPANTS);
    const plan = sfuRoom(10, { receiveOnlyPeers: 2 });
    expect(plan.liveVideoEnabled).toBe(true);
    expect(plan.activeVideoParticipants).toBe(
      MEDIA_SERVER_LIVE_VIDEO_PARTICIPANTS,
    );
    expect(plan.cappedAudioOnlyExtras).toBe(0);
    expect(plan.outboundStreams).toBe(1);
    expect(plan.perPeerBitrateBps).toBe(LIVE_VIDEO_MAX_BPS);
    expect(plan.fps).toBe(LIVE_VIDEO_FPS);
    expect(localLiveVideoSendCaps(plan, "p-10")).toEqual({
      maxBitrateBps: LIVE_VIDEO_MAX_BPS,
      maxFramerate: LIVE_VIDEO_FPS,
      maxHeight: LIVE_VIDEO_HEIGHT,
    });
  });

  it("keeps the same 10 people to 4 cameras in a room without one", () => {
    const plan = planLiveVideoRoom({
      availableUplinkBps: 2_500_000,
      participants: makeParticipants(10),
    });
    expect(plan.activeVideoParticipants).toBe(MAX_LIVE_VIDEO_PARTICIPANTS);
    expect(plan.cappedAudioOnlyExtras).toBe(6);
    expect(plan.outboundStreams).toBe(9);
  });

  it("still protects audio first and follows pressure", () => {
    const starved = sfuRoom(10, { availableUplinkBps: 300_000 });
    expect(starved.liveVideoEnabled).toBe(false);
    expect(starved.disableReason).toBe("insufficient_uplink_budget");
    expect(starved.reservedAudioAndKeeperBps).toBe(AUDIO_PRIORITY_RESERVE_BPS);
    const serious = sfuRoom(10, { pressureLevel: "serious" });
    expect(serious.perPeerBitrateBps).toBe(200_000);
    expect(serious.fps).toBe(10);
    expect(sfuRoom(10, { pressureLevel: "critical" }).liveVideoEnabled).toBe(
      false,
    );
  });

  it("leaves room for the small simulcast layer inside the video budget", () => {
    const plan = sfuRoom(10, { availableUplinkBps: 600_000 });
    const budget = 600_000 - AUDIO_PRIORITY_RESERVE_BPS;
    expect(plan.liveVideoEnabled).toBe(true);
    const full = plan.perPeerBitrateBps;
    const small = Math.floor(full / SFU_SMALL_LAYER_DIVISOR);
    expect(full).toBe(Math.floor((budget * 3) / 4));
    expect(full + small).toBeLessThanOrEqual(budget);
  });

  it("refuses an eleventh camera", () => {
    const plan = sfuRoom(11);
    expect(plan.activeVideoParticipants).toBe(10);
    expect(plan.admissions[10]?.reason).toBe("participant_cap_reached");
  });

  function tilesFor(count: number, width: number, height: number) {
    return planRecordRoomVideoTiles({
      participants: makeParticipants(count),
      roomWidthPx: width,
      roomHeightPx: height,
      gutterPx: 12,
      topology: "sfu",
    });
  }

  function columns(tiles: readonly { x: number }[]): number {
    return new Set(tiles.map((t) => t.x)).size;
  }

  it.each([
    [5, 3],
    [9, 3],
    [10, 4],
  ])(
    "lays out %i camera tiles in %i columns on a wide screen",
    (count, cols) => {
      const layout = tilesFor(count, 1280, 720);
      expect(layout.videoTileCount).toBe(count);
      expect(layout.audioOnlyCount).toBe(0);
      expect(columns(layout.videoTiles)).toBe(cols);
      for (const tile of layout.videoTiles) {
        expect(tile.width * 3).toBe(tile.height * 4);
        expect(tile.x + tile.width).toBeLessThanOrEqual(1280);
        expect(tile.y + tile.height).toBeLessThanOrEqual(720);
      }
    },
  );

  it("keeps 2 columns for 10 cameras on an upright phone", () => {
    const layout = tilesFor(10, 360, 720);
    expect(layout.videoTileCount).toBe(10);
    expect(columns(layout.videoTiles)).toBe(2);
    for (const tile of layout.videoTiles) {
      expect(tile.y + tile.height).toBeLessThanOrEqual(720);
    }
  });

  it("keeps the 4-camera layout unchanged without a media server", () => {
    const layout = planRecordRoomVideoTiles({
      participants: makeParticipants(10),
      roomWidthPx: 1280,
      roomHeightPx: 720,
    });
    expect(layout.videoTileCount).toBe(4);
    expect(layout.audioOnlyCount).toBe(6);
    expect(columns(layout.videoTiles)).toBe(2);
  });
});
