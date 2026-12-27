import { describe, expect, it } from "vitest";
import {
  createPressureLadderState,
  evaluatePressureStep,
  PRESSURE_THRESHOLDS,
  rungOrderForTier,
} from "./pressureLadder";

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

  it("applies hysteresis cooldown to moderate signals and steps cleanly through every rung to audio-only", () => {
    let state = createPressureLadderState("K3", "1080p30");

    const step1 = evaluatePressureStep(
      state,
      { droppedFrameRatio: 0.1 },
      10_000,
    );
    expect(step1.changed).toBe(true);
    expect(step1.nextRung).toBe("720p30");
    expect(step1.requiresNewSegment).toBe(true);
    state = step1.state;

    // Within 10s cooldown -> moderate pressure holds rather than thrashing segments.
    const held = evaluatePressureStep(
      state,
      { droppedFrameRatio: 0.12 },
      10_000 + PRESSURE_THRESHOLDS.minStepIntervalMs - 1,
    );
    expect(held.changed).toBe(false);
    expect(held.action).toBe("hold");

    // After cooldown expires -> steps down to 360p30.
    const step2 = evaluatePressureStep(
      state,
      { computePressure: "serious" },
      10_000 + PRESSURE_THRESHOLDS.minStepIntervalMs,
    );
    expect(step2.changed).toBe(true);
    expect(step2.nextRung).toBe("360p30");
    state = step2.state;

    // Critical signal bypasses cooldown and turns video off to protect audio.
    const step3 = evaluatePressureStep(
      state,
      { encodeQueueDepth: 20 },
      10_000 + PRESSURE_THRESHOLDS.minStepIntervalMs + 500,
    );
    expect(step3.changed).toBe(true);
    expect(step3.action).toBe("stop_video");
    expect(step3.nextRung).toBe("audio-only");
    expect(step3.state.stepHistory).toHaveLength(3);

    // Subsequent ticks once audio-only stay idempotent and never step back up.
    const terminal = evaluatePressureStep(
      step3.state,
      { encodeQueueDepth: 0 },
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
        batteryLevel: 0.04,
        batteryCharging: true,
      },
      5_000,
    );
    expect(charging.changed).toBe(false);

    const unplugged = evaluatePressureStep(
      init,
      {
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
