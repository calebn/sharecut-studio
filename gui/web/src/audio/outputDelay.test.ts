import { describe, expect, it } from "vitest";
import { outputDelaySec } from "./outputDelay";

describe("outputDelaySec", () => {
  it.each([
    [{ baseLatency: 0.01, outputLatency: 0.2 }, 0.21],
    [{ baseLatency: 0.01 }, 0.01],
    [{ baseLatency: Number.NaN, outputLatency: -1 }, 0],
    [{ outputLatency: 30 }, 1],
    [null, 0],
  ])("adds up what the browser tells: %o", (timing, sec) => {
    expect(outputDelaySec(timing)).toBeCloseTo(sec, 9);
  });
});
