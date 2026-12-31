/**
 * What a struggling computer does to a camera's recording (`docs/recording-session.md`,
 * A computer that can't keep up). Pure rules: `pressureFeed.ts` says when, the recorder does it.
 *
 * - The picture goes down one size at a time. Only a computer that stays hopeless at
 *   the smallest one loses it.
 * - It never goes up again within a take.
 * - Free space is no signal here: no browser tells it. `audioReserve.ts` keeps
 *   room for audio.
 */

import {
  K2_RUNG_ORDER,
  K3_RUNG_ORDER,
  VIDEO_RUNG_SPECS,
  type VideoKeeperTier,
  type VideoRungId,
} from "./videoCapabilities";

export type ComputePressureLevel = "nominal" | "fair" | "serious" | "critical";

/** What the browser says now; null where it doesn't tell. */
export type PressureReading = {
  readonly computePressure: ComputePressureLevel | null;
  /** The share of the camera's pictures that the computer had no time for. */
  readonly lostFrameRatio: number | null;
  readonly batteryLevel: number | null;
  readonly batteryCharging: boolean | null;
};

export type PressureReason = "busy" | "battery";
export type PressureSeverity = "serious" | "critical";
/** "hopeless" is critical for so long that smaller pictures are no help. */
export type LastingPressure = PressureSeverity | "hopeless";

/** How far a take's video went down, and why it did last. */
export type VideoLoad = {
  readonly rung: VideoRungId;
  readonly reason: PressureReason;
};

export const PRESSURE_THRESHOLDS = {
  lostRatioSerious: 0.08,
  lostRatioCritical: 0.5,
  batteryLowRatio: 0.15,
  batteryCriticalRatio: 0.05,
} as const;

export function rungOrderForTier(
  tier: VideoKeeperTier,
): readonly VideoRungId[] {
  if (tier === "K3") return K3_RUNG_ORDER;
  if (tier === "K4") return ["audio-only"];
  return K2_RUNG_ORDER;
}

/**
 * The next rung whose picture is smaller than what a camera of *cameraLines* gives:
 * many cameras give less than the rung they are recorded at. Null: not known.
 */
export function lowerRung(
  tier: VideoKeeperTier,
  current: VideoRungId,
  cameraLines: number | null,
): VideoRungId {
  const order = rungOrderForTier(tier);
  const lower = order.slice(order.indexOf(current) + 1);
  return (
    lower.find(
      (rung) => VIDEO_RUNG_SPECS[rung].height < (cameraLines ?? Infinity),
    ) ?? "audio-only"
  );
}

function severity(
  value: number | null,
  serious: number,
  critical: number,
): PressureSeverity | null {
  if (value === null || value < serious) return null;
  return value < critical ? "serious" : "critical";
}

/** How bad the reading is, for each reason by itself. */
export function assessPressure(
  reading: PressureReading,
): Readonly<Record<PressureReason, PressureSeverity | null>> {
  const { computePressure: cpu, batteryLevel, batteryCharging } = reading;
  const limits = PRESSURE_THRESHOLDS;
  const lost = severity(
    reading.lostFrameRatio,
    limits.lostRatioSerious,
    limits.lostRatioCritical,
  );
  const drained =
    batteryLevel === null || batteryCharging !== false
      ? null
      : 1 - batteryLevel;
  return {
    busy:
      cpu === "critical" || lost === "critical"
        ? "critical"
        : cpu === "serious"
          ? "serious"
          : lost,
    battery: severity(
      drained,
      1 - limits.batteryLowRatio,
      1 - limits.batteryCriticalRatio,
    ),
  };
}

/** What the person reads of their recorded video. */
export function videoLoadLine({ rung, reason }: VideoLoad): string {
  if (rung === "audio-only") {
    const why =
      reason === "battery"
        ? "The battery is almost empty"
        : "This device is too busy to record video";
    return `${why}, so your video stopped. Your audio isn't affected. Video records again in the next take.`;
  }
  const why =
    reason === "battery" ? "The battery is low" : "This device is busy";
  return `${why}, so your video is now ${String(VIDEO_RUNG_SPECS[rung].height)}p. Your audio isn't affected.`;
}

/** What the person reads once their page shows and sends no live pictures any more. */
export function livePictureOffLine(reason: PressureReason): string {
  const why =
    reason === "battery" ? "the battery is low" : "this device is busy";
  return `Live pictures are off until this take ends, because ${why}. Your recording goes on.`;
}
