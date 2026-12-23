import { useState } from "react";
import { errorMessage } from "../utils/apiError";
import { readLocal, removeLocal, writeLocal } from "../utils/storage";
import {
  evaluateGuestVideoPreflight,
  type GuestPreflightWarningCode,
  type GuestVideoPreflightInput,
  type GuestVideoPreflightResult,
  type LiveVideoParticipantInput,
  type LiveVideoRoomPlan,
  type LiveVideoTopology,
  type ParticipantAdmissionReason,
  planLiveVideoRoom,
  planRecordRoomVideoTiles,
  type RecordRoomTilePlan,
} from "./keeper/liveVideoPolicy";

export type { ParticipantAdmissionReason };

import type { ComputePressureLevel } from "./keeper/pressureLadder";
import type { VideoRungId } from "./keeper/videoCapabilities";
import {
  computeVideoBacklog,
  type VideoBacklogSummary,
  type VideoSegmentReclaimInput,
} from "./keeper/videoReclaim";

export type LocalLiveVideoMode = "camera_on" | "audio_only";

export type UseRecordLiveVideoOptions = {
  readonly videoEnabled: boolean;
  readonly roomCapabilityVideo: boolean;
  readonly participants: readonly LiveVideoParticipantInput[];
  readonly availableUplinkBps?: number;
  readonly audioBitrateBps?: number;
  readonly keeperUploadReserveBps?: number;
  /** Producers: they receive every camera but are not in `participants`. */
  readonly receiveOnlyPeers?: number;
  /** `sfu` when the room's live media goes through the host's media server. */
  readonly topology?: LiveVideoTopology;
  readonly pressureLevel?: ComputePressureLevel;
  readonly pressureRung?: VideoRungId;
  readonly online?: boolean;
  readonly roomWidthPx?: number;
  readonly roomHeightPx?: number;
  readonly gutterPx?: number;
  readonly prefersReducedMotion?: boolean;
  readonly preflightInput: GuestVideoPreflightInput | null;
  readonly keeperSegments?: readonly VideoSegmentReclaimInput[];
  readonly localParticipantId?: string;
  readonly audioPriorityOnlyOverride?: boolean;
  readonly cameraPermissionState?: "granted" | "denied" | "prompt";
  readonly unsupportedCodec?: boolean;
  readonly storageKeyScope?: string;
};

export type RecordPreflightWarning = {
  readonly code:
    | GuestPreflightWarningCode
    | "camera_permission_denied"
    | "unsupported_codec";
  readonly message: string;
};

export type RecordLiveVideoModel = {
  readonly visible: boolean;
  readonly error: string | null;
  readonly localMode: LocalLiveVideoMode;
  readonly audioOnlyLocked: boolean;
  readonly audioPriorityOnly: boolean;
  readonly roomPlan: LiveVideoRoomPlan | null;
  readonly tilePlan: RecordRoomTilePlan | null;
  readonly preflight: GuestVideoPreflightResult | null;
  readonly preflightWarnings: readonly RecordPreflightWarning[];
  readonly backlog: VideoBacklogSummary | null;
  readonly landedSegmentCount: number;
  readonly reclaimableSegmentCount: number;
  readonly setLocalMode: (mode: LocalLiveVideoMode) => void;
};

const STORAGE_PREFIX = "sharecut:record-live-video-mode:";
const DEFAULT_UPLINK_BPS = 2_500_000;
const DEFAULT_AUDIO_BPS = 64_000;
const DEFAULT_ROOM_WIDTH_PX = 960;
const DEFAULT_ROOM_HEIGHT_PX = 540;
const DEFAULT_GUTTER_PX = 12;
const EMPTY_SEGMENTS: readonly VideoSegmentReclaimInput[] = [];
function stripControlChars(value: string): string {
  let out = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    out += code < 32 || code === 127 ? " " : value.charAt(i);
  }
  return out;
}

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

function readStoredMode(storageKey: string): LocalLiveVideoMode | null {
  if (!storageKey) return null;
  const raw = readLocal(storageKey);
  if (raw === "audio_only" || raw === "camera_on") return raw;
  return null;
}

function persistMode(storageKey: string, mode: LocalLiveVideoMode): void {
  if (!storageKey) return;
  if (mode === "camera_on") {
    removeLocal(storageKey);
    return;
  }
  writeLocal(storageKey, mode);
}

/**
 * Normalizes display names cleanly so empty or control-only strings fall back
 * safely instead of failing `planLiveVideoRoom` / `planRecordRoomVideoTiles`.
 */
export function sanitizeParticipantDisplayName(
  displayName: string,
  isLocal?: boolean,
): string {
  const cleaned = stripControlChars(displayName).replace(/\s+/g, " ").trim();
  if (cleaned) return cleaned;
  return isLocal ? "Host" : "Guest";
}

function normalizeParticipants(
  participants: readonly LiveVideoParticipantInput[],
  localParticipantId: string | undefined,
  audioPriorityOnly: boolean,
): readonly LiveVideoParticipantInput[] {
  const normalized: LiveVideoParticipantInput[] = [];
  const seen = new Set<string>();
  for (let i = 0; i < participants.length; i += 1) {
    const entry = participants[i];
    if (!entry) continue;
    const id = entry.id.trim() || `participant-${String(i + 1)}`;
    if (seen.has(id)) continue;
    seen.add(id);
    const isTargetLocal =
      localParticipantId !== undefined
        ? id === localParticipantId
        : Boolean(entry.isLocal);
    const cameraEnabled =
      isTargetLocal && audioPriorityOnly ? false : entry.cameraEnabled;
    normalized.push({
      ...entry,
      id,
      displayName: sanitizeParticipantDisplayName(
        entry.displayName,
        isTargetLocal,
      ),
      cameraEnabled,
    });
  }
  return normalized;
}

function mapPreflightWarning(
  code:
    | GuestPreflightWarningCode
    | "camera_permission_denied"
    | "unsupported_codec",
): RecordPreflightWarning {
  switch (code) {
    case "camera_permission_denied":
      return {
        code,
        message:
          "Camera permission is blocked; audio recording continues unaffected.",
      };
    case "unsupported_codec":
      return {
        code,
        message:
          "Device video codec is unsupported; audio recording continues unaffected.",
      };
    case "low_storage":
      return {
        code,
        message:
          "Low device storage for local video; keeping 700 MiB reserved for audio.",
      };
    case "storage_not_persisted":
      return {
        code,
        message:
          "Browser storage is not yet persistent; keep this tab open until segments land.",
      };
    case "low_battery":
      return {
        code,
        message:
          "Battery is low; live video stepped down while audio recording continues unaffected.",
      };
    case "k3_reduced_recovery":
      return {
        code,
        message:
          "Reduced local video recovery on this browser; audio recording remains protected.",
      };
    case "k4_audio_only":
      return {
        code,
        message:
          "Device falls back to audio-only mode; full-quality audio recording stays active.",
      };
  }
}

type EvaluatedLiveVideoState = {
  readonly roomPlan: LiveVideoRoomPlan | null;
  readonly tilePlan: RecordRoomTilePlan | null;
  readonly preflight: GuestVideoPreflightResult | null;
  readonly backlog: VideoBacklogSummary | null;
  readonly error: string | null;
};

function evaluateRoomState(options: {
  readonly participants: readonly LiveVideoParticipantInput[];
  readonly availableUplinkBps: number;
  readonly audioBitrateBps: number;
  readonly keeperUploadReserveBps: number;
  readonly receiveOnlyPeers: number;
  readonly topology?: LiveVideoTopology;
  readonly pressureLevel?: ComputePressureLevel;
  readonly pressureRung?: VideoRungId;
  readonly online: boolean;
  readonly roomWidthPx: number;
  readonly roomHeightPx: number;
  readonly gutterPx: number;
  readonly prefersReducedMotion: boolean;
  readonly preflightInput: GuestVideoPreflightInput | null;
  readonly keeperSegments: readonly VideoSegmentReclaimInput[];
}): EvaluatedLiveVideoState {
  const errors: string[] = [];
  let roomPlan: LiveVideoRoomPlan | null = null;
  let tilePlan: RecordRoomTilePlan | null = null;
  try {
    roomPlan = planLiveVideoRoom({
      availableUplinkBps: options.availableUplinkBps,
      audioBitrateBps: options.audioBitrateBps,
      keeperUploadReserveBps: options.keeperUploadReserveBps,
      receiveOnlyPeers: options.receiveOnlyPeers,
      topology: options.topology,
      participants: options.participants,
      pressureLevel: options.pressureLevel,
      pressureRung: options.pressureRung,
      online: options.online,
      videoCapabilityEnabled: true,
    });
    tilePlan = planRecordRoomVideoTiles({
      participants: options.participants,
      roomWidthPx: options.roomWidthPx,
      roomHeightPx: options.roomHeightPx,
      gutterPx: options.gutterPx,
      prefersReducedMotion: options.prefersReducedMotion,
      roomLiveVideoEnabled: roomPlan.liveVideoEnabled,
      topology: options.topology,
      disableReason:
        roomPlan.disableReason && roomPlan.disableReason !== "ok"
          ? roomPlan.disableReason
          : undefined,
    });
  } catch (failure: unknown) {
    errors.push(
      errorMessage(failure, "Unable to evaluate live room video state."),
    );
  }

  let preflight: GuestVideoPreflightResult | null = null;
  if (options.preflightInput !== null) {
    try {
      preflight = evaluateGuestVideoPreflight(options.preflightInput);
    } catch (failure: unknown) {
      errors.push(
        errorMessage(failure, "Unable to evaluate guest video preflight."),
      );
    }
  }

  let backlog: VideoBacklogSummary | null = null;
  try {
    backlog = computeVideoBacklog(options.keeperSegments);
  } catch (failure: unknown) {
    errors.push(
      errorMessage(failure, "Unable to inspect local video backlog."),
    );
  }

  return {
    roomPlan,
    tilePlan,
    preflight,
    backlog,
    error: errors[0] ?? null,
  };
}

/**
 * `PODCAST_VIDEO`-gated Record Room Live Video hook (`VID-16` Slice 1):
 * enforces audio-only & capability sovereignty, plans up to 4 live `4:3`
 * `360p15` tiles with reduced-motion safety and audio-priority uplink reserve,
 * exposes non-blocking guest preflight warnings and device keeper backlog,
 * and persists the local audio-only toggle solely through `storage.ts`.
 */
export function useRecordLiveVideo(
  options: UseRecordLiveVideoOptions,
): RecordLiveVideoModel {
  const {
    videoEnabled,
    roomCapabilityVideo,
    participants,
    availableUplinkBps = DEFAULT_UPLINK_BPS,
    audioBitrateBps = DEFAULT_AUDIO_BPS,
    keeperUploadReserveBps = 0,
    receiveOnlyPeers = 0,
    topology,
    pressureLevel,
    pressureRung,
    online = true,
    roomWidthPx = DEFAULT_ROOM_WIDTH_PX,
    roomHeightPx = DEFAULT_ROOM_HEIGHT_PX,
    gutterPx = DEFAULT_GUTTER_PX,
    prefersReducedMotion = false,
    preflightInput,
    keeperSegments = EMPTY_SEGMENTS,
    localParticipantId,
    audioPriorityOnlyOverride,
    cameraPermissionState,
    unsupportedCodec = false,
    storageKeyScope = "",
  } = options;

  const scopeKey = storageKeyScope.trim();
  const storageKey = scopeKey ? `${STORAGE_PREFIX}${scopeKey}` : "";

  const [modeByScope, setModeByScope] = useState<
    Readonly<Record<string, LocalLiveVideoMode>>
  >({});

  const storedOrOverriddenMode =
    ownGet(modeByScope, scopeKey) ?? readStoredMode(storageKey);

  const audioOnlyLocked = audioPriorityOnlyOverride === true;
  const localMode: LocalLiveVideoMode = audioOnlyLocked
    ? "audio_only"
    : (storedOrOverriddenMode ?? "camera_on");
  const audioPriorityOnly = localMode === "audio_only";

  const setLocalMode = (mode: LocalLiveVideoMode) => {
    if (audioOnlyLocked) return;
    setModeByScope((prev) => ({ ...prev, [scopeKey]: mode }));
    persistMode(storageKey, mode);
  };

  const visible = videoEnabled && roomCapabilityVideo;
  if (!visible) {
    return {
      visible: false,
      error: null,
      localMode,
      audioOnlyLocked,
      audioPriorityOnly,
      roomPlan: null,
      tilePlan: null,
      preflight: null,
      preflightWarnings: [],
      backlog: null,
      landedSegmentCount: 0,
      reclaimableSegmentCount: 0,
      setLocalMode,
    };
  }

  const safeParticipants = normalizeParticipants(
    participants,
    localParticipantId,
    audioPriorityOnly,
  );
  const evaluated = evaluateRoomState({
    participants: safeParticipants,
    availableUplinkBps,
    audioBitrateBps,
    keeperUploadReserveBps,
    receiveOnlyPeers,
    topology,
    pressureLevel,
    pressureRung,
    online,
    roomWidthPx,
    roomHeightPx,
    gutterPx,
    prefersReducedMotion,
    preflightInput,
    keeperSegments,
  });

  const warningCodes = new Set<
    GuestPreflightWarningCode | "camera_permission_denied" | "unsupported_codec"
  >();
  if (cameraPermissionState === "denied") {
    warningCodes.add("camera_permission_denied");
  }
  if (unsupportedCodec) {
    warningCodes.add("unsupported_codec");
  }
  if (evaluated.preflight) {
    for (const code of evaluated.preflight.warnings) {
      warningCodes.add(code);
    }
  }
  const preflightWarnings = [...warningCodes].map(mapPreflightWarning);

  let landedSegmentCount = 0;
  for (const segment of keeperSegments) {
    if (segment.landed && !segment.reclaimed) landedSegmentCount += 1;
  }

  return {
    visible: true,
    error: evaluated.error,
    localMode,
    audioOnlyLocked,
    audioPriorityOnly,
    roomPlan: evaluated.roomPlan,
    tilePlan: evaluated.tilePlan,
    preflight: evaluated.preflight,
    preflightWarnings,
    backlog: evaluated.backlog,
    landedSegmentCount,
    reclaimableSegmentCount:
      evaluated.backlog?.reclaimableSegmentIndexes.length ?? 0,
    setLocalMode,
  };
}
