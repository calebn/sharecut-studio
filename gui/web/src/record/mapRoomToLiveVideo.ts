import type { ViewerWidth } from "../system/roomViewModel";
import type {
  GuestVideoPreflightInput,
  LiveVideoParticipantInput,
  LiveVideoTopology,
} from "./keeper/liveVideoPolicy";
import type { ComputePressureLevel } from "./keeper/pressureLadder";
import type { VideoRungId } from "./keeper/videoCapabilities";
import type { VideoSegmentReclaimInput } from "./keeper/videoReclaim";
import { participantName } from "./participantName";
import type { RecordParticipant, RecordSnapshot } from "./types";
import {
  sanitizeParticipantDisplayName,
  type UseRecordLiveVideoOptions,
} from "./useRecordLiveVideo";

export type RoomVideoParticipantOverrides = {
  readonly cameraEnabled?: boolean;
  readonly videoConsentGranted?: boolean;
  readonly speaking?: boolean;
};

export type MapRoomToLiveVideoInput = {
  readonly videoEnabled: boolean;
  readonly roomCapabilityVideo: boolean;
  readonly snapshot: RecordSnapshot | null;
  readonly localParticipantId?: string | null;
  readonly online?: boolean;
  readonly prefersReducedMotion?: boolean;
  readonly viewerWidth?: ViewerWidth;
  readonly roomWidthPx?: number;
  readonly roomHeightPx?: number;
  readonly gutterPx?: number;
  readonly availableUplinkBps?: number;
  readonly audioBitrateBps?: number;
  readonly keeperUploadReserveBps?: number;
  readonly pressureLevel?: ComputePressureLevel;
  readonly pressureRung?: VideoRungId;
  readonly preflightInput?: GuestVideoPreflightInput | null;
  readonly keeperSegments?: readonly VideoSegmentReclaimInput[];
  readonly audioPriorityOnlyOverride?: boolean;
  readonly cameraPermissionState?: "granted" | "denied" | "prompt";
  readonly unsupportedCodec?: boolean;
  readonly storageKeyScope?: string;
  /** How the room's live media travels (`room.live_media`, #6557). */
  readonly liveMedia?: LiveVideoTopology;
  readonly people?: readonly {
    readonly id?: string;
    readonly speaking?: boolean;
  }[];
  readonly speakingByParticipantId?: Readonly<Record<string, boolean>>;
  readonly participantOverrides?: Readonly<
    Record<string, RoomVideoParticipantOverrides>
  >;
};

const DEFAULT_WIDTH_BY_VIEWER: Readonly<Record<ViewerWidth, number>> = {
  phone: 390,
  "phone-landscape": 640,
  desktop: 960,
};

const DEFAULT_HEIGHT_BY_VIEWER: Readonly<Record<ViewerWidth, number>> = {
  phone: 640,
  "phone-landscape": 360,
  desktop: 540,
};

export type LiveVideoRoomGateInput = {
  readonly videoEnabled?: boolean;
  readonly bootstrapVideoEnabled?: boolean;
  readonly modelsVideo?: boolean;
  readonly bootstrapCapabilities?: readonly string[] | null;
  readonly snapshot?: Pick<
    RecordSnapshot,
    "capabilities" | "video_enabled"
  > | null;
};

/** Resolves global `PODCAST_VIDEO` and room `video` capability flags for both JoinSheet and RecordRoomLiveVideo. */
export function resolveLiveVideoRoomGate(input: LiveVideoRoomGateInput): {
  readonly effectiveVideoEnabled: boolean;
  readonly roomCapabilityVideo: boolean;
  readonly videoCapable: boolean;
} {
  const effectiveVideoEnabled = Boolean(
    input.videoEnabled ?? input.bootstrapVideoEnabled ?? input.modelsVideo,
  );
  const roomCapabilityVideo = roomHasVideoCapability(
    input.bootstrapCapabilities ?? input.snapshot?.capabilities,
    input.snapshot?.video_enabled,
  );
  return {
    effectiveVideoEnabled,
    roomCapabilityVideo,
    videoCapable: effectiveVideoEnabled && roomCapabilityVideo,
  };
}

/** True only when the room carries the `video` capability (or explicit room hint when capabilities are absent). */
export function roomHasVideoCapability(
  capabilities?: readonly string[] | null,
  videoEnabledHint?: boolean,
): boolean {
  if (Array.isArray(capabilities)) {
    return capabilities.includes("video");
  }
  return videoEnabledHint === true;
}

/**
 * True only when the local participant is a non-declined host (`consented !== false`)
 * or a consented recorded guest (`consented === true`). Producers, unconsented/declined
 * guests, removed participants, and unknown ids never record local video (`VID-16` Slice 5).
 */
export function canRecordLocalRoomVideo(
  snapshot: Pick<RecordSnapshot, "participants"> | null | undefined,
  localParticipantId?: string | null,
): boolean {
  const cleanId = localParticipantId?.trim() ?? "";
  if (!snapshot || !cleanId) {
    return false;
  }
  const participant = snapshot.participants.find(
    (entry) => entry.participant_id === cleanId,
  );
  if (!participant || participant.removed) {
    return false;
  }
  if (participant.role === "host") {
    return participant.consented !== false;
  }
  if (participant.role === "guest") {
    return participant.consented === true;
  }
  return false;
}

/** Reads `prefers-reduced-motion: reduce` safely in browser or JSDOM test environments. */
export function prefersReducedMotionNow(): boolean {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Maps Record Room layout breakpoints to initial container dimensions for tile planning. */
export function roomViewportDimensions(viewerWidth: ViewerWidth = "desktop"): {
  readonly roomWidthPx: number;
  readonly roomHeightPx: number;
} {
  return {
    roomWidthPx: DEFAULT_WIDTH_BY_VIEWER[viewerWidth],
    roomHeightPx: DEFAULT_HEIGHT_BY_VIEWER[viewerWidth],
  };
}

function ownRecordEntry<V>(
  record: Readonly<Record<string, V>> | undefined,
  key: string,
): V | undefined {
  if (!record || !Object.hasOwn(record, key)) {
    return undefined;
  }
  return record[key];
}

function mapParticipant(
  participant: RecordParticipant,
  index: number,
  localParticipantId: string | undefined,
  speakingFromPeople: ReadonlyMap<string, boolean>,
  speakingByParticipantId: Readonly<Record<string, boolean>> | undefined,
  participantOverrides:
    | Readonly<Record<string, RoomVideoParticipantOverrides>>
    | undefined,
): LiveVideoParticipantInput {
  const id =
    participant.participant_id.trim() || `participant-${String(index + 1)}`;
  const isLocal = localParticipantId !== undefined && id === localParticipantId;
  const override = ownRecordEntry(participantOverrides, id);
  const connectedForVideo =
    participant.connected && participant.reconnecting_since_wall_ms == null;
  const consentedInRoom =
    participant.role === "host"
      ? participant.consented !== false
      : participant.consented === true;
  const videoConsentGranted =
    override?.videoConsentGranted ??
    (consentedInRoom && (participant.video_consent_granted ?? true));
  const cameraEnabled = connectedForVideo
    ? (override?.cameraEnabled ??
      participant.camera_enabled ??
      videoConsentGranted)
    : false;
  const fallbackSpeaking =
    ownRecordEntry(speakingByParticipantId, id) ??
    speakingFromPeople.get(id) ??
    false;
  const speaking =
    connectedForVideo &&
    !participant.muted &&
    Boolean(override?.speaking ?? fallbackSpeaking);

  return {
    id,
    displayName: sanitizeParticipantDisplayName(
      participantName(participant) ?? "",
      participant.role === "host",
    ),
    cameraEnabled,
    videoConsentGranted,
    speaking,
    isLocal,
  };
}

/**
 * Maps live Record Room snapshot/roster state into `useRecordLiveVideo` options
 * (`VID-16` Slice 2), enforcing `PODCAST_VIDEO` + room `video` capability
 * sovereignty, disconnected/reconnecting audio fallback, and name sanitization.
 */
export function mapRoomToLiveVideo(
  input: MapRoomToLiveVideoInput,
): UseRecordLiveVideoOptions {
  const videoEnabled = Boolean(input.videoEnabled);
  const roomCapabilityVideo = Boolean(input.roomCapabilityVideo);
  const viewport = roomViewportDimensions(input.viewerWidth);
  const roomWidthPx = input.roomWidthPx ?? viewport.roomWidthPx;
  const roomHeightPx = input.roomHeightPx ?? viewport.roomHeightPx;
  const normalizedLocalId = input.localParticipantId?.trim() || undefined;

  if (!videoEnabled || !roomCapabilityVideo || !input.snapshot) {
    return {
      videoEnabled,
      roomCapabilityVideo,
      participants: [],
      online: input.online ?? true,
      prefersReducedMotion: input.prefersReducedMotion ?? false,
      roomWidthPx,
      roomHeightPx,
      gutterPx: input.gutterPx,
      availableUplinkBps: input.availableUplinkBps,
      audioBitrateBps: input.audioBitrateBps,
      keeperUploadReserveBps: input.keeperUploadReserveBps,
      pressureLevel: input.pressureLevel,
      pressureRung: input.pressureRung,
      preflightInput: null,
      keeperSegments: input.keeperSegments,
      localParticipantId: normalizedLocalId,
      audioPriorityOnlyOverride: input.audioPriorityOnlyOverride,
      cameraPermissionState: input.cameraPermissionState,
      unsupportedCodec: input.unsupportedCodec,
      storageKeyScope: "",
    };
  }

  const speakingFromPeople = new Map<string, boolean>();
  for (const person of input.people ?? []) {
    if (person.id) {
      speakingFromPeople.set(person.id, Boolean(person.speaking));
    }
  }

  const participants: LiveVideoParticipantInput[] = [];
  const seenIds = new Set<string>();
  let receiveOnlyPeers = 0;
  input.snapshot.participants.forEach((participant, index) => {
    if (participant.removed) return;
    if (participant.role === "producer") {
      if (participant.connected) receiveOnlyPeers += 1;
      return;
    }
    const mapped = mapParticipant(
      participant,
      index,
      normalizedLocalId,
      speakingFromPeople,
      input.speakingByParticipantId,
      input.participantOverrides,
    );
    if (seenIds.has(mapped.id)) {
      return;
    }
    seenIds.add(mapped.id);
    participants.push(mapped);
  });

  const sessionId = input.snapshot.session_id.trim();
  const defaultScope = sessionId
    ? `session:${sessionId}:${normalizedLocalId ?? "viewer"}`
    : "";

  return {
    videoEnabled,
    roomCapabilityVideo,
    participants,
    availableUplinkBps: input.availableUplinkBps,
    audioBitrateBps: input.audioBitrateBps,
    keeperUploadReserveBps: input.keeperUploadReserveBps,
    receiveOnlyPeers,
    topology: input.liveMedia,
    pressureLevel: input.pressureLevel,
    pressureRung: input.pressureRung,
    online: input.online ?? true,
    roomWidthPx,
    roomHeightPx,
    gutterPx: input.gutterPx,
    prefersReducedMotion: input.prefersReducedMotion ?? false,
    preflightInput: input.preflightInput ?? null,
    keeperSegments: input.keeperSegments,
    localParticipantId: normalizedLocalId,
    audioPriorityOnlyOverride: input.audioPriorityOnlyOverride,
    cameraPermissionState: input.cameraPermissionState,
    unsupportedCodec: input.unsupportedCodec,
    storageKeyScope: input.storageKeyScope ?? defaultScope,
  };
}
