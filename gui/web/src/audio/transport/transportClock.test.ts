import { describe, expect, it } from "vitest";
import { TransportClockModel } from "./transportClock";
import type { CoreState, TickMsg } from "./transportProtocol";

const SR = 48000;

function tick(
  ackSeq: number,
  state: CoreState,
  frame: number,
  rate: number,
  ctxFrame: number,
): TickMsg {
  return {
    type: "tick",
    ackSeq,
    layoutSeq: 0,
    state,
    frame,
    rate,
    ctxFrame,
    peaks: new Float32Array(0),
  };
}

describe("TransportClockModel", () => {
  it("drops ticks older than the last command seq", () => {
    const c = new TransportClockModel(SR);
    c.noteCommand(3, "play");
    expect(c.accept(tick(2, "playing", 100, 1, 0))).toBe(false);
    expect(c.positionFrameAt(0)).toBe(0);
    expect(c.state).toBe("stopped");
    expect(c.accept(tick(3, "playing", 100, 1, 0))).toBe(true);
    expect(c.state).toBe("playing");
    expect(c.accept(tick(4, "playing", 228, 1, 128))).toBe(true);
    c.noteCommand(9, "rate", -1);
    expect(c.accept(tick(8, "playing", 999, 1, 256))).toBe(false);
    expect(c.positionFrameAt(128)).toBe(228);
  });

  it("extrapolates forward and reverse while playing and stopping", () => {
    const c = new TransportClockModel(SR);
    c.accept(tick(0, "playing", 1000, 2, 500));
    expect(c.positionFrameAt(600)).toBe(1200);
    c.accept(tick(0, "playing", 1000, -2, 500));
    expect(c.positionFrameAt(600)).toBe(800);
    c.accept(tick(0, "stopping", 1000, -0.5, 500));
    expect(c.positionFrameAt(700)).toBe(900);
    expect(c.rate).toBe(-0.5);
  });

  it("holds position while stopped, priming and parked", () => {
    const c = new TransportClockModel(SR);
    for (const state of ["stopped", "priming", "parked"] as const) {
      c.accept(tick(0, state, 5000, -4, 100));
      expect(c.positionFrameAt(10_000)).toBe(5000);
      expect(c.state).toBe(state);
    }
  });

  it("optimistic seek until the acking tick arrives", () => {
    const c = new TransportClockModel(SR);
    c.accept(tick(0, "playing", 1000, 1, 0));
    c.noteCommand(1, "seek", 7000);
    expect(c.positionFrameAt(500)).toBe(7000);
    expect(c.accept(tick(0, "playing", 1500, 1, 500))).toBe(false);
    expect(c.positionFrameAt(900)).toBe(7000);
    expect(c.accept(tick(1, "playing", 7128, 1, 628))).toBe(true);
    expect(c.positionFrameAt(700)).toBe(7200);
  });

  it("clamps to bounds", () => {
    const c = new TransportClockModel(SR);
    c.setBounds(0, 10_000);
    c.accept(tick(0, "playing", 9_900, 4, 0));
    expect(c.positionFrameAt(1000)).toBe(10_000);
    c.accept(tick(0, "playing", 100, -4, 0));
    expect(c.positionFrameAt(1000)).toBe(0);
    c.noteCommand(1, "seek", 50_000);
    expect(c.positionFrameAt(0)).toBe(10_000);
  });

  it("setBounds rejects non-finite or inverted bounds", () => {
    const c = new TransportClockModel(SR);
    c.setBounds(0, 10_000);
    c.accept(tick(0, "playing", 5000, 1, 0));
    expect(() => c.setBounds(0, Number.NaN)).toThrow(RangeError);
    expect(() => c.setBounds(Number.NEGATIVE_INFINITY, 10)).toThrow(RangeError);
    expect(() => c.setBounds(10, 2)).toThrow(RangeError);
    expect(c.positionFrameAt(1000)).toBe(6000);
    c.setBounds(5, 5);
    expect(c.positionFrameAt(1000)).toBe(5);
  });
});
