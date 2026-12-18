/**
 * Pure deterministic video segment rotation policy and crash-recovery boundary
 * state machine (`D-video-segment-landing`, VID-05 #6050, VID-13 #6040).
 *
 * Rules:
 * - Closed-GOP fMP4 fragments default to `2 s` (`VIDEO_SEGMENT_FRAGMENT_SEC`).
 * - Rotates cleanly to a new standalone playable segment every `300 s` (5 min),
 *   on any pressure-ladder rung step-down (`requiresNewSegment`), on `pause`, on
 *   `rejoin`, and before exceeding the `4 GiB` per-segment cap.
 * - Stops cleanly before exceeding the `2x` projected session quota.
 * - Produces monotonic `segmentIndex` values, `CameraMedia` handoff metadata,
 *   and flush-time crash-recovery boundary markers so interrupted takes never
 *   overwrite or corrupt prior segments.
 */

import type { PressureStepDecision } from "./pressureLadder";
import {
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_CAPTURE_SEGMENT_SEC,
  VIDEO_RUNG_SPECS,
  type VideoKeeperTier,
  type VideoRungId,
} from "./videoCapabilities";

export const VIDEO_SEGMENT_FRAGMENT_SEC = VIDEO_CAPTURE_FRAGMENT_SEC;
export const VIDEO_SEGMENT_MAX_DURATION_SEC = VIDEO_CAPTURE_SEGMENT_SEC;
export const VIDEO_SEGMENT_MAX_BYTES = 4 * 1024 * 1024 * 1024;
export const VIDEO_SESSION_QUOTA_MULTIPLIER = 2;

export type SegmentRotationReason =
  | "duration_cap"
  | "rung_change"
  | "pause"
  | "rejoin"
  | "size_cap"
  | "session_quota"
  | "stop"
  | "crash_recovery";

export type SegmentRejectionReason =
  | "paused"
  | "audio_only"
  | "session_quota"
  | "stopped"
  | "invalid_fragment"
  | "fragment_exceeds_segment_cap";

export type VideoSegmentHandoffMetadata = {
  readonly handoffKind: "CameraMedia";
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly segmentIndex: number;
  readonly tier: VideoKeeperTier;
  readonly rung: VideoRungId;
  readonly codec: string;
  readonly fragmentCount: number;
  readonly durationSec: number;
  readonly bytes: number;
  readonly startedAtMs: number;
  readonly endedAtMs: number;
  readonly standalonePlayable: boolean;
  readonly rotationReason: SegmentRotationReason;
};

export type OpenVideoSegmentState = {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly segmentIndex: number;
  readonly tier: VideoKeeperTier;
  readonly rung: VideoRungId;
  readonly codec: string;
  readonly hasInitSegment: boolean;
  readonly fragmentCount: number;
  readonly durationSec: number;
  readonly bytes: number;
  readonly startedAtMs: number;
  readonly lastFragmentAtMs: number;
  readonly closedGopValid: boolean;
};

export type CrashRecoveryBoundaryMarker = {
  readonly schemaVersion: 1;
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly tier: VideoKeeperTier;
  readonly segmentIndex: number;
  readonly nextSegmentIndex: number;
  readonly rung: VideoRungId;
  readonly codec: string;
  readonly durableBytes: number;
  readonly durableFragments: number;
  readonly durableDurationSec: number;
  readonly startedAtMs: number;
  readonly flushedAtMs: number;
  readonly hasInitSegment: boolean;
  readonly closedGopBoundary: true;
  readonly state: "open" | "sealed";
  readonly rotationReason: SegmentRotationReason | null;
};

export type VideoSegmentPolicyState = {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly tier: VideoKeeperTier;
  readonly currentRung: VideoRungId;
  readonly currentCodec: string | null;
  readonly nextSegmentIndex: number;
  readonly openSegment: OpenVideoSegmentState | null;
  readonly completedSegments: readonly VideoSegmentHandoffMetadata[];
  readonly totalRecordedBytes: number;
  readonly totalRecordedDurationSec: number;
  readonly paused: boolean;
  readonly stoppedReason: "audio_only" | "session_quota" | "stopped" | null;
  readonly maxSegmentDurationSec: number;
  readonly maxSegmentBytes: number;
  readonly sessionQuotaBytes: number | null;
  readonly lastCrashMarker: CrashRecoveryBoundaryMarker | null;
};

export type VideoSegmentPolicyConfig = {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly tier: VideoKeeperTier;
  readonly initialRung: VideoRungId;
  readonly codecOverride?: string | null;
  readonly startSegmentIndex?: number;
  readonly maxSegmentDurationSec?: number;
  readonly maxSegmentBytes?: number;
  readonly sessionQuotaBytes?: number | null;
};

export type VideoFragmentInput = {
  readonly bytes: number;
  readonly durationSec?: number;
  readonly isKeyframe: boolean;
  readonly closedGop?: boolean;
  readonly hasInitSegment?: boolean;
  readonly atMs: number;
};

export type SegmentPolicyTransition = {
  readonly state: VideoSegmentPolicyState;
  readonly rotated: boolean;
  readonly sealedSegment: VideoSegmentHandoffMetadata | null;
  readonly openedSegmentIndex: number | null;
  readonly accepted: boolean;
  readonly rejectedReason: SegmentRejectionReason | null;
  readonly crashMarker: CrashRecoveryBoundaryMarker | null;
};

export type CrashRecoveryResult = {
  readonly state: VideoSegmentPolicyState;
  readonly recoveredSegment: VideoSegmentHandoffMetadata | null;
};

export function resolveVideoCodecForRung(
  _tier: VideoKeeperTier,
  rung: VideoRungId,
  overrideCodec?: string | null,
): string | null {
  if (rung === "audio-only") return null;
  if (overrideCodec && overrideCodec.trim().length > 0) {
    return overrideCodec.trim();
  }
  return VIDEO_RUNG_SPECS[rung].codecString;
}

export function computeVideoSessionQuotaBytes(
  projectedSessionBytes: number,
  multiplier: number = VIDEO_SESSION_QUOTA_MULTIPLIER,
): number {
  if (!Number.isFinite(projectedSessionBytes) || projectedSessionBytes < 0) {
    throw new RangeError(
      `projectedSessionBytes must be >= 0 (got ${String(projectedSessionBytes)})`,
    );
  }
  if (!Number.isFinite(multiplier) || multiplier <= 0) {
    throw new RangeError(`multiplier must be > 0 (got ${String(multiplier)})`);
  }
  return Math.floor(projectedSessionBytes * multiplier);
}

export function createVideoSegmentPolicyState(
  config: VideoSegmentPolicyConfig,
): VideoSegmentPolicyState {
  const maxSegmentDurationSec =
    config.maxSegmentDurationSec !== undefined &&
    Number.isFinite(config.maxSegmentDurationSec) &&
    config.maxSegmentDurationSec > 0
      ? config.maxSegmentDurationSec
      : VIDEO_SEGMENT_MAX_DURATION_SEC;

  const maxSegmentBytes =
    config.maxSegmentBytes !== undefined &&
    Number.isFinite(config.maxSegmentBytes) &&
    config.maxSegmentBytes > 0
      ? Math.min(VIDEO_SEGMENT_MAX_BYTES, Math.floor(config.maxSegmentBytes))
      : VIDEO_SEGMENT_MAX_BYTES;

  const sessionQuotaBytes =
    config.sessionQuotaBytes !== undefined && config.sessionQuotaBytes !== null
      ? Math.max(0, Math.floor(config.sessionQuotaBytes))
      : null;

  const startSegmentIndex =
    config.startSegmentIndex !== undefined &&
    Number.isFinite(config.startSegmentIndex) &&
    config.startSegmentIndex >= 0
      ? Math.floor(config.startSegmentIndex)
      : 0;

  const currentCodec = resolveVideoCodecForRung(
    config.tier,
    config.initialRung,
    config.codecOverride,
  );
  const stoppedReason =
    config.initialRung === "audio-only" || currentCodec === null
      ? "audio_only"
      : null;

  return {
    cameraId: config.cameraId,
    takeIndex: config.takeIndex,
    tier: config.tier,
    currentRung: config.initialRung,
    currentCodec,
    nextSegmentIndex: startSegmentIndex,
    openSegment: null,
    completedSegments: [],
    totalRecordedBytes: 0,
    totalRecordedDurationSec: 0,
    paused: false,
    stoppedReason,
    maxSegmentDurationSec,
    maxSegmentBytes,
    sessionQuotaBytes,
    lastCrashMarker: null,
  };
}

function roundSec(sec: number): number {
  return Math.round(sec * 1_000_000) / 1_000_000;
}

function buildSealedHandoff(
  seg: OpenVideoSegmentState,
  endedAtMs: number,
  reason: SegmentRotationReason,
): VideoSegmentHandoffMetadata {
  return {
    handoffKind: "CameraMedia",
    cameraId: seg.cameraId,
    takeIndex: seg.takeIndex,
    segmentIndex: seg.segmentIndex,
    tier: seg.tier,
    rung: seg.rung,
    codec: seg.codec,
    fragmentCount: seg.fragmentCount,
    durationSec: seg.durationSec,
    bytes: seg.bytes,
    startedAtMs: seg.startedAtMs,
    endedAtMs: Math.max(seg.startedAtMs, endedAtMs),
    standalonePlayable:
      seg.hasInitSegment && seg.fragmentCount > 0 && seg.closedGopValid,
    rotationReason: reason,
  };
}

function buildMarker(
  seg: OpenVideoSegmentState,
  nextSegmentIndex: number,
  flushedAtMs: number,
  markerState: "open" | "sealed",
  rotationReason: SegmentRotationReason | null,
): CrashRecoveryBoundaryMarker {
  return {
    schemaVersion: 1,
    cameraId: seg.cameraId,
    takeIndex: seg.takeIndex,
    tier: seg.tier,
    segmentIndex: seg.segmentIndex,
    nextSegmentIndex,
    rung: seg.rung,
    codec: seg.codec,
    durableBytes: seg.bytes,
    durableFragments: seg.fragmentCount,
    durableDurationSec: seg.durationSec,
    startedAtMs: seg.startedAtMs,
    flushedAtMs: Math.max(seg.startedAtMs, flushedAtMs),
    hasInitSegment: seg.hasInitSegment,
    closedGopBoundary: true,
    state: markerState,
    rotationReason,
  };
}

function sealOpenSegment(
  state: VideoSegmentPolicyState,
  atMs: number,
  reason: SegmentRotationReason,
): {
  state: VideoSegmentPolicyState;
  sealedSegment: VideoSegmentHandoffMetadata | null;
  crashMarker: CrashRecoveryBoundaryMarker | null;
} {
  const open = state.openSegment;
  if (!open || open.fragmentCount === 0 || open.bytes === 0) {
    return {
      state: { ...state, openSegment: null },
      sealedSegment: null,
      crashMarker: state.lastCrashMarker,
    };
  }
  const sealed = buildSealedHandoff(open, atMs, reason);
  const marker = buildMarker(
    open,
    state.nextSegmentIndex,
    atMs,
    "sealed",
    reason,
  );
  return {
    state: {
      ...state,
      openSegment: null,
      completedSegments: [...state.completedSegments, sealed],
      lastCrashMarker: marker,
    },
    sealedSegment: sealed,
    crashMarker: marker,
  };
}

function noOpRejection(
  state: VideoSegmentPolicyState,
  reason: SegmentRejectionReason,
  sealedSegment: VideoSegmentHandoffMetadata | null = null,
): SegmentPolicyTransition {
  return {
    state,
    rotated: sealedSegment !== null,
    sealedSegment,
    openedSegmentIndex: null,
    accepted: false,
    rejectedReason: reason,
    crashMarker: state.lastCrashMarker,
  };
}

export function recordVideoFragment(
  state: VideoSegmentPolicyState,
  fragment: VideoFragmentInput,
): SegmentPolicyTransition {
  const durationSec = fragment.durationSec ?? VIDEO_SEGMENT_FRAGMENT_SEC;
  if (
    !Number.isFinite(fragment.bytes) ||
    fragment.bytes <= 0 ||
    !Number.isFinite(durationSec) ||
    durationSec <= 0 ||
    !Number.isFinite(fragment.atMs)
  ) {
    return noOpRejection(state, "invalid_fragment");
  }

  if (state.paused) return noOpRejection(state, "paused");
  if (
    state.stoppedReason === "audio_only" ||
    state.currentRung === "audio-only" ||
    state.currentCodec === null
  ) {
    return noOpRejection(state, "audio_only");
  }
  if (state.stoppedReason === "session_quota") {
    return noOpRejection(state, "session_quota");
  }
  if (state.stoppedReason === "stopped") {
    return noOpRejection(state, "stopped");
  }

  const fragmentBytes = Math.floor(fragment.bytes);
  if (fragmentBytes > state.maxSegmentBytes) {
    return noOpRejection(state, "fragment_exceeds_segment_cap");
  }

  if (
    state.sessionQuotaBytes !== null &&
    state.totalRecordedBytes + fragmentBytes > state.sessionQuotaBytes
  ) {
    const sealed = sealOpenSegment(state, fragment.atMs, "session_quota");
    const quotaStoppedState: VideoSegmentPolicyState = {
      ...sealed.state,
      stoppedReason: "session_quota",
    };
    return noOpRejection(
      quotaStoppedState,
      "session_quota",
      sealed.sealedSegment,
    );
  }

  let workingState = state;
  let sealedSegment: VideoSegmentHandoffMetadata | null = null;
  const currentOpen = workingState.openSegment;

  if (currentOpen && currentOpen.fragmentCount > 0) {
    const exceedsDuration =
      currentOpen.durationSec >= workingState.maxSegmentDurationSec ||
      currentOpen.durationSec + durationSec >
        workingState.maxSegmentDurationSec;
    const exceedsBytes =
      currentOpen.bytes + fragmentBytes > workingState.maxSegmentBytes;

    if (exceedsDuration || exceedsBytes) {
      const reason: SegmentRotationReason = exceedsDuration
        ? "duration_cap"
        : "size_cap";
      const sealed = sealOpenSegment(workingState, fragment.atMs, reason);
      workingState = sealed.state;
      sealedSegment = sealed.sealedSegment;
    }
  }

  let openedSegmentIndex: number | null = null;
  let open = workingState.openSegment;
  let nextSegmentIndex = workingState.nextSegmentIndex;

  if (!open) {
    openedSegmentIndex = nextSegmentIndex;
    nextSegmentIndex += 1;
    const hasInitSegment = fragment.hasInitSegment ?? true;
    const closedGopValid = (fragment.closedGop ?? true) && fragment.isKeyframe;
    open = {
      cameraId: workingState.cameraId,
      takeIndex: workingState.takeIndex,
      segmentIndex: openedSegmentIndex,
      tier: workingState.tier,
      rung: workingState.currentRung,
      codec: workingState.currentCodec ?? "avc1.640028",
      hasInitSegment,
      fragmentCount: 1,
      durationSec,
      bytes: fragmentBytes,
      startedAtMs: fragment.atMs,
      lastFragmentAtMs: fragment.atMs,
      closedGopValid,
    };
  } else {
    const closedGopValid = open.closedGopValid && (fragment.closedGop ?? true);
    open = {
      ...open,
      hasInitSegment: open.hasInitSegment && (fragment.hasInitSegment ?? true),
      fragmentCount: open.fragmentCount + 1,
      durationSec: roundSec(open.durationSec + durationSec),
      bytes: open.bytes + fragmentBytes,
      lastFragmentAtMs: fragment.atMs,
      closedGopValid,
    };
  }

  const marker = buildMarker(
    open,
    nextSegmentIndex,
    fragment.atMs,
    "open",
    null,
  );
  const nextState: VideoSegmentPolicyState = {
    ...workingState,
    nextSegmentIndex,
    openSegment: open,
    totalRecordedBytes: workingState.totalRecordedBytes + fragmentBytes,
    totalRecordedDurationSec: roundSec(
      workingState.totalRecordedDurationSec + durationSec,
    ),
    lastCrashMarker: marker,
  };

  return {
    state: nextState,
    rotated: sealedSegment !== null,
    sealedSegment,
    openedSegmentIndex,
    accepted: true,
    rejectedReason: null,
    crashMarker: marker,
  };
}

export function applyPressureToSegments(
  state: VideoSegmentPolicyState,
  decision: PressureStepDecision,
  atMs: number,
  codecOverride?: string | null,
): SegmentPolicyTransition {
  if (!decision.requiresNewSegment && decision.nextRung === state.currentRung) {
    return {
      state,
      rotated: false,
      sealedSegment: null,
      openedSegmentIndex: null,
      accepted: true,
      rejectedReason: null,
      crashMarker: state.lastCrashMarker,
    };
  }

  const sealed = sealOpenSegment(state, atMs, "rung_change");
  const nextCodec = resolveVideoCodecForRung(
    sealed.state.tier,
    decision.nextRung,
    codecOverride,
  );
  const nextStopped =
    decision.nextRung === "audio-only" || nextCodec === null
      ? "audio_only"
      : sealed.state.stoppedReason;

  const nextState: VideoSegmentPolicyState = {
    ...sealed.state,
    currentRung: decision.nextRung,
    currentCodec: nextCodec,
    stoppedReason: nextStopped,
  };

  return {
    state: nextState,
    rotated: sealed.sealedSegment !== null,
    sealedSegment: sealed.sealedSegment,
    openedSegmentIndex: null,
    accepted: true,
    rejectedReason: null,
    crashMarker: sealed.crashMarker,
  };
}

export function pauseVideoSegments(
  state: VideoSegmentPolicyState,
  atMs: number,
): SegmentPolicyTransition {
  const sealed = sealOpenSegment(state, atMs, "pause");
  const nextState: VideoSegmentPolicyState = {
    ...sealed.state,
    paused: true,
  };
  return {
    state: nextState,
    rotated: sealed.sealedSegment !== null,
    sealedSegment: sealed.sealedSegment,
    openedSegmentIndex: null,
    accepted: true,
    rejectedReason: null,
    crashMarker: sealed.crashMarker,
  };
}

export function resumeVideoSegments(
  state: VideoSegmentPolicyState,
): VideoSegmentPolicyState {
  if (!state.paused) return state;
  return { ...state, paused: false };
}

export function rejoinVideoSegments(
  state: VideoSegmentPolicyState,
  options: {
    readonly atMs: number;
    readonly takeIndex?: number;
    readonly rung?: VideoRungId;
    readonly codecOverride?: string | null;
  },
): SegmentPolicyTransition {
  const sealed = sealOpenSegment(state, options.atMs, "rejoin");
  const nextRung = options.rung ?? sealed.state.currentRung;
  const nextCodec = resolveVideoCodecForRung(
    sealed.state.tier,
    nextRung,
    options.codecOverride,
  );
  const nextStopped =
    nextRung === "audio-only" || nextCodec === null
      ? "audio_only"
      : sealed.state.stoppedReason === "session_quota"
        ? "session_quota"
        : null;

  const nextState: VideoSegmentPolicyState = {
    ...sealed.state,
    takeIndex: options.takeIndex ?? sealed.state.takeIndex,
    currentRung: nextRung,
    currentCodec: nextCodec,
    paused: false,
    stoppedReason: nextStopped,
  };

  return {
    state: nextState,
    rotated: sealed.sealedSegment !== null,
    sealedSegment: sealed.sealedSegment,
    openedSegmentIndex: null,
    accepted: true,
    rejectedReason: null,
    crashMarker: sealed.crashMarker,
  };
}

export function stopVideoSegments(
  state: VideoSegmentPolicyState,
  atMs: number,
  reason: "stop" | "crash_recovery" = "stop",
): SegmentPolicyTransition {
  const sealed = sealOpenSegment(state, atMs, reason);
  const nextState: VideoSegmentPolicyState = {
    ...sealed.state,
    paused: false,
    stoppedReason: sealed.state.stoppedReason ?? "stopped",
  };
  return {
    state: nextState,
    rotated: sealed.sealedSegment !== null,
    sealedSegment: sealed.sealedSegment,
    openedSegmentIndex: null,
    accepted: true,
    rejectedReason: null,
    crashMarker: sealed.crashMarker,
  };
}

export function recoverFromCrashMarker(
  marker: CrashRecoveryBoundaryMarker,
  overrides: {
    readonly takeIndex?: number;
    readonly initialRung?: VideoRungId;
    readonly codecOverride?: string | null;
    readonly maxSegmentDurationSec?: number;
    readonly maxSegmentBytes?: number;
    readonly sessionQuotaBytes?: number | null;
  } = {},
): CrashRecoveryResult {
  const recoveredSegment: VideoSegmentHandoffMetadata | null =
    marker.state === "open" &&
    marker.durableFragments > 0 &&
    marker.durableBytes > 0
      ? {
          handoffKind: "CameraMedia",
          cameraId: marker.cameraId,
          takeIndex: marker.takeIndex,
          segmentIndex: marker.segmentIndex,
          tier: marker.tier,
          rung: marker.rung,
          codec: marker.codec,
          fragmentCount: marker.durableFragments,
          durationSec: marker.durableDurationSec,
          bytes: marker.durableBytes,
          startedAtMs: marker.startedAtMs,
          endedAtMs: marker.flushedAtMs,
          standalonePlayable: marker.hasInitSegment && marker.closedGopBoundary,
          rotationReason: "crash_recovery",
        }
      : null;

  const safeNextSegmentIndex = Math.max(
    marker.nextSegmentIndex,
    marker.segmentIndex + 1,
  );
  const freshState = createVideoSegmentPolicyState({
    cameraId: marker.cameraId,
    takeIndex: overrides.takeIndex ?? marker.takeIndex,
    tier: marker.tier,
    initialRung: overrides.initialRung ?? marker.rung,
    codecOverride: overrides.codecOverride,
    startSegmentIndex: safeNextSegmentIndex,
    maxSegmentDurationSec: overrides.maxSegmentDurationSec,
    maxSegmentBytes: overrides.maxSegmentBytes,
    sessionQuotaBytes: overrides.sessionQuotaBytes,
  });

  const restoredState: VideoSegmentPolicyState = recoveredSegment
    ? {
        ...freshState,
        completedSegments: [recoveredSegment],
        totalRecordedBytes: recoveredSegment.bytes,
        totalRecordedDurationSec: recoveredSegment.durationSec,
      }
    : freshState;

  return {
    state: restoredState,
    recoveredSegment,
  };
}
