import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type FakeCall,
  FakeSignedRateTransport,
} from "../test/fakeSignedRateTransport";
import { clipRow, descriptor, manifestOf } from "../test/proxyFixtures";
import { ApiError } from "../utils/apiError";
import { ChunkSupplier, type DecodedChunk } from "./chunkSupplier";
import {
  enterPlaybackSession,
  leavePlaybackSession,
  releasePlaybackSession,
} from "./playbackSession";
import {
  type FetchChunk,
  ProxyEngine,
  type ProxyEngineEvents,
  type ProxyEngineOptions,
  type ProxyPlaybackSnapshot,
  type TrackInfo,
} from "./proxyEngine";
import * as proxyLayout from "./proxyLayout";
import { TransportUnavailableError } from "./transport/transportNode";

const stretch = vi.hoisted(() => ({
  setRate: vi.fn(),
  reset: vi.fn(),
  prepare: vi.fn(),
  dispose: vi.fn(),
}));

vi.mock("./pitchStretchNode", () => ({
  ProxyPitchStretch: class {
    setRate = stretch.setRate;
    reset = stretch.reset;
    prepare = stretch.prepare;
    dispose = stretch.dispose;
  },
}));

vi.mock("./playbackSession", () => ({
  enterPlaybackSession: vi.fn(),
  leavePlaybackSession: vi.fn(),
  releasePlaybackSession: vi.fn(),
}));

const SR = 1000;
const HOST: TrackInfo = { id: "host", gain_db: 0, muted: false };
const GUEST: TrackInfo = { id: "guest", gain_db: 0, muted: false };
const manifest = manifestOf({
  host: descriptor("hhhh", 4, 200, 4),
  guest: descriptor("gggg", 4, 200, 4),
});

function snapshot(over: Partial<ProxyPlaybackSnapshot> = {}) {
  return {
    manifest,
    clipsByTrack: {
      host: [clipRow({ id: "a", source_end: 8, timeline_end: 8 })],
    },
    tracks: [HOST],
    volumeByTrack: {},
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
    ...over,
  } satisfies ProxyPlaybackSnapshot;
}

function decoded(length = 4400): DecodedChunk {
  const data = new Float32Array(length);
  return { length, numberOfChannels: 1, getChannelData: () => data };
}

function makeCtx(sampleRate = SR) {
  const listeners = new Set<() => void>();
  const ctx = {
    sampleRate,
    state: "running",
    currentTime: 0,
    destination: {},
    addEventListener: vi.fn((_type: string, listener: () => void) => {
      listeners.add(listener);
    }),
    removeEventListener: vi.fn((_type: string, listener: () => void) => {
      listeners.delete(listener);
    }),
    createGain: vi.fn(() => ({
      gain: { value: 1 },
      connect: vi.fn(),
      disconnect: vi.fn(),
    })),
    resume: vi.fn(async () => undefined),
    suspend: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
  };
  return {
    ctx,
    audio: ctx as unknown as AudioContext,
    changeState(state: string) {
      ctx.state = state;
      for (const listener of listeners) listener();
    },
    listenerCount: () => listeners.size,
  };
}

interface RigOptions {
  sampleRate?: number;
  throwOn?: readonly string[];
  events?: Partial<ProxyEngineEvents>;
  fetch?: FetchChunk;
  options?: ProxyEngineOptions;
}

function rig(over: RigOptions = {}) {
  const c = makeCtx(over.sampleRate);
  const events: ProxyEngineEvents = {
    onFailure: vi.fn(),
    onEnded: vi.fn(),
    onSinkStopped: vi.fn(),
    onSystemPlay: vi.fn(),
    ...over.events,
  };
  const calls: FakeCall[] = [];
  const created: FakeSignedRateTransport[] = [];
  let open: () => void = () => {};
  let shut: (error: unknown) => void = () => {};
  const gate = new Promise<void>((resolve, reject) => {
    open = resolve;
    shut = reject;
  });
  const fetchChunk: FetchChunk =
    over.fetch ?? (async (ref) => new ArrayBuffer(ref.index + 1));
  const engine = new ProxyEngine(c.audio, fetchChunk, events, {
    decode: async () => decoded(),
    createTransport: (_ctx, ev) =>
      gate.then(() => {
        const t = new FakeSignedRateTransport(ev, calls);
        for (const op of over.throwOn ?? []) t.throwOn.add(op);
        created.push(t);
        return t;
      }),
    ...over.options,
  });
  return {
    ...c,
    engine,
    events,
    calls,
    created,
    shut,
    async up() {
      open();
      await engine.ready;
      return created[0] as FakeSignedRateTransport;
    },
  };
}

function layoutOf(t: FakeSignedRateTransport, nth = 0) {
  const args = t.argsOf("setLayout", nth) as
    | [{ tracks: { id: string; segments: { id: number }[] }[] }]
    | undefined;
  return args?.[0].tracks ?? [];
}

async function started(
  over: RigOptions = {},
  first: ProxyPlaybackSnapshot = snapshot(),
) {
  const r = rig(over);
  r.engine.setSnapshot(first);
  const t = await r.up();
  const ids = layoutOf(t).flatMap((track) => track.segments.map((s) => s.id));
  t.clear();
  return { ...r, t, ids };
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("ProxyEngine layout posting", () => {
  it("sets the table, then gains, bounds and layout, on first and edited snapshots", async () => {
    const r = rig();
    const t = await r.up();
    const original = ChunkSupplier.prototype.setTable;
    vi.spyOn(ChunkSupplier.prototype, "setTable").mockImplementation(function (
      this: ChunkSupplier,
      table,
    ) {
      r.calls.push(["setTable", []]);
      original.call(this, table);
    });
    t.clear();
    r.engine.setSnapshot(snapshot());
    expect(t.ops).toEqual(["setTable", "setGains", "setBounds", "setLayout"]);
    expect(t.argsOf("setBounds")).toEqual([0, 8]);
    const moved = clipRow({
      id: "a",
      source_end: 8,
      timeline_start: 1,
      timeline_end: 9,
    });
    r.engine.setSnapshot(snapshot({ clipsByTrack: { host: [moved] } }));
    expect(t.ops.slice(4)).toEqual([
      "setTable",
      "setGains",
      "setBounds",
      "setLayout",
    ]);
    expect(t.argsOf("setBounds", 1)).toEqual([0, 9]);
  });

  it("serves the segments of the layout from the table it set", async () => {
    const { t, ids } = await started();
    expect(ids).toHaveLength(2);
    for (const id of ids) t.need(id);
    await vi.waitFor(() => expect(t.count("load")).toBe(2));
    expect(t.calls.map(([, a]) => a[0])).toEqual(ids);
  });

  it("posts nothing for a snapshot with the same content", async () => {
    const { engine, t } = await started();
    engine.setSnapshot(snapshot());
    engine.setSnapshot(snapshot({ tracks: [{ ...HOST }] }));
    expect(t.calls).toEqual([]);
  });

  it("moves only gains for solo, listen mute, mute and fader edits", async () => {
    const { engine, t } = await started();
    engine.setSolo({ other: true });
    engine.setListenMute({ host: true });
    engine.setListenMute({});
    engine.setSolo({});
    engine.setSnapshot(snapshot({ tracks: [{ ...HOST, muted: true }] }));
    engine.setSnapshot(snapshot({ tracks: [{ ...HOST, fader_db: -6 }] }));
    expect(new Set(t.ops)).toEqual(new Set(["setGains"]));
    expect(t.count("setGains")).toBe(4);
    expect(t.argsOf("setGains", 0)).toEqual([{ host: 0 }]);
    expect(t.argsOf("setGains", 3)).toEqual([
      { host: expect.closeTo(10 ** (-6 / 20), 6) },
    ]);
  });

  it("keeps segment ids when only the volume envelope changes", async () => {
    const { engine, t, ids } = await started();
    const points = [
      { time: 1, value: 0.5 },
      { time: 2, value: 1 },
    ];
    engine.setSnapshot(snapshot({ volumeByTrack: { host: points } }));
    expect(t.ops).toEqual(["setGains", "setBounds", "setLayout"]);
    expect(layoutOf(t)[0]?.segments.map((s) => s.id)).toEqual(ids);
  });

  it("posts gains before the layout when a track is added", async () => {
    const { engine, t } = await started();
    engine.setSnapshot(snapshot({ tracks: [HOST, GUEST] }));
    expect(t.ops).toEqual(["setGains", "setBounds", "setLayout"]);
    expect(t.argsOf("setGains")).toEqual([{ host: 1, guest: 1 }]);
    expect(layoutOf(t).map((track) => track.id)).toEqual(["host", "guest"]);
  });

  it("bounds the transport by the stored duration and moves only the bounds for an audition end", async () => {
    const r = rig();
    const t = await r.up();
    const base = snapshot({ durationSec: 20 });
    r.engine.setSnapshot(base);
    expect(t.argsOf("setBounds")).toEqual([0, 20]);
    t.clear();
    r.engine.setSnapshot({ ...base, playUntilSec: 5 });
    expect(t.ops).toEqual(["setBounds"]);
    expect(t.argsOf("setBounds")).toEqual([0, 5]);
    t.clear();
    r.engine.setSnapshot({ ...base, playUntilSec: null });
    expect(t.ops).toEqual(["setBounds"]);
    expect(t.argsOf("setBounds")).toEqual([0, 20]);
    const infinite = rig();
    const u = await infinite.up();
    infinite.engine.setSnapshot(snapshot());
    expect(u.argsOf("setBounds")).toEqual([0, 8]);
  });

  it("does not commit the layout key when the build throws", async () => {
    const { engine, t, events } = await started();
    const next = snapshot({ durationSec: 30 });
    const spy = vi
      .spyOn(proxyLayout, "buildProxyLayout")
      .mockImplementationOnce(() => {
        throw new Error("bad manifest");
      });
    engine.setSnapshot(next);
    expect(events.onFailure).toHaveBeenCalledTimes(1);
    engine.setSnapshot(next);
    expect(spy).toHaveBeenCalledTimes(2);
    expect(t.disposed).toBe(true);
  });

  it("replays the audition end as bounds on adoption", async () => {
    const r = rig();
    r.engine.setSnapshot(snapshot({ durationSec: 20 }));
    r.engine.setSnapshot(snapshot({ durationSec: 20, playUntilSec: 5 }));
    const t = await r.up();
    expect(t.argsOf("setBounds")).toEqual([0, 5]);
  });

  it("preserves pitch-stretch state across a live setSnapshot with seekSec at >1x while resetting when paused", async () => {
    const { engine, t } = await started();
    engine.setPlaybackRate(1.5);
    engine.play(2);
    t.clear();
    stretch.reset.mockClear();

    const moved = clipRow({
      id: "a",
      source_end: 8,
      timeline_start: 1,
      timeline_end: 9,
    });
    engine.setSnapshot(snapshot({ clipsByTrack: { host: [moved] } }), {
      seekSec: 3,
    });
    expect(t.ops).toEqual(["setGains", "setBounds", "setLayout", "play"]);
    expect(t.argsOf("setLayout")?.[1]).toEqual({ seekSec: 3 });
    expect(stretch.reset).not.toHaveBeenCalled();

    engine.pause();
    t.clear();
    stretch.reset.mockClear();
    const movedAgain = clipRow({
      id: "a",
      source_end: 8,
      timeline_start: 2,
      timeline_end: 10,
    });
    engine.setSnapshot(snapshot({ clipsByTrack: { host: [movedAgain] } }), {
      seekSec: 4,
    });
    expect(t.ops).toEqual(["setGains", "setBounds", "setLayout"]);
    expect(stretch.reset).toHaveBeenCalledOnce();
  });
});

describe("ProxyEngine creation", () => {
  it("replays the desired state once the transport is ready", async () => {
    const r = rig();
    r.engine.setSnapshot(snapshot());
    r.engine.setPlaybackRate(2);
    r.engine.play(3);
    expect(r.created).toHaveLength(0);
    expect(r.engine.currentTimeSec()).toBe(3);
    const t = await r.up();
    expect(t.ops).toEqual([
      "setGains",
      "setBounds",
      "setLayout",
      "setRate",
      "seek",
      "play",
    ]);
    expect(t.argsOf("seek")).toEqual([3]);
    expect(t.argsOf("setRate")).toEqual([2]);
    expect(await r.engine.ready).toBe(true);
  });

  it("plays nothing when paused before the transport is ready", async () => {
    const r = rig();
    r.engine.play(4);
    expect(r.engine.pause()).toBe(4);
    const t = await r.up();
    expect(t.ops).toEqual(["setRate", "seek"]);
    expect(r.engine.currentTimeSec()).toBe(4);
  });

  it("disposes a transport that arrives after dispose", async () => {
    const r = rig();
    r.engine.dispose();
    const t = await r.up();
    expect(t.disposed).toBe(true);
    expect(await r.engine.ready).toBe(false);
    expect(t.ops).toEqual(["dispose"]);
  });

  it("reports an unavailable transport once and again on every play", async () => {
    const error = new TransportUnavailableError("unsupported");
    const r = rig();
    r.engine.setSnapshot(snapshot());
    r.shut(error);
    expect(await r.engine.ready).toBe(false);
    expect(r.events.onFailure).toHaveBeenCalledTimes(1);
    expect(r.events.onFailure).toHaveBeenCalledWith(error, null);
    expect(r.ctx.suspend).toHaveBeenCalled();
    r.engine.play(0);
    expect(r.events.onFailure).toHaveBeenCalledTimes(1);
    await Promise.resolve();
    expect(r.events.onFailure).toHaveBeenCalledTimes(2);
    expect(r.engine.currentTimeSec()).toBe(0);
  });

  it("goes failed on a transport error and ignores later commands", async () => {
    const { engine, t, events, ctx } = await started();
    engine.play(1);
    t.clear();
    const error = new TransportUnavailableError("processor-fault");
    t.error(error);
    expect(events.onFailure).toHaveBeenCalledWith(error, null);
    expect(ctx.suspend).toHaveBeenCalled();
    expect(leavePlaybackSession).toHaveBeenCalled();
    expect(t.disposed).toBe(true);
    t.clear();
    engine.seek(5);
    engine.setPlaybackRate(2);
    engine.setSnapshot(snapshot({ durationSec: 30 }));
    expect(t.calls).toEqual([]);
  });
});

describe("ProxyEngine playback", () => {
  it("seeks and plays on the transport and takes the playhead from its clock", async () => {
    const { engine, t, ctx } = await started();
    engine.play(2);
    expect(t.ops).toEqual(["seek", "play"]);
    expect(enterPlaybackSession).toHaveBeenCalledTimes(1);
    expect(ctx.resume).toHaveBeenCalledTimes(1);
    t.time = 3.5;
    expect(engine.currentTimeSec()).toBe(3.5);
    expect(engine.pause()).toBe(3.5);
    expect(t.ops.at(-1)).toBe("pause");
    t.time = 9;
    expect(engine.currentTimeSec()).toBe(3.5);
    expect(leavePlaybackSession).toHaveBeenCalled();
  });

  it("restarts at zero when played from the end going forward", async () => {
    const { engine, t } = await started();
    engine.play(8);
    expect(t.argsOf("seek")).toEqual([0]);
  });

  it("restarts at zero after an end edge parked at a fractional frame", async () => {
    const sr = 44100;
    const { engine, t, events } = await started(
      { sampleRate: sr },
      snapshot({ durationSec: 1.504, clipsByTrack: { host: [] } }),
    );
    engine.play(0);
    t.edge("end", t.seq, 1.504 * sr);
    const parked = (1.504 * sr) / sr;
    expect(events.onEnded).toHaveBeenCalledWith(parked, "end");
    engine.play(parked);
    expect(t.argsOf("seek", t.count("seek") - 1)).toEqual([0]);
  });

  it("plays an audition that starts at its own end from there, not from zero", async () => {
    const { engine, t } = await started(
      {},
      snapshot({ durationSec: 20, playUntilSec: 5 }),
    );
    engine.play(5);
    expect(t.argsOf("seek")).toEqual([5]);
  });

  it("restarts at zero from the episode end even when an audition ends sooner", async () => {
    const { engine, t } = await started(
      {},
      snapshot({ durationSec: 20, playUntilSec: 5 }),
    );
    engine.play(20);
    expect(t.argsOf("seek")).toEqual([0]);
  });

  it("plays in reverse from zero without seeking to the end, and the start edge ends it", async () => {
    const { engine, t, events } = await started();
    engine.setPlaybackRate(-1);
    engine.play(0);
    expect(t.argsOf("seek")).toEqual([0]);
    t.edge("start");
    expect(events.onEnded).toHaveBeenCalledWith(0, "start");
    expect(engine.currentTimeSec()).toBe(0);
  });

  it("ends at the stop position on an end edge and pauses", async () => {
    const { engine, t, events } = await started();
    engine.play(1);
    t.time = 7;
    t.edge("end", t.seq, 8 * SR);
    expect(events.onEnded).toHaveBeenCalledWith(8, "end");
    expect(engine.currentTimeSec()).toBe(8);
    expect(t.ops.at(-1)).toBe("pause");
  });

  it("ignores an edge acknowledged before the last seek, rate or play", async () => {
    const { engine, t, events } = await started();
    engine.play(1);
    t.edge("end", t.seq - 1);
    engine.seek(2);
    t.edge("end", t.seq - 1);
    engine.setPlaybackRate(2);
    t.edge("end", t.seq - 1);
    expect(events.onEnded).not.toHaveBeenCalled();
    t.edge("end", t.seq);
    expect(events.onEnded).toHaveBeenCalledTimes(1);
  });

  it("honours an edge that follows a load, and ignores one while paused", async () => {
    const { engine, t, events } = await started();
    t.edge("end");
    expect(events.onEnded).not.toHaveBeenCalled();
    engine.play(1);
    t.load(1, 0, [new Float32Array(1)]);
    t.edge("end", t.seq);
    expect(events.onEnded).toHaveBeenCalledTimes(1);
  });

  it("sends a negative rate to the transport and gives the stretcher 1", async () => {
    const { engine, t } = await started();
    engine.setPlaybackRate(-2);
    expect(t.argsOf("setRate")).toEqual([-2]);
    expect(stretch.setRate).toHaveBeenLastCalledWith(1);
    expect(stretch.reset).toHaveBeenCalled();
    engine.setPlaybackRate(3);
    expect(stretch.setRate).toHaveBeenLastCalledWith(3);
    engine.setPlaybackRate(0.5);
    expect(stretch.setRate).toHaveBeenLastCalledWith(1);
  });

  it("ignores a rate of zero, NaN, infinity or the current rate", async () => {
    const { engine, t } = await started();
    engine.setPlaybackRate(0);
    engine.setPlaybackRate(Number.NaN);
    engine.setPlaybackRate(Number.POSITIVE_INFINITY);
    engine.setPlaybackRate(1);
    expect(t.calls).toEqual([]);
  });

  it("resets the stretcher on a seek", async () => {
    const { engine } = await started();
    stretch.reset.mockClear();
    engine.seek(3);
    expect(stretch.reset).toHaveBeenCalledTimes(1);
  });

  it("reports a missing descriptor once per layout on the next play", async () => {
    const r = rig();
    const t = await r.up();
    const ghost = clipRow({ id: "g", track_id: "ghost", source_end: 2 });
    r.engine.setSnapshot(
      snapshot({
        clipsByTrack: { ...snapshot().clipsByTrack, ghost: [ghost] },
        tracks: [HOST, { id: "ghost", gain_db: 0, muted: false }],
      }),
    );
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.play(0);
    await Promise.resolve();
    expect(r.events.onFailure).toHaveBeenCalledTimes(1);
    expect(t.ops.at(-1)).toBe("pause");
    r.engine.play(0);
    await Promise.resolve();
    expect(r.events.onFailure).toHaveBeenCalledTimes(1);
  });

  it("tells the host when the context leaves running during play", async () => {
    const { engine, events, changeState } = await started();
    engine.play(0);
    await Promise.resolve();
    changeState("suspended");
    expect(events.onSinkStopped).toHaveBeenCalledTimes(1);
    changeState("suspended");
    expect(events.onSinkStopped).toHaveBeenCalledTimes(1);
  });

  it("does not report a stopped sink while a replayed context resume is pending", async () => {
    const { engine, events, changeState, ctx } = await started();
    engine.play(0);
    await Promise.resolve();
    ctx.resume.mockReturnValueOnce(new Promise<undefined>(() => {}));
    engine.play(0);
    changeState("suspended");
    expect(events.onSinkStopped).not.toHaveBeenCalled();
  });

  it("passes OS keep-alive events to the host", async () => {
    const { engine, events } = await started();
    engine.play(0);
    const owner = vi.mocked(enterPlaybackSession).mock.calls[0]?.[0];
    owner?.onSystemPause();
    owner?.onSystemPlay();
    expect(events.onSinkStopped).toHaveBeenCalledTimes(1);
    expect(events.onSystemPlay).toHaveBeenCalledTimes(1);
  });
});

describe("ProxyEngine suspend", () => {
  beforeEach(() => vi.useFakeTimers());

  it("waits for a tick that shows the transport stopped", async () => {
    const { engine, t, ctx } = await started();
    engine.play(1);
    ctx.suspend.mockClear();
    engine.pause();
    expect(ctx.suspend).not.toHaveBeenCalled();
    t.meters([0, 0], ["host"], "stopping");
    expect(ctx.suspend).not.toHaveBeenCalled();
    t.meters([0, 0], ["host"], "parked");
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(500);
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
  });

  it("falls back to a timer when no tick arrives", async () => {
    const { engine, ctx } = await started();
    engine.play(1);
    ctx.suspend.mockClear();
    engine.pause();
    await vi.advanceTimersByTimeAsync(99);
    expect(ctx.suspend).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
  });

  it("is cancelled by play", async () => {
    const { engine, t } = await started();
    engine.play(1);
    const base = vi.getTimerCount();
    t.state = "playing";
    engine.pause();
    expect(vi.getTimerCount()).toBe(base + 1);
    engine.play(1);
    expect(vi.getTimerCount()).toBe(base);
  });

  it("honours the configured fallback", async () => {
    const { engine, ctx } = await started({
      options: { suspendFallbackMs: 30 },
    });
    engine.play(1);
    ctx.suspend.mockClear();
    engine.pause();
    await vi.advanceTimersByTimeAsync(30);
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
  });
});

describe("ProxyEngine meters", () => {
  it("reads left and right per track from the latest tick", async () => {
    const { engine, t } = await started();
    engine.setSnapshot(snapshot({ tracks: [HOST, GUEST] }));
    engine.play(0);
    t.meters([0.5, 0.25, 0.125, 0.0625], ["host", "guest"], "playing");
    const host = engine.readTrackFrame("host");
    const guest = engine.readTrackFrame("guest");
    expect(Array.from(host ?? [])).toEqual([0.5, 0.25]);
    expect(Array.from(guest ?? [])).toEqual([0.125, 0.0625]);
    expect(host).not.toBe(guest);
    expect(engine.readTrackFrame("host")).toBe(host);
  });

  it("returns null when paused, suspended or the track is unknown", async () => {
    const { engine, t, ctx, changeState } = await started();
    t.meters([0.5, 0.25], ["host"], "playing");
    expect(engine.readTrackFrame("host")).toBeNull();
    engine.play(0);
    t.meters([0.5, 0.25], ["host"], "playing");
    expect(engine.readTrackFrame("host")).not.toBeNull();
    expect(engine.readTrackFrame("other")).toBeNull();
    changeState("suspended");
    expect(engine.readTrackFrame("host")).toBeNull();
    ctx.state = "running";
    engine.pause();
    expect(engine.readTrackFrame("host")).toBeNull();
  });
});

describe("ProxyEngine supply", () => {
  it("pauses and reports the raw error and chunk when a chunk gives up while playing", async () => {
    const error = new ApiError("gone", "proxy_generation_unavailable", 404);
    const { engine, t, events, ids } = await started({
      fetch: async () => {
        throw error;
      },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.waitFor(() => expect(events.onFailure).toHaveBeenCalled());
    const [raised, ref] = vi.mocked(events.onFailure).mock.calls[0] ?? [];
    expect(raised).toBe(error);
    expect(ref).toMatchObject({ artifactId: "host", index: 0 });
    expect(t.ops.at(-1)).toBe("pause");
  });

  it("ignores a give-up while paused and refetches on the next play", async () => {
    let failing = true;
    const { engine, t, events, ids } = await started({
      fetch: async (ref) => {
        if (failing) throw new Error("offline");
        return new ArrayBuffer(ref.index + 1);
      },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.waitFor(() => expect(events.onFailure).toHaveBeenCalledTimes(1));
    failing = false;
    engine.play(0);
    t.need(ids[0] as number);
    await vi.waitFor(() => expect(t.count("load")).toBe(1));
    expect(events.onFailure).toHaveBeenCalledTimes(1);
  });

  it("does not report a failure that lands while paused", async () => {
    const { engine, t, events, ids } = await started({
      fetch: async () => {
        throw new Error("offline");
      },
    });
    engine.play(0);
    engine.pause();
    t.need(ids[0] as number);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(events.onFailure).not.toHaveBeenCalled();
  });
});

describe("ProxyEngine fetch stall", () => {
  beforeEach(() => vi.useFakeTimers());

  function stalling() {
    const ios: { signal: AbortSignal; progress(): void }[] = [];
    const fetch: FetchChunk = (_ref, io) => {
      ios.push(io);
      return new Promise<ArrayBuffer>(() => {});
    };
    return { ios, fetch };
  }

  it("aborts a fetch that stops making progress and reports a network error", async () => {
    const s = stalling();
    const { engine, t, events, ids } = await started({
      fetch: s.fetch,
      options: { stallMs: 1000 },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(0);
    expect(s.ios).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(999);
    expect(s.ios[0]?.signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(s.ios[0]?.signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(0);
    const raised = vi.mocked(events.onFailure).mock.calls[0]?.[0];
    expect(raised).toBeInstanceOf(ApiError);
    expect(raised).toMatchObject({ code: "network_error" });
  });

  it.each([
    [true, "host_slow"],
    [false, "network_error"],
  ])(
    "tells a stall from a host that answers (%s) apart as %s",
    async (answers, code) => {
      const s = stalling();
      const { engine, t, events, ids } = await started({
        fetch: s.fetch,
        options: { stallMs: 1000, hostAnswers: async () => answers },
      });
      engine.play(0);
      t.need(ids[0] as number);
      await vi.advanceTimersByTimeAsync(1000);
      const raised = vi.mocked(events.onFailure).mock.calls[0]?.[0];
      expect(raised).toMatchObject({ code });
      expect(s.ios[0]?.signal.aborted).toBe(true);
    },
  );

  it("restarts the stall clock on progress", async () => {
    const s = stalling();
    const { engine, t, ids } = await started({
      fetch: s.fetch,
      options: { stallMs: 1000 },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(900);
    s.ios[0]?.progress();
    await vi.advanceTimersByTimeAsync(900);
    expect(s.ios[0]?.signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(100);
    expect(s.ios[0]?.signal.aborted).toBe(true);
  });

  it("uses fifteen seconds by default", async () => {
    const s = stalling();
    const { engine, t, ids } = await started({ fetch: s.fetch });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(14_999);
    expect(s.ios[0]?.signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(s.ios[0]?.signal.aborted).toBe(true);
  });

  it("aborts every fetch in flight on dispose", async () => {
    const s = stalling();
    const { engine, t, ctx, ids } = await started({ fetch: s.fetch });
    engine.play(0);
    for (const id of ids) t.need(id);
    await vi.advanceTimersByTimeAsync(0);
    expect(s.ios).toHaveLength(2);
    engine.dispose();
    expect(s.ios.every((io) => io.signal.aborted)).toBe(true);
    expect(ctx.close).not.toHaveBeenCalled();
  });

  it("leaves no stall timer armed after dispose", async () => {
    const { engine, t, ids } = await started({
      fetch: () => new Promise<ArrayBuffer>(() => {}),
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(0);
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    engine.dispose();
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(20_000);
  });

  it("settles and clears the timer when fetchChunk throws synchronously", async () => {
    const { engine, t, events, ids } = await started({
      fetch: () => {
        throw new Error("sync");
      },
    });
    engine.play(0);
    const base = vi.getTimerCount();
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(events.onFailure).toHaveBeenCalledTimes(1);
    expect(vi.mocked(events.onFailure).mock.calls[0]?.[0]).toMatchObject({
      message: "sync",
    });
    expect(vi.getTimerCount()).toBe(base);
  });
});

describe("ProxyEngine dispose", () => {
  it("releases everything once and ignores later commands", async () => {
    const { engine, t, ctx, listenerCount } = await started();
    engine.play(1);
    engine.dispose();
    engine.dispose();
    expect(t.disposed).toBe(true);
    expect(stretch.dispose).toHaveBeenCalledTimes(1);
    expect(releasePlaybackSession).toHaveBeenCalledTimes(1);
    expect(ctx.suspend).toHaveBeenCalled();
    expect(ctx.close).not.toHaveBeenCalled();
    expect(listenerCount()).toBe(0);
    t.clear();
    engine.setSnapshot(snapshot());
    engine.play(0);
    engine.seek(2);
    expect(t.calls).toEqual([]);
  });
});

describe("ProxyEngine failure handling", () => {
  it("keeps the live position and disposes the transport on a fault", async () => {
    const { engine, t } = await started();
    engine.play(1);
    t.time = 95;
    t.error(new TransportUnavailableError("processor-fault"));
    expect(engine.pause()).toBe(95);
    expect(engine.currentTimeSec()).toBe(95);
    expect(t.disposed).toBe(true);
  });

  it("disposes a transport whose adoption throws", async () => {
    const r = rig({ throwOn: ["setLayout"] });
    r.engine.setSnapshot(snapshot());
    const t = await r.up();
    expect(t.count("dispose")).toBe(1);
    expect(r.events.onFailure).toHaveBeenCalledTimes(1);
  });

  it("reports a create rejection that is not a transport error as a retryable fault", async () => {
    const r = rig();
    r.shut(new Error("x"));
    expect(await r.engine.ready).toBe(false);
    const [raised] = vi.mocked(r.events.onFailure).mock.calls[0] ?? [];
    expect(raised).toBeInstanceOf(TransportUnavailableError);
    expect(raised).toMatchObject({ reason: "processor-fault" });
    expect((raised as Error).cause).toMatchObject({ message: "x" });
  });

  it("routes a throw from a live setLayout to a retryable failure", async () => {
    const { engine, t, events } = await started();
    t.throwOn.add("setLayout");
    expect(() =>
      engine.setSnapshot(snapshot({ durationSec: 30 })),
    ).not.toThrow();
    expect(events.onFailure).toHaveBeenCalledTimes(1);
    const [raised] = vi.mocked(events.onFailure).mock.calls[0] ?? [];
    expect(raised).toBeInstanceOf(TransportUnavailableError);
    expect(raised).toMatchObject({ reason: "processor-fault" });
    t.clear();
    engine.seek(5);
    engine.setPlaybackRate(2);
    engine.play(1);
    expect(t.calls).toEqual([]);
  });

  it("routes a throw from seek in play and keeps the requested position", async () => {
    const { engine, t, events } = await started();
    t.throwOn.add("seek");
    engine.play(3);
    expect(events.onFailure).toHaveBeenCalledTimes(1);
    expect(engine.currentTimeSec()).toBe(3);
  });

  it("routes throws from seek, rate and gains", async () => {
    const a = await started();
    a.t.throwOn.add("seek");
    a.engine.seek(2);
    expect(a.events.onFailure).toHaveBeenCalledTimes(1);
    const b = await started();
    b.t.throwOn.add("setRate");
    b.engine.setPlaybackRate(2);
    expect(b.events.onFailure).toHaveBeenCalledTimes(1);
    const c = await started();
    c.t.throwOn.add("setGains");
    c.engine.setListenMute({ host: true });
    expect(c.events.onFailure).toHaveBeenCalledTimes(1);
  });

  it("resolves ready with false when onFailure throws", async () => {
    vi.stubGlobal("reportError", vi.fn());
    const r = rig({
      events: {
        onFailure: vi.fn(() => {
          throw new Error("boom");
        }),
      },
    });
    r.shut(new Error("x"));
    expect(await r.engine.ready).toBe(false);
    expect(globalThis.reportError).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });

  it("raises no unhandled rejection when the context refuses to suspend", async () => {
    const { engine, ctx } = await started();
    ctx.suspend.mockRejectedValue(new Error("closed"));
    engine.play(0);
    engine.pause();
    engine.dispose();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
});

describe("ProxyEngine rate", () => {
  it("gives the stretcher the rate the transport runs at", async () => {
    const { engine, t } = await started();
    engine.setPlaybackRate(8);
    expect(t.argsOf("setRate")).toEqual([4]);
    expect(stretch.setRate).toHaveBeenLastCalledWith(4);
    t.clear();
    engine.setPlaybackRate(6);
    expect(t.calls).toEqual([]);
    engine.setPlaybackRate(-8);
    expect(t.argsOf("setRate")).toEqual([-4]);
    expect(stretch.setRate).toHaveBeenLastCalledWith(1);
  });
});

describe("ProxyEngine meter peaks", () => {
  it("serves nothing from a previous session before the first new tick", async () => {
    const { engine, t } = await started();
    engine.play(0);
    t.meters([0.5, 0.5], ["host"], "playing");
    expect(engine.readTrackFrame("host")).not.toBeNull();
    engine.pause();
    engine.play(0);
    expect(engine.readTrackFrame("host")).toBeNull();
    t.meters([0.25, 0.75], ["host"], "playing");
    expect(Array.from(engine.readTrackFrame("host") ?? [])).toEqual([
      0.25, 0.75,
    ]);
  });
});
