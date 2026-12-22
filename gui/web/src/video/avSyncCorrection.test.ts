import { describe, expect, it } from "vitest";
import { evaluateAVSyncError } from "./avSyncCorrection";

describe("evaluateAVSyncError", () => {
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
});
