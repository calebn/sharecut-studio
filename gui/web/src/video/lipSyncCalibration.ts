/**
 * Pure lip-sync calibration, audio-to-video presentation mapping, and deadband
 * compositor drift correction (`#6035` VID-08).
 *
 * The audio worklet clock owns timeline time; video presentation follows via
 * `lipOffsetMs` (`[-500, +500]` ms) and gently nudges rate or seeks video
 * without ever disturbing the audio clock.
 */

export const MIN_LIP_OFFSET_MS = -500;
export const MAX_LIP_OFFSET_MS = 500;
export const DEFAULT_IGNORE_ERROR_FRAMES = 0.5;
export const DEFAULT_NUDGE_ERROR_FRAMES = 3.0;
export const DEFAULT_MAX_RATE_NUDGE = 0.03;

function assertFinite(value: number, label: string): number {
  if (!Number.isFinite(value)) {
    throw new RangeError(`${label} must be finite (got ${String(value)})`);
  }
  return value;
}

export function clampLipOffsetMs(offsetMs: number): number {
  assertFinite(offsetMs, "lipOffsetMs");
  if (offsetMs === 0) return 0;
  return Math.min(MAX_LIP_OFFSET_MS, Math.max(MIN_LIP_OFFSET_MS, offsetMs));
}

export function audioClockToVideoTargetSec(
  audioSec: number,
  lipOffsetMs: number,
): number {
  assertFinite(audioSec, "audioSec");
  const clampedMs = clampLipOffsetMs(lipOffsetMs);
  return audioSec + clampedMs / 1000;
}

export type SnappedCameraPts = {
  readonly frameIndex: number;
  readonly ptsSec: number;
};

/**
 * Snap a mapped target time to the largest camera frame PTS at or before
 * `targetSec` (`D-video-sample-exact-cuts`).
 */
export function snapToCameraPts(
  targetSec: number,
  fps: number,
  durationSec?: number,
): SnappedCameraPts {
  assertFinite(targetSec, "targetSec");
  assertFinite(fps, "fps");
  if (fps <= 0) {
    throw new RangeError(`fps must be > 0 (got ${String(fps)})`);
  }
  let bounded = Math.max(0, targetSec);
  if (durationSec !== undefined) {
    assertFinite(durationSec, "durationSec");
    bounded = Math.min(bounded, Math.max(0, durationSec));
  }
  const frameIndex = Math.max(0, Math.floor(bounded * fps + 1e-9));
  return {
    frameIndex,
    ptsSec: frameIndex / fps,
  };
}

export type AVSyncAction = "hold" | "nudge_rate" | "hard_seek";

export type AVSyncErrorInput = {
  readonly targetVideoSec: number;
  readonly actualVideoSec: number;
  readonly fps: number;
  readonly ignoreFrames?: number;
  readonly nudgeFrames?: number;
  readonly maxRateNudge?: number;
};

export type AVSyncCorrection = {
  readonly action: AVSyncAction;
  readonly playbackRate: number;
  readonly seekToSec: number | null;
  readonly errorSec: number;
  readonly errorFrames: number;
  readonly audioClockTouched: false;
};

export function evaluateAVSyncError(input: AVSyncErrorInput): AVSyncCorrection {
  const target = assertFinite(input.targetVideoSec, "targetVideoSec");
  const actual = assertFinite(input.actualVideoSec, "actualVideoSec");
  const fps = assertFinite(input.fps, "fps");
  if (fps <= 0) {
    throw new RangeError(`fps must be > 0 (got ${String(fps)})`);
  }

  const ignoreFrames = assertFinite(
    input.ignoreFrames ?? DEFAULT_IGNORE_ERROR_FRAMES,
    "ignoreFrames",
  );
  const nudgeFrames = assertFinite(
    input.nudgeFrames ?? DEFAULT_NUDGE_ERROR_FRAMES,
    "nudgeFrames",
  );
  const maxRateNudge = assertFinite(
    input.maxRateNudge ?? DEFAULT_MAX_RATE_NUDGE,
    "maxRateNudge",
  );
  if (ignoreFrames < 0 || nudgeFrames < ignoreFrames || maxRateNudge <= 0) {
    throw new RangeError("invalid AV sync deadband thresholds");
  }

  const errorSec = target - actual;
  const errorFrames = errorSec * fps;
  const absFrames = Math.abs(errorFrames);

  if (absFrames <= ignoreFrames) {
    return {
      action: "hold",
      playbackRate: 1,
      seekToSec: null,
      errorSec,
      errorFrames,
      audioClockTouched: false,
    };
  }

  if (absFrames <= nudgeFrames) {
    const ratio = nudgeFrames === 0 ? 0 : errorFrames / nudgeFrames;
    const delta = Math.max(
      -maxRateNudge,
      Math.min(maxRateNudge, ratio * maxRateNudge),
    );
    return {
      action: "nudge_rate",
      playbackRate: Number((1 + delta).toFixed(6)),
      seekToSec: null,
      errorSec,
      errorFrames,
      audioClockTouched: false,
    };
  }

  return {
    action: "hard_seek",
    playbackRate: 1,
    seekToSec: Math.max(0, target),
    errorSec,
    errorFrames,
    audioClockTouched: false,
  };
}

export type FlashBeepCalibrationResult = {
  readonly lipOffsetMs: number;
  readonly sampleCount: number;
  readonly spreadMs: number;
};

/**
 * Derive a robust clamped `lipOffsetMs` from measured flash-vs-beep offsets.
 */
export function calibrateFromFlashBeepSamples(
  samplesMs: readonly number[],
): FlashBeepCalibrationResult {
  const valid = samplesMs
    .filter((v) => Number.isFinite(v))
    .slice()
    .sort((a, b) => a - b);
  if (valid.length === 0) {
    return { lipOffsetMs: 0, sampleCount: 0, spreadMs: 0 };
  }
  const mid = Math.floor(valid.length / 2);
  const median =
    valid.length % 2 === 1
      ? (valid[mid] ?? 0)
      : ((valid[mid - 1] ?? 0) + (valid[mid] ?? 0)) / 2;
  const spreadMs = (valid[valid.length - 1] ?? 0) - (valid[0] ?? 0);
  return {
    lipOffsetMs: Math.round(clampLipOffsetMs(median) * 100) / 100,
    sampleCount: valid.length,
    spreadMs,
  };
}
