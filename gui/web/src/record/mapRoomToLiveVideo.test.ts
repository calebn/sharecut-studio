import { describe, expect, it } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import {
  canRecordLocalRoomVideo,
  mapRoomToLiveVideo,
  resolveLiveVideoRoomGate,
  roomHasVideoCapability,
  roomViewportDimensions,
} from "./mapRoomToLiveVideo";

describe("canRecordLocalRoomVideo", () => {
  it("allows only non-declined hosts and consented guests while rejecting producers, unconsented guests, and removed participants", () => {
    const snap = recordSnapshot({
      participants: [
        recordParticipant({
          participant_id: "p_host",
          role: "host",
          consented: true,
        }),
        recordParticipant({
          participant_id: "p_host_null",
          role: "host",
          consented: null,
        }),
        recordParticipant({
          participant_id: "p_host_off",
          role: "host",
          consented: false,
        }),
        recordParticipant({
          participant_id: "p_guest_ok",
          role: "guest",
          consented: true,
        }),
        recordParticipant({
          participant_id: "p_guest_pending",
          role: "guest",
          consented: null,
        }),
        recordParticipant({
          participant_id: "p_guest_declined",
          role: "guest",
          consented: false,
        }),
        recordParticipant({
          participant_id: "p_guest_removed",
          role: "guest",
          consented: true,
          removed: true,
        }),
        recordParticipant({
          participant_id: "p_producer",
          role: "producer",
          consented: true,
        }),
      ],
    });

    expect(canRecordLocalRoomVideo(null, "p_host")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "p_unknown")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "p_host")).toBe(true);
    expect(canRecordLocalRoomVideo(snap, "p_host_null")).toBe(true);
    expect(canRecordLocalRoomVideo(snap, "p_host_off")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "p_guest_ok")).toBe(true);
    expect(canRecordLocalRoomVideo(snap, "p_guest_pending")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "p_guest_declined")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "p_guest_removed")).toBe(false);
    expect(canRecordLocalRoomVideo(snap, "p_producer")).toBe(false);
  });
});

describe("roomHasVideoCapability", () => {
  it("returns true only when capabilities include video or explicit hint is set", () => {
    expect(roomHasVideoCapability(undefined)).toBe(false);
    expect(roomHasVideoCapability(null)).toBe(false);
    expect(roomHasVideoCapability(["join", "monitor", "comment"])).toBe(false);
    expect(roomHasVideoCapability(["join", "monitor"], true)).toBe(false);
    expect(roomHasVideoCapability([], true)).toBe(false);
    expect(roomHasVideoCapability(["join", "video"])).toBe(true);
    expect(roomHasVideoCapability(undefined, true)).toBe(true);
    expect(roomHasVideoCapability(null, true)).toBe(true);
  });
});

describe("resolveLiveVideoRoomGate", () => {
  it("requires both global video enablement and room video capability", () => {
    expect(
      resolveLiveVideoRoomGate({
        bootstrapVideoEnabled: true,
        bootstrapCapabilities: ["join", "video"],
      }),
    ).toEqual({
      effectiveVideoEnabled: true,
      roomCapabilityVideo: true,
      videoCapable: true,
    });
    expect(
      resolveLiveVideoRoomGate({
        videoEnabled: false,
        bootstrapVideoEnabled: true,
        bootstrapCapabilities: ["join", "video"],
      }).videoCapable,
    ).toBe(false);
    expect(
      resolveLiveVideoRoomGate({
        bootstrapVideoEnabled: true,
        bootstrapCapabilities: ["join", "monitor"],
        snapshot: { capabilities: ["join", "video"], video_enabled: true },
      }).videoCapable,
    ).toBe(false);
  });
});

describe("roomViewportDimensions", () => {
  it("maps each RoomView width breakpoint to predictable dimensions", () => {
    expect(roomViewportDimensions("phone")).toEqual({
      roomWidthPx: 390,
      roomHeightPx: 640,
    });
    expect(roomViewportDimensions("phone-landscape")).toEqual({
      roomWidthPx: 640,
      roomHeightPx: 360,
    });
    expect(roomViewportDimensions("desktop")).toEqual({
      roomWidthPx: 960,
      roomHeightPx: 540,
    });
  });
});

describe("mapRoomToLiveVideo", () => {
  it("stays fail-closed with empty participants and blank storage scope when gated off", () => {
    const snapshot = recordSnapshot({
      session_id: "sess-gated",
      participants: [
        recordParticipant({
          participant_id: "p_host",
          role: "host",
          display_name: "Host",
        }),
        recordParticipant({
          participant_id: "p_g",
          role: "guest",
          display_name: "Ava",
        }),
      ],
    });

    const flagOff = mapRoomToLiveVideo({
      videoEnabled: false,
      roomCapabilityVideo: true,
      snapshot,
      localParticipantId: "p_g",
      storageKeyScope: "custom-scope",
    });
    expect(flagOff.videoEnabled).toBe(false);
    expect(flagOff.roomCapabilityVideo).toBe(true);
    expect(flagOff.participants).toEqual([]);
    expect(flagOff.preflightInput).toBeNull();
    expect(flagOff.storageKeyScope).toBe("");

    const capOff = mapRoomToLiveVideo({
      videoEnabled: true,
      roomCapabilityVideo: false,
      snapshot,
      localParticipantId: "p_g",
    });
    expect(capOff.videoEnabled).toBe(true);
    expect(capOff.roomCapabilityVideo).toBe(false);
    expect(capOff.participants).toEqual([]);
    expect(capOff.storageKeyScope).toBe("");

    const noSnap = mapRoomToLiveVideo({
      videoEnabled: true,
      roomCapabilityVideo: true,
      snapshot: null,
    });
    expect(noSnap.participants).toEqual([]);
    expect(noSnap.storageKeyScope).toBe("");
  });

  it("sanitizes missing/blank names, drops removed/producer entries, and forces disconnected/reconnecting peers off camera", () => {
    const snapshot = recordSnapshot({
      session_id: "sess-live-1",
      participants: [
        recordParticipant({
          participant_id: "p_host",
          role: "host",
          display_name: "   ",
          connected: true,
          consented: null,
        }),
        recordParticipant({
          participant_id: "p_g1",
          role: "guest",
          display_name: "\n\t  ",
          connected: true,
          consented: true,
        }),
        recordParticipant({
          participant_id: "p_g2",
          role: "guest",
          display_name: "Dropped Guest",
          connected: false,
          consented: true,
        }),
        recordParticipant({
          participant_id: "p_g3",
          role: "guest",
          display_name: "Reconnecting Guest",
          connected: true,
          consented: true,
          reconnecting_since_wall_ms: 1_234,
        }),
        recordParticipant({
          participant_id: "p_g4",
          role: "guest",
          display_name: "Pending Guest",
          connected: true,
          consented: null,
        }),
        recordParticipant({
          participant_id: "p_prod",
          role: "producer",
          display_name: "Producer",
          connected: true,
          consented: null,
        }),
        recordParticipant({
          participant_id: "p_removed",
          role: "guest",
          display_name: "Removed",
          connected: false,
          removed: true,
        }),
        // Duplicate ID should be ignored cleanly.
        recordParticipant({
          participant_id: "p_g1",
          role: "guest",
          display_name: "Duplicate",
          connected: true,
          consented: true,
        }),
      ],
    });

    const mapped = mapRoomToLiveVideo({
      videoEnabled: true,
      roomCapabilityVideo: true,
      snapshot,
      localParticipantId: "p_g1",
      online: true,
      prefersReducedMotion: true,
      viewerWidth: "phone",
      people: [
        { id: "p_host", speaking: true },
        { id: "p_g1", speaking: true },
        { id: "p_g2", speaking: true },
      ],
    });

    expect(mapped.videoEnabled).toBe(true);
    expect(mapped.roomCapabilityVideo).toBe(true);
    expect(mapped.localParticipantId).toBe("p_g1");
    expect(mapped.prefersReducedMotion).toBe(true);
    expect(mapped.roomWidthPx).toBe(390);
    expect(mapped.roomHeightPx).toBe(640);
    expect(mapped.storageKeyScope).toBe("session:sess-live-1:p_g1");
    // The connected producer receives every camera, so it shares the budget.
    expect(mapped.receiveOnlyPeers).toBe(1);
    expect(mapped.topology).toBeUndefined();
    const viaServer = mapRoomToLiveVideo({
      videoEnabled: true,
      roomCapabilityVideo: true,
      snapshot,
      localParticipantId: "p_g1",
      liveMedia: "sfu",
    });
    expect(viaServer.topology).toBe("sfu");

    expect(mapped.participants).toEqual([
      {
        id: "p_host",
        displayName: "Host",
        cameraEnabled: true,
        videoConsentGranted: true,
        speaking: true,
        isLocal: false,
      },
      {
        id: "p_g1",
        displayName: "Guest",
        cameraEnabled: true,
        videoConsentGranted: true,
        speaking: true,
        isLocal: true,
      },
      {
        id: "p_g2",
        displayName: "Dropped Guest",
        cameraEnabled: false,
        videoConsentGranted: true,
        speaking: false,
        isLocal: false,
      },
      {
        id: "p_g3",
        displayName: "Reconnecting Guest",
        cameraEnabled: false,
        videoConsentGranted: true,
        speaking: false,
        isLocal: false,
      },
      {
        id: "p_g4",
        displayName: "Pending Guest",
        cameraEnabled: false,
        videoConsentGranted: false,
        speaking: false,
        isLocal: false,
      },
    ]);
  });

  it("silences speaking when muted and honors participant overrides", () => {
    const snapshot = recordSnapshot({
      session_id: "sess-live-2",
      participants: [
        recordParticipant({
          participant_id: "p_host",
          role: "host",
          display_name: "Host",
          muted: true,
        }),
        recordParticipant({
          participant_id: "p_g",
          role: "guest",
          display_name: "Ava",
          camera_enabled: false,
          video_consent_granted: true,
        }),
      ],
    });

    const mapped = mapRoomToLiveVideo({
      videoEnabled: true,
      roomCapabilityVideo: true,
      snapshot,
      localParticipantId: "p_host",
      speakingByParticipantId: { p_host: true, p_g: true },
      participantOverrides: {
        p_g: { cameraEnabled: true, speaking: false },
      },
    });

    expect(mapped.participants).toEqual([
      {
        id: "p_host",
        displayName: "Host",
        cameraEnabled: true,
        videoConsentGranted: true,
        speaking: false,
        isLocal: true,
      },
      {
        id: "p_g",
        displayName: "Ava",
        cameraEnabled: true,
        videoConsentGranted: true,
        speaking: false,
        isLocal: false,
      },
    ]);
  });

  it("never grants video consent to unjoined or declined guests even if video_consent_granted is set", () => {
    const snapshot = recordSnapshot({
      session_id: "sess-live-3",
      participants: [
        recordParticipant({
          participant_id: "p_unjoined",
          role: "guest",
          display_name: "Unjoined",
          consented: null,
          video_consent_granted: true,
        }),
        recordParticipant({
          participant_id: "p_declined",
          role: "guest",
          display_name: "Declined",
          consented: false,
          video_consent_granted: true,
        }),
      ],
    });

    const mapped = mapRoomToLiveVideo({
      videoEnabled: true,
      roomCapabilityVideo: true,
      snapshot,
      localParticipantId: "p_unjoined",
    });

    expect(mapped.participants).toEqual([
      {
        id: "p_unjoined",
        displayName: "Unjoined",
        cameraEnabled: false,
        videoConsentGranted: false,
        speaking: false,
        isLocal: true,
      },
      {
        id: "p_declined",
        displayName: "Declined",
        cameraEnabled: false,
        videoConsentGranted: false,
        speaking: false,
        isLocal: false,
      },
    ]);
  });
});
