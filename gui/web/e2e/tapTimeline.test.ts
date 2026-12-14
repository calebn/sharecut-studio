import { describe, expect, it } from "vitest";
import { framesBetween } from "./tapTimeline";
import type { ProbeTick } from "./transportProbe";

const FRAME = 2048;

function frame(mark: number): number[] {
  return new Array<number>(FRAME).fill(mark);
}

function playing(ctxFrame: number, position: number): ProbeTick {
  return { state: "playing", frame: position, rate: 1, ctxFrame };
}

function marks(frames: number[][]): number[] {
  return frames.map((f) => f[0]!);
}

describe("framesBetween", () => {
  it("places each frame by the audio clock, not by read order", () => {
    const tap = {
      frames: [frame(1), frame(2), frame(3)],
      ends: [52_048, 60_000, 70_000],
    };
    const ticks = [playing(50_000, 0)];
    expect(marks(framesBetween(tap, ticks, 0, 2048))).toEqual([1]);
    expect(marks(framesBetween(tap, ticks, 4000, 12_000))).toEqual([2]);
  });

  it("drops a frame that only partly lies in the window", () => {
    const tap = { frames: [frame(1)], ends: [10_000] };
    expect(framesBetween(tap, [playing(0, 0)], 8500, 20_000)).toEqual([]);
    expect(framesBetween(tap, [playing(0, 0)], 0, 9500)).toEqual([]);
  });

  it("drops frames read while the transport was not playing", () => {
    const tap = { frames: [frame(1)], ends: [10_000] };
    const ticks = [{ ...playing(0, 0), state: "priming" }];
    expect(framesBetween(tap, ticks, 0, 20_000)).toEqual([]);
  });

  it("drops a frame that straddles a seek", () => {
    const tap = { frames: [frame(1), frame(2)], ends: [10_000, 14_000] };
    const ticks = [playing(0, 0), playing(9000, 500_000)];
    expect(marks(framesBetween(tap, ticks, 0, 1_000_000))).toEqual([2]);
  });
});
