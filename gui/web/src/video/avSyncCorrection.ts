/**
 * Deadband drift correction for camera video (`#6035` VID-08): the audio clock
 * owns the time, and the picture follows with gentle rate nudges or a seek.
 */

export const DEFAULT_IGNORE_ERROR_FRAMES = 0.5;
export const DEFAULT_NUDGE_ERROR_FRAMES = 3.0;
export const DEFAULT_MAX_RATE_NUDGE = 0.03;

function assertFinite(value: number, label: string): number {
  if (!Number.isFinite(value)) {
    throw new RangeError(`${label} must be finite (got ${String(value)})`);
  }
  return value;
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
