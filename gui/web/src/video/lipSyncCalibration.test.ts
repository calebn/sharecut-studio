import { describe, expect, it } from "vitest";
import {
  audioClockToVideoTargetSec,
  calibrateFromFlashBeepSamples,
  clampLipOffsetMs,
  evaluateAVSyncError,
  MAX_LIP_OFFSET_MS,
  MIN_LIP_OFFSET_MS,
  snapToCameraPts,
} from "./lipSyncCalibration";

describe("lipSyncCalibration", () => {
  it("clamps lipOffsetMs cleanly to [-500, +500] and rejects non-finite values", () => {
    expect(clampLipOffsetMs(-0)).toBe(0);
    expect(clampLipOffsetMs(-800)).toBe(MIN_LIP_OFFSET_MS);
    expect(clampLipOffsetMs(800)).toBe(MAX_LIP_OFFSET_MS);
    expect(clampLipOffsetMs(42.5)).toBe(42.5);
    expect(() => clampLipOffsetMs(Number.NaN)).toThrow(RangeError);
    expect(() => clampLipOffsetMs(Number.POSITIVE_INFINITY)).toThrow(
      RangeError,
    );
  });

  it("maps audio clock to video target time and snaps to PTS at or before target", () => {
    expect(audioClockToVideoTargetSec(10.0, 120)).toBeCloseTo(10.12, 6);
    expect(audioClockToVideoTargetSec(10.0, -700)).toBeCloseTo(9.5, 6);

    const snapped = snapToCameraPts(1.05, 30, 5.0);
    // 1.05 * 30 = 31.5 -> largest frame at or before 1.05 is frame 31 (1.033333...)
    expect(snapped.frameIndex).toBe(31);
    expect(snapped.ptsSec).toBeCloseTo(31 / 30, 6);

    const clampedEnd = snapToCameraPts(12.0, 30, 2.0);
    expect(clampedEnd.frameIndex).toBe(60);
    expect(clampedEnd.ptsSec).toBeCloseTo(2.0, 6);
  });

  it("applies deadband hold, gentle rate nudge, and video-only hard seek without disturbing audio", () => {
    // Within ±0.5 frames at 30 fps (16.67 ms): hold at 1.0 rate.
    const hold = evaluateAVSyncError({
      targetVideoSec: 10.01,
      actualVideoSec: 10.0,
      fps: 30,
    });
    expect(hold.action).toBe("hold");
    expect(hold.playbackRate).toBe(1);
    expect(hold.seekToSec).toBeNull();
    expect(hold.audioClockTouched).toBe(false);

    // 1.5 frames behind (+50 ms at 30 fps): gentle positive rate nudge.
    const nudgeFast = evaluateAVSyncError({
      targetVideoSec: 10.05,
      actualVideoSec: 10.0,
      fps: 30,
    });
    expect(nudgeFast.action).toBe("nudge_rate");
    expect(nudgeFast.playbackRate).toBeGreaterThan(1);
    expect(nudgeFast.playbackRate).toBeLessThanOrEqual(1.03);
    expect(nudgeFast.seekToSec).toBeNull();
    expect(nudgeFast.audioClockTouched).toBe(false);

    // 1.5 frames ahead (-50 ms at 30 fps): gentle negative rate nudge.
    const nudgeSlow = evaluateAVSyncError({
      targetVideoSec: 10.0,
      actualVideoSec: 10.05,
      fps: 30,
    });
    expect(nudgeSlow.action).toBe("nudge_rate");
    expect(nudgeSlow.playbackRate).toBeLessThan(1);
    expect(nudgeSlow.playbackRate).toBeGreaterThanOrEqual(0.97);

    // > 3 frames out (250 ms at 30 fps): hard seek video only.
    const hardSeek = evaluateAVSyncError({
      targetVideoSec: 10.25,
      actualVideoSec: 10.0,
      fps: 30,
    });
    expect(hardSeek.action).toBe("hard_seek");
    expect(hardSeek.playbackRate).toBe(1);
    expect(hardSeek.seekToSec).toBeCloseTo(10.25, 6);
    expect(hardSeek.audioClockTouched).toBe(false);
  });

  it("calibrates robust median offset from flash/beep samples", () => {
    const res = calibrateFromFlashBeepSamples([85, 82, 420, 84, 83]);
    expect(res.sampleCount).toBe(5);
    expect(res.lipOffsetMs).toBe(84);
    expect(res.spreadMs).toBe(338);

    expect(calibrateFromFlashBeepSamples([Number.NaN])).toEqual({
      lipOffsetMs: 0,
      sampleCount: 0,
      spreadMs: 0,
    });
  });
});
