import { describe, expect, it } from "vitest";
import {
  createPressureLadderState,
  evaluatePressureStep,
  PRESSURE_THRESHOLDS,
  rungOrderForTier,
} from "./pressureLadder";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./videoCapabilities";

const COMFORTABLE_FREE_BYTES = 10 * 1024 * 1024 * 1024;

describe("pressureLadder", () => {
  it("clamps K3 ladder at 1080p30 and holds cleanly when all signals are nominal", () => {
    expect(rungOrderForTier("K3")).toEqual([
      "1080p30",
      "720p30",
      "360p30",
      "audio-only",
    ]);
    const init = createPressureLadderState("K3", "4k30");
    expect(init.currentRung).toBe("1080p30");

    const tick = evaluatePressureStep(
      init,
      {
        freeBytes: COMFORTABLE_FREE_BYTES,
        encodeQueueDepth: 2,
        droppedFrameRatio: 0.01,
        computePressure: "nominal",
        batteryLevel: 0.8,
        batteryCharging: false,
      },
      1_000,
    );
    expect(tick.changed).toBe(false);
    expect(tick.action).toBe("hold");
    expect(tick.nextRung).toBe("1080p30");
    expect(tick.requiresNewSegment).toBe(false);
    expect(tick.audioProtected).toBe(true);
  });

  it("immediately stops video regardless of cooldown when free storage crosses the 700 MB audio reserve", () => {
    let state = createPressureLadderState("K2", "4k30");
    // Step down once via moderate encode queue at t=10s
    const d1 = evaluatePressureStep(
      state,
      { freeBytes: COMFORTABLE_FREE_BYTES, encodeQueueDepth: 8 },
      10_000,
    );
    expect(d1.nextRung).toBe("1080p60");
    state = d1.state;

    // 1 ms later, storage drops to 700 MB reserve -> MUST stop video immediately!
    const d2 = evaluatePressureStep(
      state,
      { freeBytes: AUDIO_STORAGE_RESERVE_BYTES },
      10_001,
    );
    expect(d2.changed).toBe(true);
    expect(d2.action).toBe("stop_video");
    expect(d2.nextRung).toBe("audio-only");
    expect(d2.requiresNewSegment).toBe(true);
    expect(d2.reason).toBe("storage_reserve");
    expect(d2.visibleNotice).toContain("700 MB");
    expect(d2.audioProtected).toBe(true);
  });

  it("steps down proactively when remaining video storage headroom falls below 5 minutes", () => {
    const state = createPressureLadderState("K2", "4k30");
    // At 35 Mbps (~4.375 MB/s), 5 min = ~1.31 GB above reserve. Put 200 MB above reserve.
    const d = evaluatePressureStep(
      state,
      { freeBytes: AUDIO_STORAGE_RESERVE_BYTES + 200 * 1024 * 1024 },
      10_000,
    );
    expect(d.changed).toBe(true);
    expect(d.action).toBe("step_down");
    expect(d.nextRung).toBe("1080p60");
    expect(d.reason).toBe("storage_reserve");
    expect(d.visibleNotice).toContain("1080p60");
  });

  it("applies hysteresis cooldown to moderate signals and steps cleanly through every rung to audio-only", () => {
    let state = createPressureLadderState("K3", "1080p30");

    const step1 = evaluatePressureStep(
      state,
      { freeBytes: COMFORTABLE_FREE_BYTES, droppedFrameRatio: 0.1 },
      10_000,
    );
    expect(step1.changed).toBe(true);
    expect(step1.nextRung).toBe("720p30");
    expect(step1.requiresNewSegment).toBe(true);
    state = step1.state;

    // Within 10s cooldown -> moderate pressure holds rather than thrashing segments.
    const held = evaluatePressureStep(
      state,
      { freeBytes: COMFORTABLE_FREE_BYTES, droppedFrameRatio: 0.12 },
      10_000 + PRESSURE_THRESHOLDS.minStepIntervalMs - 1,
    );
    expect(held.changed).toBe(false);
    expect(held.action).toBe("hold");

    // After cooldown expires -> steps down to 360p30.
    const step2 = evaluatePressureStep(
      state,
      { freeBytes: COMFORTABLE_FREE_BYTES, computePressure: "serious" },
      10_000 + PRESSURE_THRESHOLDS.minStepIntervalMs,
    );
    expect(step2.changed).toBe(true);
    expect(step2.nextRung).toBe("360p30");
    state = step2.state;

    // Critical signal bypasses cooldown and turns video off to protect audio.
    const step3 = evaluatePressureStep(
      state,
      { freeBytes: COMFORTABLE_FREE_BYTES, encodeQueueDepth: 20 },
      10_000 + PRESSURE_THRESHOLDS.minStepIntervalMs + 500,
    );
    expect(step3.changed).toBe(true);
    expect(step3.action).toBe("stop_video");
    expect(step3.nextRung).toBe("audio-only");
    expect(step3.state.stepHistory).toHaveLength(3);

    // Subsequent ticks once audio-only stay idempotent and never step back up.
    const terminal = evaluatePressureStep(
      step3.state,
      { freeBytes: COMFORTABLE_FREE_BYTES, encodeQueueDepth: 0 },
      90_000,
    );
    expect(terminal.changed).toBe(false);
    expect(terminal.nextRung).toBe("audio-only");
  });

  it("steps down on low battery when unplugged, but ignores low battery while charging", () => {
    const init = createPressureLadderState("K2", "1080p30");

    const charging = evaluatePressureStep(
      init,
      {
        freeBytes: COMFORTABLE_FREE_BYTES,
        batteryLevel: 0.04,
        batteryCharging: true,
      },
      5_000,
    );
    expect(charging.changed).toBe(false);

    const unplugged = evaluatePressureStep(
      init,
      {
        freeBytes: COMFORTABLE_FREE_BYTES,
        batteryLevel: 0.12,
        batteryCharging: false,
      },
      5_000,
    );
    expect(unplugged.changed).toBe(true);
    expect(unplugged.nextRung).toBe("720p30");
    expect(unplugged.reason).toBe("battery_low");
  });
});
