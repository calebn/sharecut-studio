import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  SignedRateTransport,
  TransportUnavailableError,
} from "./transportNode";
import {
  DEFAULT_BUDGET_BYTES,
  TICK_QUANTA,
  type TransportLayout,
} from "./transportProtocol";

interface FakeNode {
  name: string;
  options: AudioWorkletNodeOptions | undefined;
  port: {
    postMessage: ReturnType<typeof vi.fn>;
    onmessage: ((e: { data: unknown }) => void) | null;
  };
  connect: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
  onprocessorerror: ((e: unknown) => void) | null;
}

const SR = 48000;

function fakeCtx(addModule?: ReturnType<typeof vi.fn>) {
  return {
    sampleRate: SR,
    currentTime: 0,
    destination: { id: "destination" },
    audioWorklet: addModule ? { addModule } : undefined,
  } as unknown as BaseAudioContext & { currentTime: number };
}

const okModule = () => vi.fn(async (_url: string) => undefined);

function sent(node: FakeNode): Record<string, unknown>[] {
  return node.port.postMessage.mock.calls.map(
    (c) => c[0] as Record<string, unknown>,
  );
}

function deliver(node: FakeNode, data: unknown): void {
  node.port.onmessage?.({ data });
}

function lastSeq(node: FakeNode): number {
  const all = sent(node).filter((m) => typeof m.seq === "number");
  return all[all.length - 1]!.seq as number;
}

function tick(ackSeq: number, over: Record<string, unknown> = {}) {
  return {
    type: "tick",
    ackSeq,
    layoutSeq: ackSeq,
    state: "playing",
    frame: 0,
    rate: 1,
    ctxFrame: 0,
    peaks: new Float32Array(4),
    ...over,
  };
}

const layout: TransportLayout = {
  tracks: [
    {
      id: "host",
      segments: [
        {
          id: 1,
          startFrame: 0,
          endFrame: 1000,
          channels: 1,
          env: new Float64Array([0, 1, 1000, 1]),
        },
      ],
    },
    { id: "guest", segments: [] },
  ],
};

describe("SignedRateTransport", () => {
  const nodes: FakeNode[] = [];

  beforeEach(() => {
    nodes.length = 0;
    vi.stubGlobal(
      "AudioWorkletNode",
      vi.fn(function FakeAudioWorkletNode(
        this: FakeNode,
        _ctx: BaseAudioContext,
        name: string,
        options?: AudioWorkletNodeOptions,
      ) {
        this.name = name;
        this.options = options;
        this.port = { postMessage: vi.fn(), onmessage: null };
        this.connect = vi.fn();
        this.disconnect = vi.fn();
        this.onprocessorerror = null;
        nodes.push(this);
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  async function ready(ctx = fakeCtx(okModule()), events = {}) {
    const t = await SignedRateTransport.create(ctx, events);
    return { t, ctx, node: nodes[nodes.length - 1]! };
  }

  it("rejects unsupported when AudioWorkletNode is missing", async () => {
    vi.stubGlobal("AudioWorkletNode", undefined);
    const err = await SignedRateTransport.create(fakeCtx(okModule())).catch(
      (e: unknown) => e,
    );
    expect(err).toBeInstanceOf(TransportUnavailableError);
    expect((err as TransportUnavailableError).reason).toBe("unsupported");
    expect((err as TransportUnavailableError).name).toBe(
      "TransportUnavailableError",
    );
  });

  it("rejects unsupported when ctx.audioWorklet is missing", async () => {
    const err = await SignedRateTransport.create(fakeCtx()).catch(
      (e: unknown) => e,
    );
    expect((err as TransportUnavailableError).reason).toBe("unsupported");
  });

  it("rejects module-load-failed with cause and retries on next create", async () => {
    const cause = new Error("CSP blocked");
    const addModule = vi
      .fn<(url: string) => Promise<void>>()
      .mockRejectedValueOnce(cause)
      .mockResolvedValueOnce(undefined);
    const ctx = fakeCtx(addModule as unknown as ReturnType<typeof vi.fn>);
    const err = await SignedRateTransport.create(ctx).catch((e: unknown) => e);
    expect((err as TransportUnavailableError).reason).toBe(
      "module-load-failed",
    );
    expect((err as TransportUnavailableError).cause).toBe(cause);
    const t = await SignedRateTransport.create(ctx);
    expect(t).toBeInstanceOf(SignedRateTransport);
    expect(addModule).toHaveBeenCalledTimes(2);
    const first = addModule.mock.calls[0]?.[0] as string;
    const second = addModule.mock.calls[1]?.[0] as string;
    expect(second).not.toBe(first);
    expect(second).toContain("retry=1");
  });

  it("rejects node-construct-failed with cause", async () => {
    const cause = new Error("no such processor");
    vi.stubGlobal(
      "AudioWorkletNode",
      vi.fn(function Boom() {
        throw cause;
      }),
    );
    const err = await SignedRateTransport.create(fakeCtx(okModule())).catch(
      (e: unknown) => e,
    );
    expect((err as TransportUnavailableError).reason).toBe(
      "node-construct-failed",
    );
    expect((err as TransportUnavailableError).cause).toBe(cause);
  });

  it("loads the module once per context", async () => {
    const addModule = okModule();
    const ctx = fakeCtx(addModule);
    await SignedRateTransport.create(ctx);
    await SignedRateTransport.create(ctx);
    expect(addModule).toHaveBeenCalledOnce();
    expect(addModule.mock.calls[0]?.[0]).toContain("transportProcessor");
    await SignedRateTransport.create(fakeCtx(addModule));
    expect(addModule).toHaveBeenCalledTimes(2);
  });

  it("constructs with zero inputs, one stereo output and processorOptions", async () => {
    const ctx = fakeCtx(okModule());
    await SignedRateTransport.create(ctx);
    expect(nodes[0]!.name).toBe("sharecut-transport");
    expect(nodes[0]!.options).toEqual({
      numberOfInputs: 0,
      numberOfOutputs: 1,
      outputChannelCount: [2],
      processorOptions: {
        budgetBytes: DEFAULT_BUDGET_BYTES,
        tickQuanta: TICK_QUANTA,
      },
    });
    expect(nodes[0]!.connect).toHaveBeenCalledExactlyOnceWith(ctx.destination);
    const dest = { id: "bus" } as unknown as AudioNode;
    await SignedRateTransport.create(
      ctx,
      {},
      { destination: dest, budgetBytes: 1234, tickQuanta: 2 },
    );
    expect(nodes[1]!.options?.processorOptions).toEqual({
      budgetBytes: 1234,
      tickQuanta: 2,
    });
    expect(nodes[1]!.connect).toHaveBeenCalledExactlyOnceWith(dest);
  });

  it("never constructs an HTMLAudioElement", async () => {
    const audioSpy = vi.fn();
    vi.stubGlobal("Audio", audioSpy);
    const createSpy = vi.spyOn(document, "createElement");
    const onError = vi.fn();
    const { t, node } = await ready(fakeCtx(okModule()), { onError });
    t.setLayout(layout);
    t.seek(1);
    t.setRate(-2);
    t.play();
    node.onprocessorerror?.(new Event("processorerror"));
    t.pause();
    t.dispose();
    await SignedRateTransport.create(fakeCtx()).catch(() => undefined);
    expect(audioSpy).not.toHaveBeenCalled();
    expect(createSpy).not.toHaveBeenCalledWith("audio");
    expect(onError).toHaveBeenCalledOnce();
  });

  it("load transfers channel buffers and copies views to exact-size arrays", async () => {
    const { t, node } = await ready();
    t.setLayout(layout);
    const own = Float32Array.from([1, 2, 3, 4]);
    const backing = new ArrayBuffer(64);
    const view = new Float32Array(backing, 16, 4);
    view.set([5, 6, 7, 8]);
    t.load(1, 0, [own, view]);
    const call = node.port.postMessage.mock.calls.at(-1)!;
    const msg = call[0] as {
      type: string;
      window: {
        segmentId: number;
        startFrame: number;
        channels: Float32Array[];
      };
    };
    const transfer = call[1] as ArrayBuffer[];
    expect(msg.type).toBe("load");
    expect(msg.window.segmentId).toBe(1);
    expect(msg.window.startFrame).toBe(0);
    expect(msg.window.channels[0]).toBe(own);
    expect(msg.window.channels[1]).not.toBe(view);
    expect(Array.from(msg.window.channels[1]!)).toEqual([5, 6, 7, 8]);
    expect(msg.window.channels[1]!.buffer.byteLength).toBe(16);
    expect(transfer).toEqual([own.buffer, msg.window.channels[1]!.buffer]);
    expect(transfer).not.toContain(backing);
    const layoutCall = node.port.postMessage.mock.calls.find(
      (c) => (c[0] as { type: string }).type === "layout",
    )!;
    expect(layoutCall[1]).toBeUndefined();
  });

  it("setLayout copies env arrays and can resend the same layout", async () => {
    const { t, node } = await ready();
    node.port.postMessage.mockImplementation(
      (m: unknown, transfer?: Transferable[]) =>
        structuredClone(m, { transfer }),
    );
    const env = Float64Array.from([0, 1, 500, 0.5, 1000, 1]);
    const same: TransportLayout = {
      tracks: [
        {
          id: "host",
          segments: [
            { id: 1, startFrame: 0, endFrame: 1000, channels: 1, env },
          ],
        },
      ],
    };
    expect(() => t.setLayout(same)).not.toThrow();
    expect(() => t.setLayout(same)).not.toThrow();
    expect(env.length).toBe(6);
    const sentEnv = (sent(node).at(-1) as { layout: TransportLayout }).layout
      .tracks[0]!.segments[0]!.env;
    expect(sentEnv).not.toBe(env);
    expect(Array.from(sentEnv)).toEqual(Array.from(env));
  });

  it("seek, setBounds, setGains and load throw RangeError on invalid input without posting or moving the clock", async () => {
    const { t, node, ctx } = await ready();
    t.setLayout(layout);
    t.setBounds(0, 100);
    t.play();
    deliver(node, tick(lastSeq(node), { frame: 2 * SR, ctxFrame: 0 }));
    ctx.currentTime = 0.5;
    const count = node.port.postMessage.mock.calls.length;
    const at = t.currentTimeSec();
    expect(at).toBe(2.5);
    const ch = new Float32Array(8);
    const detached = new Float32Array(8);
    structuredClone(detached.buffer, { transfer: [detached.buffer] });
    expect(detached.length).toBe(0);
    const bad: (() => void)[] = [
      () => t.seek(Number.NaN),
      () => t.seek(Number.POSITIVE_INFINITY),
      () => t.setBounds(0, Number.NaN),
      () => t.setBounds(10, 2),
      () => t.setGains({ host: Number.NaN }),
      () => t.setGains({ host: 1 }, Number.NaN),
      () => t.load(1, 0.5, [ch]),
      () => t.load(Number.NaN, 0, [ch]),
      () => t.load(1, 0, []),
      () => t.load(1, 0, [detached]),
      () => t.load(1, 0, [ch, new Float32Array(4)]),
    ];
    for (const call of bad) expect(call).toThrow(RangeError);
    expect(node.port.postMessage.mock.calls.length).toBe(count);
    expect(t.currentTimeSec()).toBe(at);
    t.seek(1);
    expect(lastSeq(node)).toBe(count + 1);
  });

  it("seek throws RangeError when a huge finite time overflows to a non-finite frame and posts nothing", async () => {
    const { t, node } = await ready();
    t.setBounds(0, 100);
    const count = node.port.postMessage.mock.calls.length;
    const at = t.currentTimeSec();
    expect(() => t.seek(Number.MAX_VALUE)).toThrow(RangeError);
    expect(() => t.seek(-1e306)).toThrow(RangeError);
    expect(node.port.postMessage.mock.calls.length).toBe(count);
    expect(t.currentTimeSec()).toBe(at);
    t.seek(1);
    expect(lastSeq(node)).toBe(count + 1);
  });

  it("setLayout throws RangeError on a segment the worklet would reject", async () => {
    const { t, node } = await ready();
    const count = node.port.postMessage.mock.calls.length;
    const base = { id: 1, startFrame: 0, endFrame: 1000, channels: 1 as const };
    const bad = [
      { ...base, env: Float64Array.from([0, Number.NaN]) },
      { ...base, env: Float64Array.from([500, 1, 100, 1]) },
      { ...base, env: Float64Array.from([0, 1, 100]) },
      { ...base, env: new Float64Array(0), endFrame: 0 },
      { ...base, env: new Float64Array(0), id: Number.NaN },
      { ...base, env: new Float64Array(0), channels: 3 as 1 },
      { ...base, env: [0, 1] as unknown as Float64Array },
    ];
    for (const s of bad)
      expect(() =>
        t.setLayout({ tracks: [{ id: "host", segments: [s] }] }),
      ).toThrow(RangeError);
    expect(node.port.postMessage.mock.calls.length).toBe(count);
  });

  it("seq is monotonic and stale ticks after a seek are ignored", async () => {
    const { t, node, ctx } = await ready();
    t.setLayout(layout);
    t.setBounds(0, 100);
    t.play();
    t.setRate(1);
    t.seek(10);
    const seqs = sent(node)
      .map((m) => m.seq)
      .filter((s): s is number => typeof s === "number");
    expect(seqs.length).toBe(5);
    for (let i = 1; i < seqs.length; i++)
      expect(seqs[i]!).toBeGreaterThan(seqs[i - 1]!);
    const seekSeq = lastSeq(node);
    ctx.currentTime = 1;
    deliver(node, tick(seekSeq - 1, { frame: 2 * SR, ctxFrame: SR }));
    expect(t.currentTimeSec()).toBe(10);
    deliver(node, tick(seekSeq, { frame: 11 * SR, ctxFrame: SR }));
    expect(t.currentTimeSec()).toBe(11);
    expect(t.state).toBe("playing");
  });

  it("seq reports the sequence number of the last posted message", async () => {
    const { t, node } = await ready();
    expect(t.seq).toBe(0);
    t.setBounds(0, 100);
    expect(t.seq).toBe(lastSeq(node));
    t.seek(5);
    t.play();
    expect(t.seq).toBe(3);
    expect(t.seq).toBe(lastSeq(node));
  });

  it("load and setGains each take the next sequence number", async () => {
    const { t, node } = await ready();
    t.setLayout(layout);
    t.setGains({ host: 1, guest: 1 });
    t.load(1, 0, [new Float32Array(4)]);
    t.setGains({ host: 0.5, guest: 1 });
    t.seek(1);
    expect(sent(node).map((m) => [m.type, m.seq])).toEqual([
      ["layout", 1],
      ["gains", 2],
      ["load", 3],
      ["gains", 4],
      ["seek", 5],
    ]);
    expect(t.seq).toBe(5);
  });

  it("currentTimeSec extrapolates at rate -2 from fake ctx.currentTime", async () => {
    const { t, node, ctx } = await ready();
    t.setRate(-2);
    deliver(
      node,
      tick(lastSeq(node), { frame: 2 * SR, ctxFrame: SR, rate: -2 }),
    );
    ctx.currentTime = 1.5;
    expect(t.currentTimeSec()).toBeCloseTo(1, 9);
    expect(t.rate).toBe(-2);
  });

  it("routes need, edge, starved, evicted and meters events", async () => {
    const events = {
      onNeed: vi.fn(),
      onEdge: vi.fn(),
      onStarved: vi.fn(),
      onEvicted: vi.fn(),
      onMeters: vi.fn(),
    };
    const { t, node } = await ready(fakeCtx(okModule()), events);
    t.setLayout(layout);
    const need = {
      type: "need",
      ackSeq: 1,
      dir: -1,
      ranges: [{ segmentId: 1, lo: 0, hi: 10 }],
    };
    const edge = { type: "edge", ackSeq: 1, side: "start", frame: 0 };
    const starved = {
      type: "starved",
      ackSeq: 1,
      trackIndex: 1,
      trackId: "guest",
      frame: 5,
    };
    const evicted = {
      type: "evicted",
      keys: [{ segmentId: 1, startFrame: 0 }],
      bytes: 0,
      overBudget: false,
    };
    deliver(node, need);
    deliver(node, edge);
    deliver(node, starved);
    deliver(node, evicted);
    deliver(node, { type: "need", ackSeq: 1 });
    deliver(node, "garbage");
    const peaks = Float32Array.from([0.1, 0.2, 0.3, 0.4, 0.5, 0.6]);
    deliver(node, tick(lastSeq(node), { peaks }));
    expect(events.onNeed).toHaveBeenCalledExactlyOnceWith(need);
    expect(events.onEdge).toHaveBeenCalledExactlyOnceWith(edge);
    expect(events.onStarved).toHaveBeenCalledExactlyOnceWith(starved);
    expect(events.onEvicted).toHaveBeenCalledExactlyOnceWith(evicted);
    expect(events.onMeters).toHaveBeenCalledExactlyOnceWith(peaks, [
      "host",
      "guest",
    ]);
  });

  it("N1 meters use the ids of the tick's layout", async () => {
    const onMeters = vi.fn();
    const { t, node } = await ready(fakeCtx(okModule()), { onMeters });
    t.setLayout(layout);
    const a = lastSeq(node);
    t.setLayout({ tracks: [...layout.tracks].reverse() });
    const b = lastSeq(node);
    for (const layoutSeq of [a, b, a])
      deliver(node, tick(b, { layoutSeq, peaks: new Float32Array(6) }));
    expect(onMeters.mock.calls.map((c) => c[1])).toEqual([
      ["host", "guest"],
      ["guest", "host"],
    ]);
  });

  it("N2 setLayout inlines the last gains by id", async () => {
    const { t, node } = await ready();
    const posted = () =>
      (sent(node).at(-1) as { layout: { tracks: object[] } }).layout.tracks;
    const gains = () => posted().map((tr) => (tr as { gain?: number }).gain);
    const extra = { tracks: [...layout.tracks, { id: "x", segments: [] }] };
    t.setLayout(layout);
    expect(posted().some((tr) => "gain" in tr)).toBe(false);
    t.setGains({ host: 0.5 });
    t.setLayout(layout);
    expect(gains()).toEqual([0.5, 0]);
    t.setGains({ host: 0.5, x: Number.NaN });
    t.setLayout(extra);
    expect(gains()).toEqual([0.5, 0, 0]);
  });

  it("N3 drops a tick without layoutSeq and a starved without trackId", async () => {
    const events = { onMeters: vi.fn(), onStarved: vi.fn() };
    const { t, node } = await ready(fakeCtx(okModule()), events);
    t.setLayout(layout);
    const seq = lastSeq(node);
    deliver(node, tick(seq, { layoutSeq: undefined, frame: 5 * SR }));
    deliver(node, { type: "starved", ackSeq: 1, trackIndex: 1, frame: 5 });
    expect(events.onMeters).not.toHaveBeenCalled();
    expect(events.onStarved).not.toHaveBeenCalled();
    expect(t.currentTimeSec()).toBe(0);
  });

  it("processorerror and fault reach onError and the transport goes inert", async () => {
    const onErrorA = vi.fn();
    const a = await ready(fakeCtx(okModule()), { onError: onErrorA });
    a.t.play();
    deliver(
      a.node,
      tick(lastSeq(a.node), { frame: 3 * SR, ctxFrame: 0, rate: 1 }),
    );
    deliver(a.node, { type: "fault", message: "boom" });
    expect(onErrorA).toHaveBeenCalledOnce();
    const errA = onErrorA.mock.calls[0]![0] as TransportUnavailableError;
    expect(errA).toBeInstanceOf(TransportUnavailableError);
    expect(errA.reason).toBe("processor-fault");
    expect(a.t.failed).toBe(true);
    expect(a.t.state).toBe("stopped");
    const before = a.node.port.postMessage.mock.calls.length;
    a.t.seek(1);
    a.t.setRate(2);
    a.t.play();
    a.t.load(1, 0, [new Float32Array(4)]);
    expect(a.node.port.postMessage.mock.calls.length).toBe(before);
    a.ctx.currentTime = 5;
    expect(a.t.currentTimeSec()).toBe(3);

    const onErrorB = vi.fn();
    const b = await ready(fakeCtx(okModule()), { onError: onErrorB });
    b.node.onprocessorerror?.(new Event("processorerror"));
    expect(
      (onErrorB.mock.calls[0]![0] as TransportUnavailableError).reason,
    ).toBe("processor-error");
    expect(b.t.failed).toBe(true);
    const countB = b.node.port.postMessage.mock.calls.length;
    b.t.play();
    expect(b.node.port.postMessage.mock.calls.length).toBe(countB);
  });

  it("feeds bounds to the clock so a playing extrapolation clamps at the end", async () => {
    const { t, node, ctx } = await ready();
    t.setBounds(0, 2);
    t.play();
    deliver(node, tick(lastSeq(node), { frame: 1.9 * SR, ctxFrame: 0 }));
    ctx.currentTime = 1;
    expect(t.currentTimeSec()).toBe(2);
  });

  it("posts prime false, defaults missing gains to 0 and transfers a repeated buffer once", async () => {
    const { t, node } = await ready();
    t.setLayout(layout);
    t.play({ prime: false });
    expect(sent(node).at(-1)).toMatchObject({ type: "play", prime: false });
    t.setGains({ host: 0.5 });
    expect(sent(node).at(-1)).toMatchObject({ type: "gains", gains: [0.5, 0] });
    const a = new Float32Array(4);
    t.load(1, 0, [a, a]);
    const transfer = node.port.postMessage.mock.calls.at(-1)![1] as unknown[];
    expect(new Set(transfer).size).toBe(transfer.length);
  });

  it("a second processorerror does not call onError again", async () => {
    const onError = vi.fn();
    const { node } = await ready(fakeCtx(okModule()), { onError });
    node.onprocessorerror?.(new Event("processorerror"));
    node.onprocessorerror?.(new Event("processorerror"));
    expect(onError).toHaveBeenCalledOnce();
  });

  it("events in flight after a processorerror are dropped", async () => {
    const events = { onNeed: vi.fn(), onMeters: vi.fn(), onError: vi.fn() };
    const { t, node } = await ready(fakeCtx(okModule()), events);
    t.setLayout(layout);
    node.onprocessorerror?.(new Event("processorerror"));
    deliver(node, tick(lastSeq(node), { peaks: new Float32Array(6) }));
    deliver(node, {
      type: "need",
      ackSeq: 1,
      dir: 1,
      ranges: [{ segmentId: 1, lo: 0, hi: 10 }],
    });
    expect(events.onNeed).not.toHaveBeenCalled();
    expect(events.onMeters).not.toHaveBeenCalled();
  });

  it("setRate throws RangeError on NaN", async () => {
    const { t, node } = await ready();
    expect(() => t.setRate(Number.NaN)).toThrow(RangeError);
    t.setRate(9);
    expect(t.rate).toBe(4);
    expect(sent(node).at(-1)).toMatchObject({ type: "rate", rate: 4 });
  });

  it("setLayout with seekSec updates clock, posts seekFrame, and rejects non-finite seekSec", async () => {
    const { t, node } = await ready();
    t.setBounds(0, 100);
    t.setLayout(layout, { seekSec: 2.5 });
    expect(t.currentTimeSec()).toBeCloseTo(2.5, 6);
    expect(sent(node).at(-1)).toMatchObject({
      type: "layout",
      seekFrame: 2.5 * SR,
    });
    const before = node.port.postMessage.mock.calls.length;
    expect(() => t.setLayout(layout, { seekSec: Number.NaN })).toThrow(
      RangeError,
    );
    expect(node.port.postMessage.mock.calls.length).toBe(before);
    // Omitting seekSec keeps the plain layout message shape.
    t.setLayout(layout);
    expect("seekFrame" in (sent(node).at(-1) as object)).toBe(false);
  });

  it("dispose posts stop, disconnects, and is idempotent", async () => {
    const { t, node } = await ready();
    t.dispose();
    t.dispose();
    expect(sent(node).filter((m) => m.type === "stop")).toHaveLength(1);
    expect(node.disconnect).toHaveBeenCalledOnce();
    const count = node.port.postMessage.mock.calls.length;
    t.play();
    expect(node.port.postMessage.mock.calls.length).toBe(count);
  });
});
