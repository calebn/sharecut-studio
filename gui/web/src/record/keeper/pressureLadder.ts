/**
 * Pure monotonic capture pressure ladder (`docs/video-editing.md` §6.1, Spikes S5/S8).
 *
 * Rules:
 * - Strict 700 MB audio storage reserve: if free space is at or below reserve,
 *   stop video immediately (`"audio-only"`) rather than risking audio capture.
 * - Step video quality down one rung at a time before stopping video.
 * - Never ping-pong upward mid-take; every step down forces a new playable
 *   segment boundary (`requiresNewSegment: true`) and carries a user-visible notice.
 */

import {
  AUDIO_STORAGE_RESERVE_BYTES,
  K2_RUNG_ORDER,
  K3_RUNG_ORDER,
  VIDEO_RUNG_SPECS,
  type VideoKeeperTier,
  type VideoRungId,
} from "./videoCapabilities";

export type PressureSignalKind =
  | "storage_reserve"
  | "encode_queue"
  | "dropped_frames"
  | "compute_pressure"
  | "battery_low";

export type ComputePressureLevel = "nominal" | "fair" | "serious" | "critical";

export type PressureTelemetry = {
  readonly freeBytes: number | null;
  readonly encodeQueueDepth?: number;
  readonly droppedFrameRatio?: number;
  readonly computePressure?: ComputePressureLevel | null;
  readonly batteryLevel?: number | null;
  readonly batteryCharging?: boolean | null;
};

export type PressureLadderState = {
  readonly tier: VideoKeeperTier;
  readonly currentRung: VideoRungId;
  readonly lastStepAtMs: number | null;
  readonly stepHistory: readonly {
    readonly atMs: number;
    readonly from: VideoRungId;
    readonly to: VideoRungId;
    readonly reason: PressureSignalKind;
    readonly notice: string;
  }[];
};

export type PressureStepDecision = {
  readonly state: PressureLadderState;
  readonly changed: boolean;
  readonly action: "hold" | "step_down" | "stop_video";
  readonly previousRung: VideoRungId;
  readonly nextRung: VideoRungId;
  readonly requiresNewSegment: boolean;
  readonly reason: PressureSignalKind | null;
  readonly visibleNotice: string | null;
  readonly audioProtected: true;
};

export const PRESSURE_THRESHOLDS = {
  minStepIntervalMs: 10_000,
  encodeQueueModerate: 5,
  encodeQueueCritical: 16,
  droppedRatioModerate: 0.08,
  droppedRatioCritical: 0.25,
  batteryLowRatio: 0.15,
  batteryCriticalRatio: 0.05,
  /** Step down before hitting the 700 MB floor when < 5 min of video headroom remains. */
  minVideoHeadroomSec: 5 * 60,
} as const;

export function rungOrderForTier(
  tier: VideoKeeperTier,
): readonly VideoRungId[] {
  if (tier === "K3") return K3_RUNG_ORDER;
  if (tier === "K4") return ["audio-only"];
  return K2_RUNG_ORDER;
}

export function createPressureLadderState(
  tier: VideoKeeperTier,
  initialRung: VideoRungId,
): PressureLadderState {
  const order = rungOrderForTier(tier);
  const clamped = order.includes(initialRung)
    ? initialRung
    : (order[0] ?? "audio-only");
  return {
    tier,
    currentRung: clamped,
    lastStepAtMs: null,
    stepHistory: [],
  };
}

function nextLowerRung(
  tier: VideoKeeperTier,
  current: VideoRungId,
): VideoRungId {
  const order = rungOrderForTier(tier);
  const idx = order.indexOf(current);
  if (idx === -1 || idx >= order.length - 1) {
    return "audio-only";
  }
  return order[idx + 1] ?? "audio-only";
}

function formatStepNotice(
  fromRung: VideoRungId,
  toRung: VideoRungId,
  reason: PressureSignalKind,
): string {
  const fromLabel = VIDEO_RUNG_SPECS[fromRung].label;
  const toLabel = VIDEO_RUNG_SPECS[toRung].label;
  if (toRung === "audio-only") {
    switch (reason) {
      case "storage_reserve":
        return "Stopped video to protect your audio recording — less than 700 MB of storage left.";
      case "battery_low":
        return "Stopped video to save battery and keep your audio recording running.";
      case "encode_queue":
      case "dropped_frames":
      case "compute_pressure":
        return "Stopped video to keep your audio recording steady under heavy device load.";
    }
  }
  switch (reason) {
    case "storage_reserve":
      return `Lowered video from ${fromLabel} to ${toLabel} to preserve audio storage space.`;
    case "battery_low":
      return `Lowered video from ${fromLabel} to ${toLabel} because battery is low.`;
    case "encode_queue":
      return `Lowered video from ${fromLabel} to ${toLabel} to clear the encoder backlog.`;
    case "dropped_frames":
      return `Lowered video from ${fromLabel} to ${toLabel} because frames were dropping.`;
    case "compute_pressure":
      return `Lowered video from ${fromLabel} to ${toLabel} because the device is under heavy CPU/thermal load.`;
  }
}

type SignalAssessment = {
  readonly severity: "none" | "moderate" | "critical" | "reserve_breach";
  readonly reason: PressureSignalKind | null;
};

function assessPressureSignals(
  currentRung: VideoRungId,
  t: PressureTelemetry,
): SignalAssessment {
  if (t.freeBytes !== null && t.freeBytes <= AUDIO_STORAGE_RESERVE_BYTES) {
    return { severity: "reserve_breach", reason: "storage_reserve" };
  }

  // Critical hardware/queue overload steps down without waiting on cooldown.
  if (t.computePressure === "critical") {
    return { severity: "critical", reason: "compute_pressure" };
  }
  if ((t.encodeQueueDepth ?? 0) >= PRESSURE_THRESHOLDS.encodeQueueCritical) {
    return { severity: "critical", reason: "encode_queue" };
  }
  if ((t.droppedFrameRatio ?? 0) >= PRESSURE_THRESHOLDS.droppedRatioCritical) {
    return { severity: "critical", reason: "dropped_frames" };
  }
  if (
    t.batteryLevel !== null &&
    t.batteryLevel !== undefined &&
    t.batteryCharging !== true &&
    t.batteryLevel <= PRESSURE_THRESHOLDS.batteryCriticalRatio
  ) {
    return { severity: "critical", reason: "battery_low" };
  }

  // Moderate signals (hysteresis-cooled to prevent thrashing).
  if (t.freeBytes !== null) {
    const headroomBytes = Math.max(
      0,
      t.freeBytes - AUDIO_STORAGE_RESERVE_BYTES,
    );
    const bytesPerSec = VIDEO_RUNG_SPECS[currentRung].targetBitrateBps / 8;
    if (
      bytesPerSec > 0 &&
      headroomBytes < bytesPerSec * PRESSURE_THRESHOLDS.minVideoHeadroomSec
    ) {
      return { severity: "moderate", reason: "storage_reserve" };
    }
  }
  if (t.computePressure === "serious") {
    return { severity: "moderate", reason: "compute_pressure" };
  }
  if ((t.encodeQueueDepth ?? 0) > PRESSURE_THRESHOLDS.encodeQueueModerate) {
    return { severity: "moderate", reason: "encode_queue" };
  }
  if ((t.droppedFrameRatio ?? 0) >= PRESSURE_THRESHOLDS.droppedRatioModerate) {
    return { severity: "moderate", reason: "dropped_frames" };
  }
  if (
    t.batteryLevel !== null &&
    t.batteryLevel !== undefined &&
    t.batteryCharging !== true &&
    t.batteryLevel <= PRESSURE_THRESHOLDS.batteryLowRatio
  ) {
    return { severity: "moderate", reason: "battery_low" };
  }

  return { severity: "none", reason: null };
}

/**
 * Evaluate one pressure tick against `state`.
 *
 * Pure and monotonic: never increases quality mid-take, protects audio at the
 * 700 MB reserve unconditionally, and always returns a visible reason when a
 * step occurs.
 */
export function evaluatePressureStep(
  state: PressureLadderState,
  telemetry: PressureTelemetry,
  nowMs: number,
): PressureStepDecision {
  if (state.currentRung === "audio-only") {
    return {
      state,
      changed: false,
      action: "hold",
      previousRung: "audio-only",
      nextRung: "audio-only",
      requiresNewSegment: false,
      reason: null,
      visibleNotice: null,
      audioProtected: true,
    };
  }

  const assessment = assessPressureSignals(state.currentRung, telemetry);
  if (assessment.severity === "none" || assessment.reason === null) {
    return {
      state,
      changed: false,
      action: "hold",
      previousRung: state.currentRung,
      nextRung: state.currentRung,
      requiresNewSegment: false,
      reason: null,
      visibleNotice: null,
      audioProtected: true,
    };
  }

  // Reserve breach immediately stops video regardless of cooldown or intermediate rungs.
  if (assessment.severity === "reserve_breach") {
    const notice = formatStepNotice(
      state.currentRung,
      "audio-only",
      "storage_reserve",
    );
    const nextState: PressureLadderState = {
      ...state,
      currentRung: "audio-only",
      lastStepAtMs: nowMs,
      stepHistory: [
        ...state.stepHistory,
        {
          atMs: nowMs,
          from: state.currentRung,
          to: "audio-only",
          reason: "storage_reserve",
          notice,
        },
      ],
    };
    return {
      state: nextState,
      changed: true,
      action: "stop_video",
      previousRung: state.currentRung,
      nextRung: "audio-only",
      requiresNewSegment: true,
      reason: "storage_reserve",
      visibleNotice: notice,
      audioProtected: true,
    };
  }

  const cooledDown =
    state.lastStepAtMs === null ||
    nowMs - state.lastStepAtMs >= PRESSURE_THRESHOLDS.minStepIntervalMs;

  if (assessment.severity === "moderate" && !cooledDown) {
    return {
      state,
      changed: false,
      action: "hold",
      previousRung: state.currentRung,
      nextRung: state.currentRung,
      requiresNewSegment: false,
      reason: null,
      visibleNotice: null,
      audioProtected: true,
    };
  }

  const nextRung = nextLowerRung(state.tier, state.currentRung);
  const action = nextRung === "audio-only" ? "stop_video" : "step_down";
  const notice = formatStepNotice(
    state.currentRung,
    nextRung,
    assessment.reason,
  );
  const nextState: PressureLadderState = {
    ...state,
    currentRung: nextRung,
    lastStepAtMs: nowMs,
    stepHistory: [
      ...state.stepHistory,
      {
        atMs: nowMs,
        from: state.currentRung,
        to: nextRung,
        reason: assessment.reason,
        notice,
      },
    ],
  };

  return {
    state: nextState,
    changed: true,
    action,
    previousRung: state.currentRung,
    nextRung,
    requiresNewSegment: true,
    reason: assessment.reason,
    visibleNotice: notice,
    audioProtected: true,
  };
}
