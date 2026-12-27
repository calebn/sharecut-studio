/**
 * Pure Live Record Video P2P Policy, `360p15` Paced Budget, 4:3 Room Tiles,
 * Reduced-Motion Policy & Guest Camera Preflight (`VID-16` #6043, `VID-13`
 * #6040, `spec-record Q7`). Zero DOM/window/storage calls.
 */

import type { LiveVideoSendCaps } from "../monitor/meshVideo.ts";
import {
  type ComputePressureLevel,
  PRESSURE_THRESHOLDS,
  rungOrderForTier,
} from "./pressureLadder.ts";
import {
  AUDIO_STORAGE_RESERVE_BYTES,
  type Measured4kProbe,
  selectInitialVideoRung,
  VIDEO_RUNG_SPECS,
  type VideoKeeperTier,
  type VideoRungId,
} from "./videoCapabilities.ts";
import {
  OFFLINE_UPLOAD_NOTICE,
  type UploadPriorityLane,
} from "./videoUploadPacer.ts";

export const MAX_LIVE_VIDEO_PARTICIPANTS = 4;
/**
 * Through the host's media server each camera goes up once and the server
 * forwards it, so every recorded person can send live video (#6557).
 */
export const MEDIA_SERVER_LIVE_VIDEO_PARTICIPANTS = 10;
/**
 * Through the media server each camera also sends a half-size layer at a
 * third of the full layer's rate (simulcast, `cameraLayers` in
 * `monitor/sfu.ts`), so the full layer gets 3/4 of the video budget.
 */
export const SFU_SMALL_LAYER_DIVISOR = 3;
export const LIVE_VIDEO_WIDTH = 640;
export const LIVE_VIDEO_HEIGHT = 360;
export const LIVE_VIDEO_FPS = 15;
export const LIVE_VIDEO_TARGET_BPS = 350_000;
export const LIVE_VIDEO_MAX_BPS = 500_000;
export const LIVE_VIDEO_MIN_BPS = 120_000;
export const AUDIO_PRIORITY_RESERVE_BPS = 192_000;

/** How the room's live media travels, fixed when the room opens (#6557). */
export type LiveVideoTopology = "mesh" | "sfu";

/** How many cameras the room sends live over `topology`. */
export function liveVideoParticipantCap(topology?: LiveVideoTopology): number {
  return topology === "sfu"
    ? MEDIA_SERVER_LIVE_VIDEO_PARTICIPANTS
    : MAX_LIVE_VIDEO_PARTICIPANTS;
}

const LANES: readonly UploadPriorityLane[] = ["heartbeat", "audio", "video"];
const STORAGE_SAFETY_FACTOR = 1.15;

export type LiveVideoParticipantInput = {
  readonly id: string;
  readonly displayName: string;
  readonly cameraEnabled: boolean;
  readonly videoConsentGranted: boolean;
  readonly speaking?: boolean;
  readonly isLocal?: boolean;
};

export type LiveVideoRoomInput = {
  readonly availableUplinkBps: number;
  readonly audioBitrateBps?: number;
  readonly keeperUploadReserveBps?: number;
  readonly participants: readonly LiveVideoParticipantInput[];
  readonly pressureLevel?: ComputePressureLevel;
  readonly pressureRung?: VideoRungId;
  readonly online?: boolean;
  readonly videoCapabilityEnabled?: boolean;
  /**
   * Peers that receive the camera but are not in `participants` (producers).
   * The mesh sends each camera to every other peer, so they share the budget.
   */
  readonly receiveOnlyPeers?: number;
  /**
   * `sfu`: each camera goes up once to the media server, whatever the room
   * size. Defaults to the mesh.
   */
  readonly topology?: LiveVideoTopology;
};

export type ParticipantAdmissionReason =
  | "ok"
  | "participant_cap_reached"
  | "video_consent_required"
  | "camera_disabled"
  | "insufficient_uplink_budget"
  | "pressure_audio_fallback"
  | "offline"
  | "capability_disabled";

export type ParticipantVideoAdmission = {
  readonly id: string;
  readonly videoAdmitted: boolean;
  readonly mode: "video" | "audio_only";
  readonly reason: ParticipantAdmissionReason;
};

export type LiveVideoRoomPlan = {
  readonly liveVideoEnabled: boolean;
  readonly audioProtected: true;
  readonly localKeeperProtected: true;
  readonly priorityOrder: readonly UploadPriorityLane[];
  readonly activeVideoParticipants: number;
  readonly cappedAudioOnlyExtras: number;
  readonly outboundStreams: number;
  readonly width: number;
  readonly height: number;
  readonly fps: number;
  readonly perPeerBitrateBps: number;
  readonly reservedAudioAndKeeperBps: number;
  readonly remainingVideoBudgetBps: number;
  readonly offlineNotice: string | null;
  readonly disableReason: ParticipantAdmissionReason | null;
  readonly admissions: readonly ParticipantVideoAdmission[];
};

const TIERS = ["K1", "K2", "K3", "K4"] as const;
const LEVELS = ["nominal", "fair", "serious", "critical"] as const;
const FORMS = ["desktop", "phone"] as const;

function oneOf<T extends string>(
  v: unknown,
  list: readonly T[],
  name: string,
): T {
  if (typeof v !== "string" || !list.includes(v as T)) {
    throw new RangeError(`${name} invalid`);
  }
  return v as T;
}

function reqNum(v: number, name: string, pos = false): number {
  if (!Number.isFinite(v) || (pos ? v <= 0 : v < 0)) {
    throw new RangeError(`${name} invalid`);
  }
  return v;
}

function reqText(v: string, name: string): string {
  const s = v.trim();
  if (!s) throw new RangeError(`${name} must be non-empty`);
  return s;
}

function validateParticipants(
  list: readonly LiveVideoParticipantInput[],
): readonly LiveVideoParticipantInput[] {
  const seen = new Set<string>();
  return list.map((p) => {
    const id = reqText(p.id, "participant.id");
    if (seen.has(id)) throw new RangeError(`duplicate participant ${id}`);
    seen.add(id);
    return { ...p, id, displayName: reqText(p.displayName, "displayName") };
  });
}

function resolvePressureCap(level: ComputePressureLevel): {
  readonly maxBps: number;
  readonly maxFps: number;
} {
  if (level === "critical") return { maxBps: 0, maxFps: 0 };
  if (level === "serious") return { maxBps: 200_000, maxFps: 10 };
  if (level === "fair") return { maxBps: 280_000, maxFps: 12 };
  return { maxBps: LIVE_VIDEO_MAX_BPS, maxFps: LIVE_VIDEO_FPS };
}

function classifyAdmissions(
  participants: readonly LiveVideoParticipantInput[],
  cap: number,
): {
  readonly slots: readonly ParticipantVideoAdmission[];
  readonly videoCount: number;
  readonly extraCount: number;
} {
  let videoCount = 0;
  let extraCount = 0;
  const slots: ParticipantVideoAdmission[] = participants.map((m) => {
    let reason: ParticipantAdmissionReason = "ok";
    if (!m.videoConsentGranted) reason = "video_consent_required";
    else if (!m.cameraEnabled) reason = "camera_disabled";
    else if (videoCount >= cap) {
      extraCount += 1;
      reason = "participant_cap_reached";
    } else {
      videoCount += 1;
    }
    const admitted = reason === "ok";
    return {
      id: m.id,
      videoAdmitted: admitted,
      mode: admitted ? "video" : "audio_only",
      reason,
    };
  });
  return { slots, videoCount, extraCount };
}

/**
 * Plans P2P `360p15` live room video strictly inside the paced uplink budget
 * after reserving `AUDIO_PRIORITY_RESERVE_BPS` for sovereign audio & keeper.
 */
export function planLiveVideoRoom(p: LiveVideoRoomInput): LiveVideoRoomPlan {
  const uplink = reqNum(p.availableUplinkBps, "availableUplinkBps");
  const audioBps = reqNum(p.audioBitrateBps ?? 64_000, "audioBitrateBps");
  const keeperBps = reqNum(p.keeperUploadReserveBps ?? 0, "keeperReserveBps");
  const participants = validateParticipants(p.participants);
  const reserved = Math.max(AUDIO_PRIORITY_RESERVE_BPS, audioBps + keeperBps);
  const videoBudget = Math.max(0, uplink - reserved);
  const online = p.online ?? true;
  const capOn = p.videoCapabilityEnabled ?? true;
  const level = oneOf(p.pressureLevel ?? "nominal", LEVELS, "pressureLevel");
  const rung =
    p.pressureRung !== undefined
      ? oneOf(p.pressureRung, rungOrderForTier("K2"), "pressureRung")
      : undefined;
  const pCap = resolvePressureCap(level);
  const { slots, videoCount, extraCount } = classifyAdmissions(
    participants,
    liveVideoParticipantCap(p.topology),
  );
  const receivers = reqNum(p.receiveOnlyPeers ?? 0, "receiveOnlyPeers");
  // In the mesh one copy of the camera goes to every other peer: people past
  // the camera cap and producers receive it too. The media server takes one
  // copy and forwards it.
  const peers = participants.length - 1 + Math.floor(receivers);
  const sfu = p.topology === "sfu";
  const streams = videoCount === 0 ? 0 : sfu ? 1 : Math.max(1, peers);
  const share = sfu
    ? SFU_SMALL_LAYER_DIVISOR / (SFU_SMALL_LAYER_DIVISOR + 1)
    : 1 / Math.max(1, streams);
  const rawPerPeer = streams > 0 ? Math.floor(videoBudget * share) : 0;

  let disableReason: ParticipantAdmissionReason | null = null;
  if (!capOn) disableReason = "capability_disabled";
  else if (!online) disableReason = "offline";
  else if (level === "critical" || rung === "audio-only") {
    disableReason = "pressure_audio_fallback";
  } else if (videoCount > 0 && rawPerPeer < LIVE_VIDEO_MIN_BPS) {
    disableReason = "insufficient_uplink_budget";
  }

  const liveOn = disableReason === null && videoCount > 0;
  const finalBps = liveOn ? Math.min(rawPerPeer, pCap.maxBps) : 0;
  const fps = !liveOn
    ? 0
    : finalBps < 220_000
      ? Math.min(pCap.maxFps, 10)
      : pCap.maxFps;
  const admissions = slots.map((s) => {
    const ready = s.videoAdmitted || s.reason === "participant_cap_reached";
    return disableReason !== null && ready
      ? {
          id: s.id,
          videoAdmitted: false,
          mode: "audio_only" as const,
          reason: disableReason,
        }
      : s;
  });

  return {
    liveVideoEnabled: liveOn,
    audioProtected: true,
    localKeeperProtected: true,
    priorityOrder: LANES,
    activeVideoParticipants: liveOn ? videoCount : 0,
    cappedAudioOnlyExtras: liveOn ? extraCount : 0,
    outboundStreams: liveOn ? streams : 0,
    width: liveOn ? LIVE_VIDEO_WIDTH : 0,
    height: liveOn ? LIVE_VIDEO_HEIGHT : 0,
    fps,
    perPeerBitrateBps: finalBps,
    reservedAudioAndKeeperBps: reserved,
    remainingVideoBudgetBps: videoBudget,
    offlineNotice: online ? null : OFFLINE_UPLOAD_NOTICE,
    disableReason,
    admissions,
  };
}

export type RecordRoomTilesInput = {
  readonly participants: readonly LiveVideoParticipantInput[];
  readonly roomWidthPx: number;
  readonly roomHeightPx: number;
  readonly gutterPx?: number;
  readonly prefersReducedMotion?: boolean;
  readonly roomLiveVideoEnabled?: boolean;
  readonly disableReason?: Exclude<ParticipantAdmissionReason, "ok">;
  readonly topology?: LiveVideoTopology;
};

export type RecordRoomVideoTile = {
  readonly id: string;
  readonly displayName: string;
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
  readonly aspectRatio: "4:3";
  readonly transmitVideo: true;
  readonly autoplayPulse: boolean;
  readonly animateSpeakingRing: boolean;
  readonly staticSpeakingBorder: boolean;
};

export type RecordRoomAudioTile = {
  readonly id: string;
  readonly displayName: string;
  readonly transmitVideo: false;
  readonly reason: Exclude<ParticipantAdmissionReason, "ok">;
  readonly autoplayPulse: false;
  readonly animateSpeakingRing: boolean;
  readonly staticSpeakingBorder: boolean;
};

export type RecordRoomTilePlan = {
  readonly videoTileCount: number;
  readonly audioOnlyCount: number;
  readonly videoTiles: readonly RecordRoomVideoTile[];
  readonly audioTiles: readonly RecordRoomAudioTile[];
};

/**
 * Columns for `count` camera tiles: one or two up to 4 (one for a pair on an
 * upright screen), then 3 from 5 and 4 from 10 cameras, like the room grid on
 * a wide screen; at most 2 on an upright screen.
 */
export function liveVideoTileColumns(count: number, upright: boolean): number {
  if (count <= 1 || (count === 2 && upright)) return 1;
  if (count <= 4 || upright) return 2;
  return count > 9 ? 4 : 3;
}

/**
 * Computes `4:3` tiles (`spec-record Q7`) for 1–10 consented participants plus
 * audio-only tiles, enforcing reduced-motion (`autoplayPulse: false`, no pulse).
 */
export function planRecordRoomVideoTiles(
  p: RecordRoomTilesInput,
): RecordRoomTilePlan {
  const roomW = reqNum(p.roomWidthPx, "roomWidthPx", true);
  const roomH = reqNum(p.roomHeightPx, "roomHeightPx", true);
  const gutter = reqNum(p.gutterPx ?? 12, "gutterPx");
  const reduced = Boolean(p.prefersReducedMotion);
  const liveOn = p.roomLiveVideoEnabled ?? true;
  const fallbackReason = p.disableReason ?? "insufficient_uplink_budget";
  const participants = validateParticipants(p.participants);
  const cap = liveVideoParticipantCap(p.topology);

  const videoEligible: LiveVideoParticipantInput[] = [];
  const audioTiles: RecordRoomAudioTile[] = [];
  for (const m of participants) {
    const speaking = Boolean(m.speaking);
    let audioReason: Exclude<ParticipantAdmissionReason, "ok"> | null = null;
    if (!m.videoConsentGranted) audioReason = "video_consent_required";
    else if (!m.cameraEnabled) audioReason = "camera_disabled";
    else if (!liveOn) audioReason = fallbackReason;
    else if (videoEligible.length >= cap) {
      audioReason = "participant_cap_reached";
    }
    if (audioReason !== null) {
      audioTiles.push({
        id: m.id,
        displayName: m.displayName,
        transmitVideo: false,
        reason: audioReason,
        autoplayPulse: false,
        animateSpeakingRing: !reduced && speaking,
        staticSpeakingBorder: speaking,
      });
    } else {
      videoEligible.push(m);
    }
  }

  const count = videoEligible.length;
  if (count === 0) {
    return {
      videoTileCount: 0,
      audioOnlyCount: audioTiles.length,
      videoTiles: [],
      audioTiles,
    };
  }
  const cols = liveVideoTileColumns(count, roomW < roomH);
  const rows = Math.ceil(count / cols);
  const cellW = Math.floor((roomW - gutter * (cols - 1)) / cols);
  const cellH = Math.floor((roomH - gutter * (rows - 1)) / rows);
  const unit = Math.min(Math.floor(cellW / 4), Math.floor(cellH / 3));
  if (unit < 1) throw new RangeError("room dimensions too small for 4:3 tile");
  const tw = unit * 4;
  const th = unit * 3;
  const originX = Math.floor((roomW - (cols * tw + (cols - 1) * gutter)) / 2);
  const originY = Math.floor((roomH - (rows * th + (rows - 1) * gutter)) / 2);
  const videoTiles: RecordRoomVideoTile[] = videoEligible.map((m, idx) => {
    const speaking = Boolean(m.speaking);
    return {
      id: m.id,
      displayName: m.displayName,
      x: originX + (idx % cols) * (tw + gutter),
      y: originY + Math.floor(idx / cols) * (th + gutter),
      width: tw,
      height: th,
      aspectRatio: "4:3",
      transmitVideo: true,
      autoplayPulse: !reduced,
      animateSpeakingRing: !reduced && speaking,
      staticSpeakingBorder: speaking,
    };
  });
  return {
    videoTileCount: videoTiles.length,
    audioOnlyCount: audioTiles.length,
    videoTiles,
    audioTiles,
  };
}

export type GuestPreflightWarningCode =
  | "low_storage"
  | "storage_not_persisted"
  | "low_battery"
  | "k3_reduced_recovery"
  | "k4_audio_only";

export type GuestVideoPreflightInput = {
  readonly tier: VideoKeeperTier;
  readonly camera: {
    readonly width: number;
    readonly height: number;
    readonly fps: number;
  };
  readonly durationMinutes: number;
  readonly availableStorageBytes: number | null;
  readonly audioReserveBytes?: number;
  readonly storagePersisted?: boolean;
  readonly batteryLevel?: number | null;
  readonly charging?: boolean | null;
  readonly pacedUplinkBps?: number | null;
  readonly deviceFormFactor?: "desktop" | "phone";
  readonly measured4kProbe?: Measured4kProbe | null;
};

export type GuestVideoPreflightResult = {
  readonly tier: VideoKeeperTier;
  readonly recommendedRung: VideoRungId;
  readonly recommendedMode: "video" | "audio_only_fallback";
  readonly projectedVideoBytes: number;
  readonly recommendedBytesNeeded: number;
  readonly maxVideoBytes: number | null;
  readonly audioReserveBytes: number;
  readonly audioReserveProtected: boolean;
  readonly reducedRecoveryBadge: boolean;
  readonly warnings: readonly GuestPreflightWarningCode[];
};

function calcNeedBytes(bps: number, durationMin: number): number {
  return Math.ceil((bps / 8) * durationMin * 60 * STORAGE_SAFETY_FACTOR);
}

function fitsCam(
  id: VideoRungId,
  cam: GuestVideoPreflightInput["camera"],
): boolean {
  if (id === "360p30" || id === "audio-only") return true;
  const s = VIDEO_RUNG_SPECS[id];
  return s.width <= cam.width && s.height <= cam.height && s.fps <= cam.fps;
}

function pickPreflightRung(
  p: GuestVideoPreflightInput,
  tier: VideoKeeperTier,
  durationMin: number,
  reserve: number,
  maxVideoBytes: number | null,
  lowBattery: boolean,
): { readonly rungId: VideoRungId; readonly steppedForStorage: boolean } {
  const form =
    p.deviceFormFactor !== undefined
      ? oneOf(p.deviceFormFactor, FORMS, "form")
      : "desktop";
  const init = selectInitialVideoRung({
    capabilities: {
      tier,
      badge: tier === "K3" ? "Reduced recovery" : null,
      lossWindowSec: tier === "K3" ? 10 : 2.5,
      fragmentSec: 2,
      segmentSec: 300,
      k4Reason: null,
      k4Message: null,
      mediaRecorderMimeType: tier === "K3" ? "video/mp4" : null,
      audioReserveBytes: reserve,
      maxVideoBytes,
      signals: {
        wakeLock: false,
        pressureObserver: false,
        backgroundFetch: false,
      },
    },
    deviceFormFactor: form,
    cameraMaxWidth: p.camera.width,
    cameraMaxHeight: p.camera.height,
    cameraMaxFps: p.camera.fps,
    measured4kProbe: p.measured4kProbe,
    pacedUplinkBps: p.pacedUplinkBps,
    expectedTakeMinutes: durationMin,
  });
  const order = rungOrderForTier(tier);
  const nextFit = (i: number): number => {
    let cur = i;
    while (
      cur < order.length - 1 &&
      !fitsCam(order[cur] ?? "audio-only", p.camera)
    )
      cur += 1;
    return cur;
  };
  let idx = nextFit(Math.max(0, order.indexOf(init.rung.id)));
  if (lowBattery && idx < order.length - 1) idx += 1;
  let steppedForStorage = false;
  while (idx < order.length - 1) {
    idx = nextFit(idx);
    const cid = order[idx] ?? "audio-only";
    if (cid === "audio-only") break;
    const need = calcNeedBytes(
      VIDEO_RUNG_SPECS[cid].targetBitrateBps,
      durationMin,
    );
    if (maxVideoBytes === null || need <= maxVideoBytes)
      return { rungId: cid, steppedForStorage };
    steppedForStorage = true;
    idx += 1;
  }
  return { rungId: "audio-only", steppedForStorage };
}

/**
 * Evaluates guest camera, storage, `700 MiB` audio reserve, and battery
 * preflight (`VID-16` #6043 / `VID-13` #6040).
 */
export function evaluateGuestVideoPreflight(
  p: GuestVideoPreflightInput,
): GuestVideoPreflightResult {
  const tier = oneOf(p.tier, TIERS, "tier");
  reqNum(p.camera.width, "camera.width", true);
  reqNum(p.camera.height, "camera.height", true);
  reqNum(p.camera.fps, "camera.fps", true);
  const durationMin = reqNum(p.durationMinutes, "durationMinutes", true);
  const resIn = p.audioReserveBytes ?? AUDIO_STORAGE_RESERVE_BYTES;
  const reserve = reqNum(resIn, "audioReserveBytes");
  if (p.pacedUplinkBps != null) reqNum(p.pacedUplinkBps, "pacedUplinkBps");
  const av = p.availableStorageBytes;
  const availTotal = av !== null ? reqNum(av, "availableStorageBytes") : null;
  const b = p.batteryLevel;
  const bat = b !== null && b !== undefined ? reqNum(b, "batteryLevel") : null;
  if (bat !== null && bat > 1)
    throw new RangeError("batteryLevel must be in [0, 1]");
  const maxVideoBytes =
    availTotal !== null ? Math.max(0, availTotal - reserve) : null;
  const lowBat =
    bat !== null &&
    p.charging !== true &&
    bat <= PRESSURE_THRESHOLDS.batteryLowRatio;
  const picked =
    tier === "K4"
      ? {
          rungId: "audio-only" as const,
          steppedForStorage: availTotal !== null && availTotal < reserve,
        }
      : availTotal !== null && availTotal <= reserve
        ? { rungId: "audio-only" as const, steppedForStorage: true }
        : pickPreflightRung(
            p,
            tier,
            durationMin,
            reserve,
            maxVideoBytes,
            lowBat,
          );
  const warnings: GuestPreflightWarningCode[] = [];
  if (p.storagePersisted !== true) warnings.push("storage_not_persisted");
  if (lowBat) warnings.push("low_battery");
  if (tier === "K3") warnings.push("k3_reduced_recovery");
  if (picked.steppedForStorage) warnings.push("low_storage");
  if (tier === "K4") warnings.push("k4_audio_only");
  const { rungId } = picked;
  const bps = VIDEO_RUNG_SPECS[rungId].targetBitrateBps;
  return {
    tier,
    recommendedRung: rungId,
    recommendedMode: rungId === "audio-only" ? "audio_only_fallback" : "video",
    projectedVideoBytes: Math.ceil((bps / 8) * durationMin * 60),
    recommendedBytesNeeded:
      rungId === "audio-only"
        ? reserve
        : calcNeedBytes(bps, durationMin) + reserve,
    maxVideoBytes,
    audioReserveBytes: reserve,
    audioReserveProtected: availTotal === null || availTotal >= reserve,
    reducedRecoveryBadge: tier === "K3",
    warnings,
  };
}

/**
 * What the local camera may send to each peer under `plan`, or `null` when it
 * sends nothing: live video off, no local participant, or the local person not
 * admitted (no consent, camera off, audio only, or past the room's camera cap).
 */
export function localLiveVideoSendCaps(
  plan: LiveVideoRoomPlan | null,
  localParticipantId: string | undefined,
): LiveVideoSendCaps | null {
  const id = localParticipantId?.trim();
  if (!plan?.liveVideoEnabled || !id) return null;
  const admitted = plan.admissions.some((a) => a.id === id && a.videoAdmitted);
  if (!admitted || plan.perPeerBitrateBps <= 0 || plan.fps <= 0) return null;
  return {
    maxBitrateBps: plan.perPeerBitrateBps,
    maxFramerate: plan.fps,
    maxHeight: plan.height,
  };
}
