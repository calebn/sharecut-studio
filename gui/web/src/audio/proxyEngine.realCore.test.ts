import { runInNewContext } from "node:vm";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HOST, makeCtx, manifest, snapshot } from "../test/proxyEngineRig";
import { clipRow } from "../test/proxyFixtures";
import { ProxyEngine, type ProxyPlaybackSnapshot } from "./proxyEngine";
import type { SignedRateCore } from "./transport/transportProcessor.js";
import processorSource from "./transport/transportProcessor.js?raw";

vi.mock("./pitchStretchNode", () => ({
  ProxyPitchStretch: class {
    setRate() {}
    reset() {}
    prepare() {}
    dispose() {}
  },
}));

vi.mock("./playbackSession", () => ({
  enterPlaybackSession: vi.fn(),
  leavePlaybackSession: vi.fn(),
  releasePlaybackSession: vi.fn(),
}));

const SR = 1000;
const Q = 128;

interface Port {
  onmessage: ((e: { data: unknown }) => void) | null;
  postMessage: (data: unknown) => void;
}

interface Processor {
  core: SignedRateCore;
  port: Port;
  process(inputs: Float32Array[][], outputs: Float32Array[][]): boolean;
}

function wire(sr = SR) {
  const outbound: unknown[] = [];
  const sandbox: Record<string, unknown> = {
    sampleRate: sr,
    currentFrame: 0,
  };
  let proc: Processor | null = null;
  class Base {
    port: Port = { onmessage: null, postMessage: (d) => outbound.push(d) };
  }
  sandbox.AudioWorkletProcessor = Base;
  let Ctor: (new (o: unknown) => Processor) | null = null;
  sandbox.registerProcessor = (
    _n: string,
    c: new (o: unknown) => Processor,
  ) => {
    Ctor = c;
  };
  runInNewContext(processorSource.replace(/^export\s+/gm, ""), sandbox);
  const node = {
    port: {
      onmessage: null as Port["onmessage"],
      postMessage(data: unknown) {
        proc?.port.onmessage?.({ data: structuredClone(data) });
      },
    },
    connect: vi.fn(),
    disconnect: vi.fn(),
    onprocessorerror: null,
  };
  vi.stubGlobal(
    "AudioWorkletNode",
    function FakeNode(this: unknown, _c: unknown, _n: string, o: unknown) {
      proc = new (Ctor as new (o: unknown) => Processor)(o as never);
      return node;
    },
  );
  const L = new Float32Array(Q);
  const R = new Float32Array(Q);
  return {
    core: () => (proc as Processor).core,
    outL: () => L.slice(),
    outR: () => R.slice(),
    step() {
      (proc as Processor).process([], [[L, R]]);
      sandbox.currentFrame = (sandbox.currentFrame as number) + Q;
    },
    flush() {
      for (const data of outbound.splice(0)) node.port.onmessage?.({ data });
    },
  };
}

function build(over: Partial<ProxyPlaybackSnapshot>) {
  const c = makeCtx(SR);
  Object.assign(c.ctx, { audioWorklet: { addModule: async () => undefined } });
  const w = wire();
  const onEnded = vi.fn();
  const engine = new ProxyEngine(
    c.audio,
    async () => new ArrayBuffer(1),
    {
      onFailure: vi.fn(),
      onEnded,
      onSinkStopped: vi.fn(),
      onSystemPlay: vi.fn(),
    },
    {
      decode: async () => ({
        length: 1,
        numberOfChannels: 1,
        getChannelData: () => new Float32Array(1),
      }),
    },
  );
  engine.setSnapshot(
    snapshot({
      manifest,
      clipsByTrack: { host: [] },
      tracks: [HOST],
      durationSec: 3,
      ...over,
    }),
  );
  return { engine, w, onEnded };
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ProxyEngine on the real transport core", () => {
  it("keeps playing from a seek that lands while the end edge is in flight", async () => {
    const { engine, w, onEnded } = build({});
    await engine.ready;
    engine.play(2.9);
    for (let i = 0; i < 3 && w.core().state !== "parked"; i++) w.step();
    expect(w.core().state).toBe("parked");
    engine.seek(1);
    w.flush();
    expect(onEnded).not.toHaveBeenCalled();
    w.step();
    expect(w.core().state).toBe("playing");
    expect(w.core().position).toBe(1000 + Q);
    engine.dispose();
  });

  it("drops the edge of a superseded play at the audition end", async () => {
    const { engine, w, onEnded } = build({ playUntilSec: 2 });
    await engine.ready;
    engine.play(2);
    expect(w.core().state).toBe("parked");
    engine.play(0.5);
    w.step();
    w.flush();
    expect(w.core().state).toBe("playing");
    expect(onEnded).not.toHaveBeenCalled();
    expect(engine.currentTimeSec()).toBe(0.5);
    engine.dispose();
  });

  it("still ends an audition that plays out to its bound", async () => {
    const { engine, w, onEnded } = build({ playUntilSec: 1 });
    await engine.ready;
    engine.play(0.95);
    for (let i = 0; i < 3; i++) w.step();
    w.flush();
    expect(onEnded).toHaveBeenCalledTimes(1);
    expect(onEnded).toHaveBeenCalledWith(1, "end");
    engine.dispose();
  });

  it("still ends when the rate changes on a parked core before a quantum renders", async () => {
    const { engine, w, onEnded } = build({ playUntilSec: 2 });
    await engine.ready;
    engine.play(2);
    expect(w.core().state).toBe("parked");
    engine.setPlaybackRate(1.5);
    for (let i = 0; i < 5; i++) {
      w.step();
      w.flush();
    }
    expect(onEnded).toHaveBeenCalledTimes(1);
    expect(onEnded).toHaveBeenCalledWith(2, "end");
    engine.dispose();
  });

  it("ends when the rate changes while the end edge is in flight", async () => {
    const { engine, w, onEnded } = build({});
    await engine.ready;
    engine.play(2.9);
    for (let i = 0; i < 3 && w.core().state !== "parked"; i++) w.step();
    expect(w.core().state).toBe("parked");
    engine.setPlaybackRate(1.5);
    w.flush();
    for (let i = 0; i < 3; i++) {
      w.step();
      w.flush();
    }
    expect(onEnded).toHaveBeenCalledTimes(1);
    expect(onEnded).toHaveBeenCalledWith(3, "end");
    engine.dispose();
  });

  it("ends when the rate changes right after a play at the audition end", async () => {
    const { engine, w, onEnded } = build({ playUntilSec: 2 });
    await engine.ready;
    engine.play(2);
    engine.setPlaybackRate(1.5);
    for (let i = 0; i < 3; i++) {
      w.step();
      w.flush();
    }
    expect(onEnded).toHaveBeenCalledTimes(1);
    expect(onEnded).toHaveBeenCalledWith(2, "end");
    engine.dispose();
  });

  it("ends when the rate changes while the audition end edge is in flight", async () => {
    const { engine, w, onEnded } = build({ playUntilSec: 2 });
    await engine.ready;
    engine.play(2);
    w.step();
    engine.setPlaybackRate(1.5);
    for (let i = 0; i < 3; i++) {
      w.step();
      w.flush();
    }
    expect(onEnded).toHaveBeenCalledTimes(1);
    expect(engine.currentTimeSec()).toBe(2);
    engine.dispose();
  });

  it("clamps the paused time of an edge that predates a bounds shrink", async () => {
    const { engine, w, onEnded } = build({});
    await engine.ready;
    engine.play(2.9);
    for (let i = 0; i < 3 && w.core().state !== "parked"; i++) w.step();
    expect(w.core().state).toBe("parked");
    engine.setSnapshot(
      snapshot({
        manifest,
        clipsByTrack: { host: [] },
        tracks: [HOST],
        durationSec: 3,
        playUntilSec: 2,
      }),
    );
    w.flush();
    expect(onEnded).toHaveBeenCalledWith(2, "end");
    expect(engine.currentTimeSec()).toBe(2);
    engine.dispose();
  });

  it("crossfades a live ProxyEngine setSnapshot update (and atomic seekSec) on the real worklet", async () => {
    const c = makeCtx(48000);
    Object.assign(c.ctx, {
      audioWorklet: { addModule: async () => undefined },
    });
    const w = wire(48000);
    const sr = 48000;
    const pcmLen = Math.round(4.4 * sr);
    const fill = new Float32Array(pcmLen).fill(0.8);
    const engine = new ProxyEngine(
      c.audio,
      async () => new ArrayBuffer(1),
      {
        onFailure: vi.fn(),
        onEnded: vi.fn(),
        onSinkStopped: vi.fn(),
        onSystemPlay: vi.fn(),
      },
      {
        decode: async () => ({
          length: pcmLen,
          numberOfChannels: 1,
          getChannelData: () => fill.slice(),
        }),
      },
    );
    const clip = clipRow({
      id: "c1",
      source_start: 0,
      source_end: 4,
      timeline_start: 0,
      timeline_end: 4,
    });
    const baseSnap = snapshot({
      manifest,
      clipsByTrack: { host: [clip] },
      tracks: [HOST],
      durationSec: 4,
    });
    engine.setSnapshot(baseSnap);
    await engine.ready;
    engine.play(0.5);
    // Supply requested chunks through real ChunkSupplier.
    w.flush();
    await vi.waitFor(() => expect(w.core().missing()).toEqual([]));
    // Settle play fade-in.
    for (let i = 0; i < 4; i++) w.step();
    const before = w.outL();
    expect(before[Q - 1]).toBeCloseTo(0.8, 3);

    // Apply live envelope attenuation + atomic anchored seekSec without pausing/tearing down.
    engine.setSnapshot(
      snapshot({
        manifest,
        clipsByTrack: { host: [clip] },
        tracks: [HOST],
        volumeByTrack: {
          host: [
            { time: 0, value: 0.2 },
            { time: 4, value: 0.2 },
          ],
        },
        durationSec: 4,
      }),
      { seekSec: 1.5 },
    );
    expect(engine.currentTimeSec()).toBeCloseTo(1.5, 4);
    w.step();
    const first = w.outL();
    // Smooth continuity from 0.8 (no step click!).
    expect(Math.abs(first[0]! - before[Q - 1]!)).toBeLessThan(0.01);
    expect(first.every(Number.isFinite)).toBe(true);
    for (let i = 0; i < 8; i++) w.step();
    expect(w.outL()[Q - 1]).toBeCloseTo(0.16, 3);
    engine.dispose();
  });
});
