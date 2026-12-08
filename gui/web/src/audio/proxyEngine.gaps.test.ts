import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { rig, SR, snapshot, started } from "../test/proxyEngineRig";
import { clipRow } from "../test/proxyFixtures";
import { ApiError } from "../utils/apiError";
import type { DecodedChunk } from "./chunkSupplier";
import { leavePlaybackSession } from "./playbackSession";
import type { FetchChunk } from "./proxyEngine";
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

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function stalling() {
  const ios: { signal: AbortSignal; progress(): void }[] = [];
  const fetch: FetchChunk = (_ref, io) => {
    ios.push(io);
    return new Promise<ArrayBuffer>(() => {});
  };
  return { ios, fetch };
}

function fault() {
  return new TransportUnavailableError("processor-fault");
}

describe("ProxyEngine seek while playing", () => {
  it("seeks and then plays again so a parked or stopped core resumes", async () => {
    const { engine, t } = await started();
    engine.play(1);
    t.clear();
    engine.seek(2);
    expect(t.ops).toEqual(["seek", "play"]);
    expect(t.argsOf("seek")).toEqual([2]);
  });

  it("only seeks while paused", async () => {
    const { engine, t } = await started();
    engine.seek(2);
    expect(t.ops).toEqual(["seek"]);
  });

  it("only seeks after a pause", async () => {
    const { engine, t } = await started();
    engine.play(1);
    engine.pause();
    t.clear();
    engine.seek(3);
    expect(t.ops).toEqual(["seek"]);
  });

  it("accepts the edge that follows the seek and play, and drops one from before", async () => {
    const { engine, t, events } = await started();
    engine.play(7);
    const before = t.seq;
    engine.seek(1);
    t.edge("end", before, 8 * SR);
    expect(events.onEnded).not.toHaveBeenCalled();
    t.edge("end", t.seq, 8 * SR);
    expect(events.onEnded).toHaveBeenCalledWith(8, "end");
  });

  it("reports a throwing play in the seek command as a fault", async () => {
    const { engine, events, t } = await started();
    engine.play(1);
    t.play = () => {
      throw new RangeError("invalid play");
    };
    engine.seek(2);
    expect(events.onFailure).toHaveBeenCalledTimes(1);
  });
});

describe("ProxyEngine paused position", () => {
  it("clamps a paused seek to the bounds", async () => {
    const { engine } = await started();
    engine.seek(-0.5);
    expect(engine.currentTimeSec()).toBe(0);
    engine.seek(99);
    expect(engine.currentTimeSec()).toBe(8);
  });

  it("clamps the position of a play that cannot start before the transport is ready", async () => {
    const r = rig();
    r.engine.setSnapshot(snapshot({ durationSec: 20, playUntilSec: 5 }));
    r.engine.play(7);
    expect(r.engine.currentTimeSec()).toBe(5);
    r.engine.pause();
    expect(r.engine.currentTimeSec()).toBe(5);
  });

  it("re-clamps a paused position when the bounds shrink", async () => {
    const { engine } = await started(
      {},
      snapshot({ durationSec: 20, playUntilSec: null }),
    );
    engine.seek(15);
    expect(engine.currentTimeSec()).toBe(15);
    engine.setSnapshot(snapshot({ durationSec: 20, playUntilSec: 6 }));
    expect(engine.currentTimeSec()).toBe(6);
  });

  it("re-clamps when a new layout shrinks the bounds", async () => {
    const { engine } = await started({}, snapshot({ durationSec: 20 }));
    engine.seek(15);
    engine.setSnapshot(snapshot({ durationSec: 10 }));
    expect(engine.currentTimeSec()).toBe(10);
  });

  it("does not clamp before a snapshot sets the bounds", async () => {
    const r = rig();
    r.engine.seek(5);
    expect(r.engine.currentTimeSec()).toBe(5);
  });
});

describe("ProxyEngine rate while paused", () => {
  it("sets the rate without starting the core", async () => {
    const { engine, t } = await started();
    t.clear();
    engine.setPlaybackRate(-1);
    engine.setPlaybackRate(2);
    expect(t.ops).toEqual(["setRate", "setRate"]);
    expect(t.ops).not.toContain("play");
  });

  it("does not start the core after a pause either", async () => {
    const { engine, t } = await started();
    engine.play(1);
    engine.pause();
    t.clear();
    engine.setPlaybackRate(-1);
    expect(t.ops).not.toContain("play");
  });
});

describe("ProxyEngine play position", () => {
  it("keeps the end position when playing in reverse from the episode end", async () => {
    const { engine, t } = await started();
    engine.setPlaybackRate(-1);
    engine.play(8);
    expect(t.argsOf("seek")).toEqual([8]);
  });

  it("keeps a position a whole frame before the end", async () => {
    const { engine, t } = await started();
    engine.play(8 - 1 / SR);
    expect(t.argsOf("seek")).toEqual([8 - 1 / SR]);
  });

  it("restarts from exactly half a frame before the end", async () => {
    const { engine, t } = await started();
    engine.play(8 - 0.5 / SR);
    expect(t.argsOf("seek")).toEqual([0]);
  });

  it("keeps a seek made before the transport is ready", async () => {
    const r = rig();
    r.engine.setSnapshot(snapshot());
    r.engine.seek(5);
    const t = await r.up();
    expect(t.argsOf("seek")).toEqual([5]);
    expect(t.count("seek")).toBe(1);
  });

  it("ignores an edge acknowledged before the replayed seek and play", async () => {
    const r = rig();
    r.engine.setSnapshot(snapshot());
    r.engine.play(3);
    const t = await r.up();
    t.edge("end", 0, 8 * SR);
    expect(r.events.onEnded).not.toHaveBeenCalled();
    t.edge("end", t.seq, 8 * SR);
    expect(r.events.onEnded).toHaveBeenCalledTimes(1);
  });

  it("resets the stretcher on every play", async () => {
    const { engine } = await started();
    stretch.reset.mockClear();
    engine.play(1);
    expect(stretch.reset).toHaveBeenCalledTimes(1);
  });

  it("serves no peaks from the previous play of a restart", async () => {
    const { engine, t } = await started();
    engine.play(0);
    t.meters([0.5, 0.5], ["host"], "playing");
    expect(engine.readTrackFrame("host")).not.toBeNull();
    engine.play(1);
    expect(engine.readTrackFrame("host")).toBeNull();
  });

  it("serves nothing for a truncated peaks array", async () => {
    const { engine, t } = await started();
    engine.play(0);
    t.meters([0.5], ["host"], "playing");
    expect(engine.readTrackFrame("host")).toBeNull();
  });

  it("posts nothing on a second pause", async () => {
    const { engine, t } = await started();
    engine.play(1);
    engine.pause();
    t.clear();
    engine.pause();
    expect(t.ops).toEqual([]);
  });
});

describe("ProxyEngine layout identity", () => {
  it("rebuilds the layout when only the duration changes", async () => {
    const base = snapshot({ durationSec: 4 });
    const { engine, t } = await started({}, base);
    engine.setSnapshot({ ...base, durationSec: 8 });
    expect(t.count("setLayout")).toBe(1);
    expect(t.argsOf("setBounds")).toEqual([0, 8]);
  });

  it("moves only the bounds when nothing but the audition end changes", async () => {
    const base = snapshot({ durationSec: 20 });
    const { engine, t } = await started({}, base);
    engine.setSnapshot({ ...base, playUntilSec: 6 });
    expect(t.ops).toEqual(["setBounds"]);
  });
});

describe("ProxyEngine fetch cleanup", () => {
  beforeEach(() => vi.useFakeTimers());

  it("aborts the fetches in flight and clears their timers when the engine faults", async () => {
    const s = stalling();
    const { engine, t, ids } = await started({ fetch: s.fetch });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(0);
    expect(s.ios).toHaveLength(1);
    expect(vi.getTimerCount()).toBeGreaterThan(0);
    t.error(fault());
    expect(s.ios[0]?.signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("forgets a settled fetch so a later dispose does not abort it", async () => {
    const signals: AbortSignal[] = [];
    const { engine, t, ids } = await started({
      fetch: async (ref, io) => {
        signals.push(io.signal);
        return new ArrayBuffer(ref.index + 1);
      },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(0);
    expect(t.count("load")).toBeGreaterThan(0);
    engine.dispose();
    expect(signals.length).toBeGreaterThan(0);
    expect(signals.every((signal) => !signal.aborted)).toBe(true);
  });

  it("forgets a fetch that failed so a later dispose does not abort it", async () => {
    const signals: AbortSignal[] = [];
    const { engine, t, ids } = await started({
      fetch: async (_ref, io) => {
        signals.push(io.signal);
        throw new Error("offline");
      },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.advanceTimersByTimeAsync(0);
    engine.dispose();
    expect(signals.length).toBeGreaterThan(0);
    expect(signals.every((signal) => !signal.aborted)).toBe(true);
  });
});

describe("ProxyEngine context state", () => {
  it("does not treat a context that is not running after resume as a running sink", async () => {
    const { engine, ctx, changeState, events } = await started();
    ctx.state = "suspended";
    engine.play(0);
    await Promise.resolve();
    await Promise.resolve();
    changeState("interrupted");
    expect(events.onSinkStopped).not.toHaveBeenCalled();
  });

  it("ignores a resume that settles after a newer play", async () => {
    const { engine, ctx, changeState, events } = await started();
    const settle: (() => void)[] = [];
    ctx.resume.mockImplementation(
      () =>
        new Promise<undefined>((resolve) =>
          settle.push(() => resolve(undefined)),
        ),
    );
    engine.play(0);
    engine.play(0);
    settle[0]?.();
    await Promise.resolve();
    await Promise.resolve();
    changeState("suspended");
    expect(events.onSinkStopped).not.toHaveBeenCalled();
    ctx.state = "running";
    settle[1]?.();
    await Promise.resolve();
    await Promise.resolve();
    changeState("suspended");
    expect(events.onSinkStopped).toHaveBeenCalledTimes(1);
  });

  it("fails retryably when the context refuses to resume", async () => {
    const { engine, ctx, events, t } = await started();
    ctx.resume.mockRejectedValue(
      new DOMException("closed", "InvalidStateError"),
    );
    engine.play(1);
    await vi.waitFor(() => expect(events.onFailure).toHaveBeenCalledTimes(1));
    const [raised] = vi.mocked(events.onFailure).mock.calls[0] ?? [];
    expect(raised).toBeInstanceOf(TransportUnavailableError);
    expect((raised as TransportUnavailableError).reason).toBe(
      "processor-fault",
    );
    expect(t.disposed).toBe(true);
  });

  it("ignores a resume rejection from a play that was superseded or paused", async () => {
    const { engine, ctx, events } = await started();
    let reject: (error: unknown) => void = () => {};
    ctx.resume.mockImplementationOnce(
      () => new Promise<undefined>((_resolve, rej) => (reject = rej)),
    );
    engine.play(0);
    engine.pause();
    reject(new Error("late"));
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(events.onFailure).not.toHaveBeenCalled();
  });

  it("does not fail a newer play when a superseded play's resume rejects", async () => {
    const { engine, ctx, events } = await started();
    let reject: (error: unknown) => void = () => {};
    ctx.resume.mockImplementationOnce(
      () => new Promise<undefined>((_resolve, rej) => (reject = rej)),
    );
    engine.play(0);
    engine.play(1);
    reject(new Error("late"));
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(events.onFailure).not.toHaveBeenCalled();
  });
});

describe("ProxyEngine reports", () => {
  it("does not report a missing descriptor after a dispose in the same tick", async () => {
    const r = rig();
    await r.up();
    const ghost = clipRow({ id: "g", track_id: "ghost", source_end: 2 });
    r.engine.setSnapshot(
      snapshot({
        clipsByTrack: { ...snapshot().clipsByTrack, ghost: [ghost] },
        tracks: [
          { id: "host", gain_db: 0, muted: false },
          { id: "ghost", gain_db: 0, muted: false },
        ],
      }),
    );
    r.engine.play(0);
    r.engine.dispose();
    await Promise.resolve();
    expect(r.events.onFailure).not.toHaveBeenCalled();
  });

  it("does not report a failed engine again when disposed in the same tick as a play", async () => {
    const { engine, t, events } = await started();
    t.error(fault());
    expect(events.onFailure).toHaveBeenCalledTimes(1);
    engine.play(0);
    engine.dispose();
    await Promise.resolve();
    expect(events.onFailure).toHaveBeenCalledTimes(1);
  });

  it("reports a failed engine once per play", async () => {
    const { engine, t, events } = await started();
    t.error(fault());
    engine.play(0);
    await Promise.resolve();
    expect(events.onFailure).toHaveBeenCalledTimes(2);
  });

  it("reports a fault once and tears down once", async () => {
    const { engine, t, events, ctx } = await started();
    engine.play(1);
    ctx.suspend.mockClear();
    vi.mocked(leavePlaybackSession).mockClear();
    t.error(fault());
    t.error(fault());
    expect(events.onFailure).toHaveBeenCalledTimes(1);
    expect(t.count("dispose")).toBe(1);
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
    expect(leavePlaybackSession).toHaveBeenCalledTimes(1);
  });

  it("reports one failure when a command throws after a transport error", async () => {
    const { engine, t, events } = await started({ throwOn: ["seek"] });
    t.error(fault());
    engine.seek(2);
    engine.play(1);
    await Promise.resolve();
    expect(events.onFailure).toHaveBeenCalledTimes(2);
  });

  it("does not report a decode failure that lands after a pause", async () => {
    let fail: (error: unknown) => void = () => {};
    const { engine, t, events, ids } = await started({
      options: {
        decode: () =>
          new Promise<DecodedChunk>((_resolve, reject) => {
            fail = reject;
          }),
      },
    });
    engine.play(0);
    t.need(ids[0] as number);
    await vi.waitFor(() => expect(t.count("play")).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 5));
    engine.pause();
    fail(new Error("bad audio"));
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(events.onFailure).not.toHaveBeenCalled();
  });

  it("does not treat a stopped transport as sounding to the supplier", async () => {
    const { engine, t, events, ids } = await started({
      fetch: async () => {
        throw new ApiError("offline", "network_error", 0);
      },
    });
    engine.play(0);
    t.state = "stopped";
    t.need(ids[0] as number);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(events.onFailure).not.toHaveBeenCalled();
  });
});

describe("ProxyEngine suspend when idle", () => {
  beforeEach(() => vi.useFakeTimers());

  it("suspends at once when the transport is already parked at the pause", async () => {
    const { engine, t, ctx } = await started();
    engine.play(1);
    ctx.suspend.mockClear();
    vi.spyOn(t, "pause").mockImplementation(() => {});
    t.state = "parked";
    engine.pause();
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
  });

  it("suspends at once when the transport is already stopped at the pause", async () => {
    const { engine, t, ctx } = await started();
    engine.play(1);
    ctx.suspend.mockClear();
    vi.spyOn(t, "pause").mockImplementation(() => {});
    t.state = "stopped";
    engine.pause();
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
  });

  it("suspends on a tick that shows the transport stopped", async () => {
    const { engine, t, ctx } = await started();
    engine.play(1);
    ctx.suspend.mockClear();
    engine.pause();
    expect(ctx.suspend).not.toHaveBeenCalled();
    t.meters([0, 0], ["host"], "stopped");
    expect(ctx.suspend).toHaveBeenCalledTimes(1);
  });
});
