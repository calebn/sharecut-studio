import { runInNewContext } from "node:vm";
import { describe, expect, it, type Mock, vi } from "vitest";
import { TransportClockModel } from "./transportClock";
import {
  CORE_DEFAULTS,
  MAX_ABS_RATE,
  SignedRateCore,
} from "./transportProcessor.js";
import processorSource from "./transportProcessor.js?raw";
import type { TickMsg } from "./transportProtocol";
import * as protocol from "./transportProtocol";

const SR = 48000;
const Q = 128;

interface FakePort {
  onmessage: ((e: { data: unknown }) => void) | null;
  postMessage: Mock;
  close: Mock;
}

interface Processor {
  port: FakePort;
  process(inputs: Float32Array[][], outputs: Float32Array[][]): boolean;
}

type Posted = Record<string, unknown> & { type: string };

function boot(processorOptions: Record<string, unknown> = {}) {
  let Ctor: (new (opts: unknown) => Processor) | null = null;
  const names: string[] = [];
  class AudioWorkletProcessor {
    port: FakePort = { onmessage: null, postMessage: vi.fn(), close: vi.fn() };
  }
  const sandbox: Record<string, unknown> = {
    AudioWorkletProcessor,
    sampleRate: SR,
    currentFrame: 0,
    registerProcessor: (
      name: string,
      ctor: new (opts: unknown) => Processor,
    ) => {
      names.push(name);
      Ctor = ctor;
    },
  };
  runInNewContext(processorSource.replace(/^export\s+/gm, ""), sandbox);
  if (!Ctor) throw new Error("processor not registered");
  const proc = new (Ctor as new (opts: unknown) => Processor)({
    processorOptions,
  });
  const outL = new Float32Array(Q);
  const outR = new Float32Array(Q);
  const send = (data: unknown) => proc.port.onmessage?.({ data });
  const step = () => {
    const keep = proc.process([], [[outL, outR]]);
    sandbox.currentFrame = (sandbox.currentFrame as number) + Q;
    return keep;
  };
  const posted = () =>
    proc.port.postMessage.mock.calls.map((c) => c[0] as Posted);
  const ofType = (type: string) => posted().filter((m) => m.type === type);
  return { proc, names, sandbox, outL, outR, send, step, posted, ofType };
}

function layoutMsg(seq: number, endFrame: number) {
  return {
    type: "layout",
    seq,
    layout: {
      tracks: [
        {
          id: "a",
          segments: [
            {
              id: 1,
              startFrame: 0,
              endFrame,
              channels: 1,
              env: new Float64Array(0),
            },
          ],
        },
      ],
    },
  };
}

function ramp(n: number): Float32Array {
  const a = new Float32Array(n);
  for (let i = 0; i < n; i++) a[i] = i / 16384;
  return a;
}

describe("transportProcessor worklet", () => {
  it("worklet constants equal transportProtocol constants", () => {
    expect(MAX_ABS_RATE).toBe(protocol.MAX_ABS_RATE);
    expect(CORE_DEFAULTS).toEqual({
      budgetBytes: protocol.DEFAULT_BUDGET_BYTES,
      aheadSec: protocol.AHEAD_SEC,
      behindSec: protocol.BEHIND_SEC,
      needGridSec: protocol.NEED_GRID_SEC,
      requestTtlSec: protocol.REQUEST_TTL_SEC,
      xfadeSec: protocol.XFADE_SEC,
      layoutXfadeSec: protocol.LAYOUT_XFADE_SEC,
      glideSec: protocol.GLIDE_SEC,
      declickFrames: protocol.DECLICK_FRAMES,
      tickQuanta: protocol.TICK_QUANTA,
      primeTimeoutSec: protocol.PRIME_TIMEOUT_SEC,
    });
    expect(Object.isFrozen(CORE_DEFAULTS)).toBe(true);
  });

  it("registers sharecut-transport", () => {
    const { names } = boot();
    expect(names).toEqual([protocol.TRANSPORT_PROCESSOR_NAME]);
    expect(names).toEqual(["sharecut-transport"]);
  });

  it("layout, load, seek, play then process renders the expected samples", () => {
    const h = boot();
    const src = ramp(4000);
    h.send(layoutMsg(1, 4000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [src.slice()] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 4000 });
    h.send({ type: "seek", seq: 4, frame: 100 });
    h.send({ type: "play", seq: 5 });
    const core = new SignedRateCore({ sampleRate: SR });
    core.setLayout(layoutMsg(1, 4000).layout as never);
    core.load({ segmentId: 1, startFrame: 0, channels: [src.slice()] });
    core.setBounds(0, 4000);
    core.seek(100);
    core.play();
    const refL = new Float32Array(Q);
    const refR = new Float32Array(Q);
    for (let q = 0; q < 3; q++) {
      expect(h.step()).toBe(true);
      core.render(refL, refR);
      expect(Array.from(h.outL)).toEqual(Array.from(refL));
      expect(Array.from(h.outR)).toEqual(Array.from(refR));
    }
    expect(h.outL[127]).toBe(src[100 + 3 * Q - 1]);
  });

  it("ticks every tickQuanta with correct ackSeq, frame and ctxFrame", () => {
    const h = boot({ tickQuanta: 4 });
    h.send(layoutMsg(1, 100000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [ramp(100000)] },
    });
    h.send({ type: "seek", seq: 3, frame: 100 });
    h.send({ type: "play", seq: 4 });
    for (let q = 0; q < 9; q++) h.step();
    const ticks = h.ofType("tick");
    expect(ticks.map((t) => t.ctxFrame)).toEqual([Q, 5 * Q, 9 * Q]);
    expect(ticks.map((t) => t.frame)).toEqual([
      100 + Q,
      100 + 5 * Q,
      100 + 9 * Q,
    ]);
    expect(ticks.every((t) => t.ackSeq === 4)).toBe(true);
    expect(ticks.every((t) => t.state === "playing" && t.rate === 1)).toBe(
      true,
    );
    expect(Object.prototype.toString.call(ticks[0]!.peaks)).toBe(
      "[object Float32Array]",
    );
    expect((ticks[0]!.peaks as Float32Array).length).toBe(4);
  });

  it("immediate tick on play, pause, seek, rate and edge; none while stopped", () => {
    const h = boot({ tickQuanta: 1000 });
    h.send(layoutMsg(1, 2000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [ramp(2000)] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 2000 });
    for (let q = 0; q < 10; q++) h.step();
    expect(h.ofType("tick")).toHaveLength(0);
    h.send({ type: "play", seq: 4 });
    h.step();
    h.step();
    expect(h.ofType("tick")).toHaveLength(1);
    h.send({ type: "seek", seq: 5, frame: 500 });
    h.step();
    expect(h.ofType("tick")).toHaveLength(2);
    h.send({ type: "rate", seq: 6, rate: 2 });
    h.step();
    expect(h.ofType("tick")).toHaveLength(3);
    for (let q = 0; q < 8; q++) h.step();
    const edges = h.ofType("edge");
    expect(edges).toEqual([
      { type: "edge", ackSeq: 6, side: "end", frame: 2000 },
    ]);
    const afterEdge = h.ofType("tick");
    expect(afterEdge).toHaveLength(4);
    expect(afterEdge[3]!.state).toBe("parked");
    h.send({ type: "seek", seq: 7, frame: 100 });
    h.send({ type: "rate", seq: 8, rate: 1 });
    h.send({ type: "play", seq: 9 });
    h.step();
    expect(h.ofType("tick")).toHaveLength(5);
    h.send({ type: "pause", seq: 10 });
    h.step();
    h.step();
    h.step();
    const ticks = h.ofType("tick");
    expect(ticks.length).toBeGreaterThanOrEqual(6);
    expect(ticks[ticks.length - 1]!.state).toBe("stopped");
    const settled = ticks.length;
    for (let q = 0; q < 20; q++) h.step();
    expect(h.ofType("tick")).toHaveLength(settled);
  });

  it("posts no ticks or needs while stopped across many quanta", () => {
    const h = boot({ tickQuanta: 2 });
    h.send(layoutMsg(1, 2000));
    h.send({ type: "bounds", seq: 2, startFrame: 0, endFrame: 2000 });
    h.step();
    const ticks = h.ofType("tick").length;
    const needs = h.ofType("need").length;
    for (let q = 0; q < 10; q++) h.step();
    expect(h.ofType("tick")).toHaveLength(ticks);
    expect(h.ofType("need")).toHaveLength(needs);
  });

  it("posts need after seek and suppresses repeats", () => {
    const h = boot();
    h.send(layoutMsg(1, SR * 600));
    expect(h.ofType("need")).toHaveLength(1);
    h.send({ type: "seek", seq: 2, frame: 1000 });
    const needs = h.ofType("need");
    expect(needs).toHaveLength(2);
    expect(needs[1]).toEqual({
      type: "need",
      ackSeq: 2,
      dir: 1,
      ranges: [{ segmentId: 1, lo: 12 * 10 * SR, hi: 13 * 10 * SR }],
    });
    h.send({ type: "seek", seq: 3, frame: 2000 });
    expect(h.ofType("need")).toHaveLength(2);
    h.send({ type: "rate", seq: 4, rate: -1 });
    expect(h.ofType("need")).toHaveLength(2);
    h.send({ type: "seek", seq: 5, frame: 400 * SR });
    expect(h.ofType("need")).toHaveLength(3);
    expect(h.ofType("need")[2]).toEqual({
      type: "need",
      ackSeq: 5,
      dir: -1,
      ranges: [
        { segmentId: 1, lo: 280 * SR, hi: 400 * SR + 3 },
        { segmentId: 1, lo: 400 * SR + 3, hi: 430 * SR },
      ],
    });
  });

  it("a partial load posts no need for the in-flight remainder", () => {
    const h = boot();
    h.send(layoutMsg(1, SR * 600));
    h.send({ type: "seek", seq: 2, frame: SR * 300 });
    expect(h.ofType("need")).toHaveLength(2);
    const channels = [new Float32Array(SR * 10)];
    const window = { segmentId: 1, startFrame: SR * 300, channels };
    h.send({ type: "load", seq: 3, window });
    h.step();
    expect(h.ofType("need")).toHaveLength(2);
  });

  function playingFar() {
    const h = boot({ tickQuanta: 1000 });
    h.send({ type: "bounds", seq: 1, startFrame: 0, endFrame: SR * 600 });
    h.send({ type: "seek", seq: 2, frame: 20_000_000 });
    h.send(layoutMsg(3, SR * 600));
    h.send({ type: "play", seq: 4, prime: false });
    for (let q = 0; q < 4; q++) h.step();
    const quanta = () => {
      const out: Posted[][] = [];
      for (let q = 0; q < 6; q++) {
        const n = h.posted().length;
        h.step();
        out.push(h.posted().slice(n));
      }
      return out;
    };
    return { h, quanta };
  }

  const firstAck = (quanta: Posted[][], seq: number) =>
    quanta.findIndex((ms) =>
      ms.some((m) => m.type === "tick" && (m.ackSeq as number) >= seq),
    );

  it("a coalesced seek is not acked until applied and the applying quantum ticks at the new target", () => {
    const target = 300_000;
    for (const lead of [
      { type: "rate", seq: 5, rate: -1 },
      { type: "seek", seq: 5, frame: 10_000_000 },
    ]) {
      const { h, quanta } = playingFar();
      h.send(lead);
      h.send({ type: "seek", seq: 6, frame: target });
      const qs = quanta();
      const at = firstAck(qs, 6);
      expect(at).toBe(1);
      const tick = qs[at]!.find((m) => m.type === "tick")!;
      expect(tick.ackSeq).toBe(6);
      const xfade = Math.round(CORE_DEFAULTS.xfadeSec * SR);
      expect(Math.abs((tick.frame as number) - target)).toBeLessThanOrEqual(
        xfade + Q,
      );
      const need = qs[at]!.find((m) => m.type === "need")!;
      const ranges = need.ranges as { lo: number; hi: number }[];
      expect(ranges.some((r) => r.lo <= target && target < r.hi)).toBe(true);
    }
  });

  it("a coalesced rate change ticks on the quantum it is applied with the new rate", () => {
    const { h, quanta } = playingFar();
    h.send({ type: "seek", seq: 5, frame: 10_000_000 });
    h.send({ type: "rate", seq: 6, rate: -2 });
    const qs = quanta();
    const at = firstAck(qs, 6);
    expect(at).toBe(1);
    const tick = qs[at]!.find((m) => m.type === "tick")!;
    expect(tick.ackSeq).toBe(6);
    expect(tick.rate).toBe(-2);
  });

  it("a command sent while a coalesced seek is pending does not move the ack hold", () => {
    const { h } = playingFar();
    h.send({ type: "seek", seq: 5, frame: 30000 });
    h.send({ type: "seek", seq: 6, frame: 60000 });
    h.send({ type: "gains", seq: 7, gains: [1], master: 1 });
    for (let q = 0; q < 3; q++) h.step();
    const late = h.ofType("tick").filter((t) => (t.ackSeq as number) >= 6);
    expect(late.length).toBeGreaterThan(0);
    for (const t of late)
      expect(t.frame as number).toBeGreaterThanOrEqual(60000);
  });

  it("a rate change outside a fade ticks at once with its seq", () => {
    const { h } = playingFar();
    h.step();
    const before = h.ofType("tick").length;
    h.send({ type: "rate", seq: 5, rate: 2 });
    h.step();
    const ticks = h.ofType("tick").slice(before);
    expect(ticks.map((t) => [t.ackSeq, t.rate])).toEqual([[5, 2]]);
  });

  it("a layout whose env holds NaN or descending frames is rejected without fault", () => {
    const h = boot({ tickQuanta: 1000 });
    const src = ramp(4000);
    h.send(layoutMsg(1, 4000));
    const window = { segmentId: 1, startFrame: 0, channels: [src.slice()] };
    h.send({ type: "load", seq: 2, window });
    h.send({ type: "play", seq: 3, prime: false });
    const bad = [
      [0, Number.NaN, 100, 1],
      [100, 1, 0, 0.5],
      [0, 1, 100, Number.POSITIVE_INFINITY],
    ];
    bad.forEach((env, i) => {
      const m = layoutMsg(4 + i, 4000);
      m.layout.tracks[0]!.segments[0]!.env = Float64Array.from(env);
      expect(() => h.send(m)).not.toThrow();
    });
    const core = new SignedRateCore({ sampleRate: SR });
    core.setLayout(layoutMsg(1, 4000).layout as never);
    core.load({ segmentId: 1, startFrame: 0, channels: [src.slice()] });
    core.play({ prime: false });
    const refL = new Float32Array(Q);
    core.render(refL, new Float32Array(Q));
    h.step();
    expect(h.ofType("fault")).toEqual([]);
    expect(Array.from(h.outL)).toEqual(Array.from(refL));
    expect(h.ofType("tick").map((t) => t.ackSeq)).toEqual([3]);
  });

  it("posts starved and edge from the render report", () => {
    const h = boot();
    h.send(layoutMsg(1, 1000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [ramp(500)] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 1000 });
    h.send({ type: "seek", seq: 4, frame: 400 });
    h.send({ type: "play", seq: 5, prime: false });
    for (let q = 0; q < 6; q++) h.step();
    expect(h.ofType("starved")).toEqual([
      { type: "starved", ackSeq: 5, trackIndex: 0, trackId: "a", frame: 500 },
    ]);
    expect(h.ofType("edge")).toEqual([
      { type: "edge", ackSeq: 5, side: "end", frame: 1000 },
    ]);
  });

  it("W2 pause ticks at once with its seq", () => {
    const h = boot({ tickQuanta: 1000 });
    h.send(layoutMsg(1, 2000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [ramp(2000)] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 2000 });
    h.send({ type: "play", seq: 4, prime: false });
    h.step();
    h.step();
    const n = h.ofType("tick").length;
    h.send({ type: "pause", seq: 5 });
    h.step();
    const ticks = h.ofType("tick");
    expect(ticks).toHaveLength(n + 1);
    expect(ticks[n]).toMatchObject({ state: "stopping", ackSeq: 5 });
  });

  it("LY2b an identical layout resend posts no second need", () => {
    const h = boot();
    h.send(layoutMsg(1, 10_000_000));
    h.send(layoutMsg(2, 10_000_000));
    expect(h.ofType("need")).toHaveLength(1);
  });

  it("P1 ticks carry the seq of the applied layout", () => {
    const h = boot({ tickQuanta: 1000 });
    h.send(layoutMsg(1, 4000));
    h.send({ type: "seek", seq: 2, frame: 10 });
    h.step();
    expect(h.ofType("tick").at(-1)).toMatchObject({ layoutSeq: 1, ackSeq: 2 });
    h.send(layoutMsg(3, 4000));
    h.send({ type: "seek", seq: 4, frame: 20 });
    h.step();
    expect(h.ofType("tick").at(-1)).toMatchObject({ layoutSeq: 3, ackSeq: 4 });
  });

  it("posts evicted when a load exceeds the budget", () => {
    const h = boot({ budgetBytes: 8000 });
    h.send(layoutMsg(1, 10_000_000));
    for (const [seq, startFrame] of [
      [2, 9_000_000],
      [3, 9_500_000],
      [4, 9_800_000],
    ] as const)
      h.send({
        type: "load",
        seq,
        window: { segmentId: 1, startFrame, channels: [ramp(1000)] },
      });
    expect(h.ofType("evicted")).toEqual([
      {
        type: "evicted",
        keys: [{ segmentId: 1, startFrame: 9_500_000 }],
        bytes: 8000,
        overBudget: false,
      },
    ]);
  });

  it("malformed and unknown messages are ignored without fault", () => {
    const h = boot({ tickQuanta: 1000 });
    h.send(layoutMsg(1, 4000));
    const bad: unknown[] = [
      null,
      42,
      {},
      { type: "bogus", seq: 1 },
      { type: "seek", seq: 9, frame: "x" },
      { type: "seek", frame: 10 },
      { type: "rate", seq: 9, rate: Number.NaN },
      { type: "rate", seq: 9, rate: Number.POSITIVE_INFINITY },
      { type: "gains", seq: 9, gains: [Number.NaN], master: 1 },
      { type: "bounds", seq: 9, startFrame: 10, endFrame: 5 },
      {
        type: "load",
        seq: 9,
        window: {
          segmentId: 1,
          startFrame: 0,
          channels: [new Float32Array(3), new Float32Array(4)],
        },
      },
      {
        type: "load",
        seq: 9,
        window: { segmentId: 1, startFrame: 0, channels: [[0, 1, 2]] },
      },
      { type: "layout", seq: 9, layout: { tracks: "x" } },
      {
        type: "layout",
        seq: 9,
        layout: {
          tracks: [
            {
              id: "a",
              segments: [
                { id: 1, startFrame: 0, endFrame: 10, channels: 1, env: [] },
              ],
            },
          ],
        },
      },
      { type: "play", seq: 9, prime: "yes" },
      { type: "config", seq: 9, tickQuanta: -1 },
    ];
    for (const m of bad) expect(() => h.send(m)).not.toThrow();
    h.send({ type: "play", seq: 2, prime: false });
    expect(h.step()).toBe(true);
    expect(h.ofType("fault")).toEqual([]);
    const ticks = h.ofType("tick");
    expect(ticks).toHaveLength(1);
    expect(ticks[0]!.ackSeq).toBe(2);
    expect(ticks[0]!.rate).toBe(1);
    expect(ticks[0]!.frame).toBe(Q);
  });

  it("a core exception posts fault once, outputs zeros, and process returns true", () => {
    const h = boot();
    (h.proc as unknown as { core: { render: () => never } }).core.render =
      () => {
        throw new Error("boom");
      };
    for (let q = 0; q < 3; q++) {
      h.outL.fill(1);
      h.outR.fill(1);
      expect(h.step()).toBe(true);
      expect(h.outL.every((v) => v === 0)).toBe(true);
      expect(h.outR.every((v) => v === 0)).toBe(true);
    }
    expect(h.ofType("fault")).toEqual([{ type: "fault", message: "boom" }]);
  });

  it("a stopped bounds change that clamps the position keeps the clock on the worklet position", () => {
    const h = boot({ tickQuanta: 1000 });
    const clock = new TransportClockModel(SR);
    const core = (h.proc as unknown as { core: SignedRateCore }).core;
    h.send(layoutMsg(1, 480000));
    const cmds: [number, number, number][] = [
      [0, 480000, -1],
      [0, 480000, 10000],
      [50000, 60000, -1],
      [0, 480000, -1],
    ];
    cmds.forEach(([lo, hi, seek], i) => {
      const seq = 2 + i;
      if (seek < 0) {
        clock.setBounds(lo, hi);
        h.send({ type: "bounds", seq, startFrame: lo, endFrame: hi });
      } else {
        clock.noteCommand(seq, "seek", seek);
        h.send({ type: "seek", seq, frame: seek });
      }
      const n = h.posted().length;
      h.step();
      for (const m of h.posted().slice(n))
        if (m.type === "tick") clock.accept(m as unknown as TickMsg);
      const now = h.sandbox.currentFrame as number;
      expect(clock.positionFrameAt(now)).toBe(core.position);
    });
    expect(core.position).toBe(50000);
  });

  it("tick peaks fall back to zero once the audio goes silent", () => {
    const h = boot({ tickQuanta: 2 });
    const src = new Float32Array(5000);
    src.fill(0.5, 0, 300);
    h.send(layoutMsg(1, 5000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [src] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 5000 });
    h.send({ type: "play", seq: 4 });
    for (let q = 0; q < 12; q++) h.step();
    const ticks = h.ofType("tick");
    expect(ticks.some((t) => (t.peaks as Float32Array)[0]! > 0)).toBe(true);
    const last = ticks[ticks.length - 1]!.peaks as Float32Array;
    expect(Array.from(last)).toEqual([0, 0, 0, 0]);
  });

  it("posts no ticks or needs while parked at an edge across many quanta", () => {
    const h = boot({ tickQuanta: 2 });
    h.send(layoutMsg(1, 2000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [ramp(2000)] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 2000 });
    h.send({ type: "seek", seq: 4, frame: 1800 });
    h.send({ type: "play", seq: 5 });
    for (let q = 0; q < 4; q++) h.step();
    expect(h.ofType("edge")).toHaveLength(1);
    const ticks = h.ofType("tick").length;
    const needs = h.ofType("need").length;
    for (let q = 0; q < 10; q++) h.step();
    expect(h.ofType("tick")).toHaveLength(ticks);
    expect(h.ofType("need")).toHaveLength(needs);
  });

  it("a direction flip posts the reverse need at once", () => {
    const h = boot({ tickQuanta: 1000 });
    h.send(layoutMsg(1, 600 * SR));
    h.send({ type: "bounds", seq: 2, startFrame: 0, endFrame: 600 * SR });
    h.send({ type: "seek", seq: 3, frame: 400 * SR });
    const before = h.ofType("need").length;
    h.send({ type: "rate", seq: 4, rate: -1 });
    const needs = h.ofType("need").slice(before);
    expect(needs).toHaveLength(1);
    expect(needs[0]!.dir).toBe(-1);
  });

  it("isValidSegment accepts an envelope with two breakpoints at one frame", () => {
    const env = Float64Array.from([0, 1, 500, 1, 500, 0, 1000, 0]);
    expect(
      protocol.isValidSegment({
        id: 1,
        startFrame: 0,
        endFrame: 1000,
        channels: 1,
        env,
      }),
    ).toBe(true);
  });

  it("stop closes the port and process returns false", () => {
    const h = boot();
    expect(h.step()).toBe(true);
    h.send({ type: "stop" });
    expect(h.proc.port.close).toHaveBeenCalledOnce();
    expect(h.step()).toBe(false);
  });

  it("layout with seekFrame crossfades atomically and emits an immediate tick", () => {
    const h = boot({ tickQuanta: 100 });
    const src1 = new Float32Array(20000).fill(0.75);
    const src2 = new Float32Array(20000).fill(-0.5);
    h.send(layoutMsg(1, 20000));
    h.send({
      type: "load",
      seq: 2,
      window: { segmentId: 1, startFrame: 0, channels: [src1] },
    });
    h.send({ type: "bounds", seq: 3, startFrame: 0, endFrame: 20000 });
    h.send({ type: "seek", seq: 4, frame: 5000 });
    h.send({ type: "play", seq: 5 });
    for (let q = 0; q < 8; q++) h.step();
    const prevLast = h.outL[Q - 1]!;
    expect(prevLast).toBeCloseTo(0.75, 4);

    // Non-finite seekFrame is ignored by VALID.layout without mutating layout.
    const ticksBefore = h.ofType("tick").length;
    h.send({
      ...layoutMsg(6, 20000),
      seekFrame: Number.NaN,
    });
    h.step();
    expect(h.outL[0]).toBeCloseTo(0.75, 4);

    // Valid atomic layout + seekFrame crossfades smoothly and triggers immediate tick.
    const nextLayout = {
      tracks: [
        {
          id: "a",
          segments: [
            {
              id: 2,
              startFrame: 0,
              endFrame: 20000,
              channels: 1,
              env: new Float64Array(0),
            },
          ],
        },
      ],
    };
    h.send({ type: "layout", seq: 7, layout: nextLayout, seekFrame: 12000 });
    h.send({
      type: "load",
      seq: 8,
      window: { segmentId: 2, startFrame: 0, channels: [src2] },
    });
    h.step();
    expect(Math.abs(h.outL[0]! - prevLast)).toBeLessThan(0.01);
    const newTicks = h.ofType("tick").slice(ticksBefore);
    expect(
      newTicks.some((t) => t.layoutSeq === 7 && t.frame === 12000 + Q),
    ).toBe(true);
    for (let q = 0; q < 10; q++) h.step();
    expect(h.outL[Q - 1]).toBeCloseTo(-0.5, 4);
  });

  it("file contains no import statement", () => {
    expect(processorSource).not.toMatch(/^\s*import\s/m);
  });
});
