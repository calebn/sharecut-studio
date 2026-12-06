import { afterEach, describe, expect, it, vi } from "vitest";
import { at, first, last, recordAt } from "../test/at";
import type { ClipRow } from "../types/project";
import {
  enterPlaybackSession,
  leavePlaybackSession,
  releasePlaybackSession,
} from "./playbackSession";
import { ProxyEngine, type ProxyEngineEvents } from "./proxyEngine";
import type { ImmutableChunkRef, ProxyManifest } from "./proxyMath";

interface FakeSentinel {
  offset: { value: number };
  onended: (() => void) | null;
  stopAt: number | null;
  fired: boolean;
  connect: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
  start: ReturnType<typeof vi.fn>;
  stop: ReturnType<typeof vi.fn>;
}

vi.mock("./playbackSession", () => ({
  enterPlaybackSession: vi.fn(),
  leavePlaybackSession: vi.fn(),
  releasePlaybackSession: vi.fn(),
}));

function engineEvents(
  over: Partial<ProxyEngineEvents> = {},
): ProxyEngineEvents {
  return {
    onFailure: vi.fn(),
    onEnded: vi.fn(),
    onSinkStopped: vi.fn(),
    onSystemPlay: vi.fn(),
    ...over,
  };
}

function makeCtx(decodedFrames?: number) {
  const sentinels: FakeSentinel[] = [];
  const created: Array<{
    start: ReturnType<typeof vi.fn>;
    stop: ReturnType<typeof vi.fn>;
    playbackRate: { value: number };
    buffer: AudioBuffer | null;
    connect: ReturnType<typeof vi.fn>;
    disconnect: ReturnType<typeof vi.fn>;
  }> = [];
  const gains: Array<{
    connect: ReturnType<typeof vi.fn>;
    gain: {
      value: number;
      setTargetAtTime: ReturnType<typeof vi.fn>;
      linearRampToValueAtTime: ReturnType<typeof vi.fn>;
      setValueAtTime: ReturnType<typeof vi.fn>;
    };
  }> = [];
  const stateListeners = new Set<() => void>();
  const ctx = {
    addEventListener: vi.fn((_type: string, listener: () => void) => {
      stateListeners.add(listener);
    }),
    removeEventListener: vi.fn((_type: string, listener: () => void) => {
      stateListeners.delete(listener);
    }),
    createChannelSplitter: vi.fn(() => ({
      connect: vi.fn(),
      disconnect: vi.fn(),
    })),
    createAnalyser: vi.fn(() => ({
      fftSize: 2048,
      connect: vi.fn(),
      disconnect: vi.fn(),
      getFloatTimeDomainData: vi.fn((samples: Float32Array) =>
        samples.fill(0.5),
      ),
    })),
    state: "running",
    currentTime: 0,
    destination: {},
    createGain: () => {
      const gain = {
        gain: {
          value: 1,
          cancelScheduledValues: vi.fn(),
          setValueAtTime: vi.fn(),
          setTargetAtTime: vi.fn(),
          linearRampToValueAtTime: vi.fn(),
        },
        connect: vi.fn(),
        disconnect: vi.fn(),
      };
      gains.push(gain);
      return gain;
    },
    createConstantSource: () => {
      const node: FakeSentinel = {
        offset: { value: 1 },
        onended: null,
        stopAt: null,
        fired: false,
        connect: vi.fn(),
        disconnect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn((when?: number) => {
          node.stopAt = when ?? null;
        }),
      };
      sentinels.push(node);
      return node;
    },
    createBufferSource: () => {
      const source = {
        buffer: null as AudioBuffer | null,
        playbackRate: { value: 1 },
        connect: vi.fn(),
        disconnect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn(),
      };
      created.push(source);
      return source;
    },
    decodeAudioData: vi.fn(
      async (ab: ArrayBuffer) =>
        ({
          length: decodedFrames ?? (ab.byteLength || 48000),
          duration: 1,
          numberOfChannels: 1,
          sampleRate: 48000,
        }) as AudioBuffer,
    ),
    resume: vi.fn(async () => undefined),
    suspend: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
  };
  return {
    ctx: ctx as unknown as AudioContext,
    created,
    sentinels,
    gains,
    decode: ctx.decodeAudioData,
    analysers: ctx.createAnalyser,
    splitter: ctx.createChannelSplitter,
    close: ctx.close,
    suspend: ctx.suspend,
    setState: (state: string) => {
      ctx.state = state;
    },
    /** The browser moving the context to `state` and telling listeners. */
    changeState: (state: string) => {
      ctx.state = state;
      for (const listener of stateListeners) listener();
    },
    listenerCount: () => stateListeners.size,
    setTime: (time: number) => {
      ctx.currentTime = time;
    },
  };
}

describe("ProxyEngine", () => {
  it("lazily taps output gains with separated channels and releases removed tracks", async () => {
    const { ctx, gains, analysers, splitter, close, suspend, setState } =
      makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const manifest: ProxyManifest = {
      revision: "r",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      artifacts: {},
      occurrences: {},
      tracks: {
        host: {
          hash: "x",
          chunk_sec: 60,
          overlap_ms: 0,
          chunk_count: 0,
          duration_sec: 10,
          urls: [],
        },
      },
    };
    engine.setSnapshot({
      manifest,
      clipsByTrack: {},
      tracks: [{ id: "host", gain_db: 6, muted: false }],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    expect(engine.readTrackFrame("host")).toBeNull();
    expect(analysers).not.toHaveBeenCalled();
    engine.play(0);
    expect(engine.readTrackFrame("host")).toBeNull();
    await Promise.resolve();
    analysers.mockImplementationOnce(() => {
      throw new Error("temporary analysis failure");
    });
    expect(engine.readTrackFrame("host")).toBeNull();
    expect(splitter.mock.results[0]?.value.disconnect).toHaveBeenCalledOnce();
    const samples = engine.readTrackFrame("host");
    expect(samples?.length).toBe(4096);
    expect(samples?.[0]).toBe(0.5);
    expect(samples?.[2048]).toBe(0.5);
    expect(analysers).toHaveBeenCalledTimes(3);
    setState("suspended");
    expect(engine.readTrackFrame("host")).toBeNull();
    setState("interrupted");
    expect(engine.readTrackFrame("host")).toBeNull();
    setState("running");
    expect(engine.readTrackFrame("host")?.[0]).toBe(0.5);
    const analyser = analysers.mock.results.find(
      (result) => result.type === "return",
    )?.value;
    analyser?.getFloatTimeDomainData.mockImplementationOnce(() => {
      throw new Error("temporary read failure");
    });
    expect(engine.readTrackFrame("host")).toBeNull();
    expect(engine.readTrackFrame("host")?.[0]).toBe(0.5);
    expect(gains[1]?.gain.value).toBeCloseTo(1.995262);
    const split = splitter.mock.results.at(-1)?.value;
    engine.setSnapshot({
      manifest,
      clipsByTrack: {},
      tracks: [],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    expect(split?.disconnect).toHaveBeenCalledOnce();
    expect(engine.readTrackFrame("host")).toBeNull();
    engine.pause();
    expect(suspend).toHaveBeenCalled();
    engine.dispose();
    expect(close).toHaveBeenCalledOnce();
  });

  it("schedules sources for clips in the window", async () => {
    const { ctx, created } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const manifest: ProxyManifest = {
      revision: "r",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      artifacts: {},
      occurrences: {},
      tracks: {
        host: {
          hash: "abc",
          chunk_sec: 60,
          overlap_ms: 200,
          chunk_count: 1,
          duration_sec: 10,
          urls: ["/c0.mp3"],
        },
      },
    };
    const clips: ClipRow[] = [
      {
        id: "c1",
        track_id: "host",
        source_start: 0,
        source_end: 5,
        timeline_start: 0,
        timeline_end: 5,
        fade_in_ms: 0,
        fade_out_ms: 0,
        join_in_mode: "fade",
        source_id: null,
        source_duration_sec: null,
        recording_key: null,
      },
    ];
    engine.setSnapshot({
      manifest,
      clipsByTrack: { host: clips },
      tracks: [{ id: "host", gain_db: 0, muted: false }],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    engine.play(0);
    await new Promise((r) => setTimeout(r, 20));
    expect(created.length).toBeGreaterThan(0);
    expect(first(created).start).toHaveBeenCalled();
    engine.dispose();
  });

  it("plays each track at its output gain; the saved mute beats solo", () => {
    const manifest: ProxyManifest = {
      revision: "r",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      tracks: {},
      artifacts: {},
      occurrences: {},
    };
    const { ctx, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot({
      manifest,
      clipsByTrack: {},
      tracks: [
        { id: "host", gain_db: -2, fader_db: -4, muted: false },
        { id: "guest", gain_db: 0, muted: true },
        { id: "cohost", gain_db: 0, muted: false },
      ],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    // gains[0] is the master; then one per track, in order.
    const level = () => gains.slice(1).map((g) => g.gain.value);
    expect(level()[0]).toBeCloseTo(10 ** (-6 / 20), 6);
    expect(level().slice(1)).toEqual([0, 1]);

    engine.setSolo({ guest: true });
    expect(level()).toEqual([0, 0, 0]);
    engine.setSolo({ cohost: true });
    expect(level()).toEqual([0, 0, 1]);
    engine.setListenMute({ cohost: true });
    expect(level()).toEqual([0, 0, 0]);
    engine.dispose();
  });

  it("glides a live volume change without rescheduling the audio", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const manifest: ProxyManifest = {
      revision: "r",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      artifacts: {},
      occurrences: {},
      tracks: {
        host: {
          hash: "abc",
          chunk_sec: 60,
          overlap_ms: 200,
          chunk_count: 1,
          duration_sec: 10,
          urls: ["/c0.mp3"],
        },
      },
    };
    const clips = {
      host: [
        {
          id: "c1",
          track_id: "host",
          source_start: 0,
          source_end: 5,
          timeline_start: 0,
          timeline_end: 5,
          fade_in_ms: 0,
          fade_out_ms: 0,
          join_in_mode: "fade" as const,
          source_id: null,
          source_duration_sec: null,
          recording_key: null,
        },
      ],
    };
    engine.setSnapshot({
      manifest,
      clipsByTrack: clips,
      tracks: [{ id: "host", gain_db: 0, muted: false }],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    engine.play(0);
    await new Promise((r) => setTimeout(r, 20));
    const scheduled = created.length;
    expect(scheduled).toBeGreaterThan(0);

    // A full snapshot's fresh but equal clips don't reschedule either.
    engine.setSnapshot({
      manifest,
      clipsByTrack: structuredClone(clips),
      tracks: [{ id: "host", gain_db: 0, fader_db: -6, muted: false }],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(created).toHaveLength(scheduled);
    expect(at(gains, 1).gain.setTargetAtTime).toHaveBeenCalledWith(
      expect.closeTo(10 ** (-6 / 20), 6),
      0,
      expect.any(Number),
    );
    engine.dispose();
  });
  it("anchors rate changes and scales start, catch-up and fades", async () => {
    const { ctx, created, gains, setTime } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const manifest: ProxyManifest = {
      revision: "r",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      artifacts: {},
      occurrences: {},
      tracks: {
        host: {
          hash: "rate",
          chunk_sec: 60,
          overlap_ms: 0,
          chunk_count: 1,
          duration_sec: 20,
          urls: ["u"],
        },
      },
    };
    engine.setSnapshot({
      manifest,
      clipsByTrack: {
        host: [
          {
            id: "c",
            track_id: "host",
            source_start: 0,
            source_end: 10,
            timeline_start: 2,
            timeline_end: 12,
            fade_in_ms: 1000,
            fade_out_ms: 2000,
            join_in_mode: "fade",
            source_id: null,
            source_duration_sec: null,
            recording_key: null,
          },
        ],
      },
      tracks: [{ id: "host", gain_db: 0, muted: false }],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    engine.setPlaybackRate(2);
    engine.play(0);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(at(created, 0).playbackRate.value).toBe(2);
    expect(at(created, 0).start).toHaveBeenCalledWith(1, 0, 10);
    expect(gains.at(-1)?.gain).toBeDefined();
    const clipGain = last(gains).gain;
    expect(clipGain.linearRampToValueAtTime).toHaveBeenCalledWith(1, 1.5);
    expect(clipGain.linearRampToValueAtTime).toHaveBeenCalledWith(0, 6);
    setTime(2);
    expect(engine.currentTimeSec()).toBe(4);
    engine.setPlaybackRate(1.5);
    expect(engine.currentTimeSec()).toBe(4);
    await vi.waitFor(() => expect(created).toHaveLength(2));
    expect(at(created, 1).playbackRate.value).toBe(1.5);
    expect(at(created, 1).start).toHaveBeenCalledWith(2, 2, 8);
    expect(gains.at(-1)?.gain.linearRampToValueAtTime).toHaveBeenCalledWith(
      0,
      expect.closeTo(7.333333333333333, 10),
    );
    setTime(4);
    expect(engine.currentTimeSec()).toBe(7);
    engine.pause();
    setTime(8);
    expect(engine.currentTimeSec()).toBe(7);
  });

  it("an older async schedule cannot stop or replace a newer seek", async () => {
    const { ctx, created } = makeCtx();
    const releases: Array<(buffer: ArrayBuffer) => void> = [];
    const engine = new ProxyEngine(
      ctx,
      () => new Promise((resolve) => releases.push(resolve)),
      engineEvents(),
    );
    const manifest: ProxyManifest = {
      revision: "r",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      artifacts: {},
      occurrences: {},
      tracks: {
        host: {
          hash: "race",
          chunk_sec: 60,
          overlap_ms: 0,
          chunk_count: 1,
          duration_sec: 20,
          urls: ["u"],
        },
      },
    };
    engine.setSnapshot({
      manifest,
      clipsByTrack: {
        host: [
          {
            id: "c",
            track_id: "host",
            source_start: 0,
            source_end: 20,
            timeline_start: 0,
            timeline_end: 20,
            fade_in_ms: 0,
            fade_out_ms: 0,
            join_in_mode: "fade",
            source_id: null,
            source_duration_sec: null,
            recording_key: null,
          },
        ],
      },
      tracks: [{ id: "host", gain_db: 0, muted: false }],
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    engine.play(0);
    engine.seek(5);
    at(releases, 1)(new ArrayBuffer(64));
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(at(created, 0).start).toHaveBeenCalledWith(0, 5, 15);
    at(releases, 0)(new ArrayBuffer(64));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(created).toHaveLength(1);
    expect(at(created, 0).stop).not.toHaveBeenCalled();
    engine.dispose();
    expect(at(created, 0).stop).toHaveBeenCalledOnce();
  });
});

function snapshot(hash = "a".repeat(16), url = "legacy", chunkSec = 60) {
  return {
    manifest: {
      revision: hash,
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      tracks: {
        host: {
          hash,
          chunk_sec: chunkSec,
          overlap_ms: 0,
          chunk_count: 2,
          duration_sec: chunkSec * 2,
          urls: [url, `${url}1`],
        },
      },
      artifacts: {},
      occurrences: {},
    } as ProxyManifest,
    clipsByTrack: {
      host: [
        {
          id: "c",
          track_id: "host",
          source_start: 0,
          source_end: 20,
          timeline_start: 0,
          timeline_end: 20,
          fade_in_ms: 0,
          fade_out_ms: 0,
          join_in_mode: "fade" as const,
          source_id: null,
          source_duration_sec: null,
          recording_key: null,
        },
      ],
    },
    tracks: [{ id: "host", gain_db: 0, muted: false }],
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

describe("ProxyEngine playback session", () => {
  it("does not enter a playback session until the first play", () => {
    vi.mocked(enterPlaybackSession).mockClear();
    const { ctx } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot(snapshot());
    expect(enterPlaybackSession).not.toHaveBeenCalled();
    engine.play(0);
    expect(enterPlaybackSession).toHaveBeenCalledTimes(1);
  });
});

describe("immutable playback snapshots", () => {
  it("replaces a playing artifact at the current position and reuses unchanged bytes", async () => {
    const { ctx, created, setTime } = makeCtx();
    const fetch = vi.fn(async (_ref: ImmutableChunkRef) => new ArrayBuffer(64));
    const engine = new ProxyEngine(ctx, fetch, engineEvents());
    engine.setSnapshot(snapshot());
    engine.play(1);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    setTime(3);
    engine.setSnapshot(snapshot("b".repeat(64), "replacement"));
    expect(at(created, 0).stop).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(created).toHaveLength(2));
    expect(at(created, 1).start).toHaveBeenCalledWith(3, 4, 16);
    expect(fetch.mock.calls.map(([ref]) => ref.url)).toEqual([
      "legacy",
      "replacement",
    ]);
    engine.setSnapshot({
      ...snapshot("b".repeat(64), "replacement"),
      manifest: {
        ...snapshot("b".repeat(64), "replacement").manifest,
        revision: "another-basis",
      },
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    expect(created).toHaveLength(2);
    engine.seek(5);
    await vi.waitFor(() => expect(created).toHaveLength(3));
    expect(fetch).toHaveBeenCalledTimes(2);
    engine.dispose();
  });

  it("does not decode a fetch that finishes after replacement", async () => {
    const { ctx, decode, created } = makeCtx();
    const old = deferred<ArrayBuffer>();
    const fetch = vi.fn((ref: { url: string }) =>
      ref.url === "legacy"
        ? old.promise
        : Promise.resolve(new ArrayBuffer(128)),
    );
    const failure = vi.fn();
    const engine = new ProxyEngine(
      ctx,
      fetch,
      engineEvents({ onFailure: failure, onEnded: vi.fn() }),
    );
    engine.setSnapshot(snapshot());
    engine.play(0);
    engine.setSnapshot(snapshot("b".repeat(64), "replacement"));
    await vi.waitFor(() => expect(created).toHaveLength(1));
    old.resolve(new ArrayBuffer(64));
    await old.promise;
    await Promise.resolve();
    expect(decode).toHaveBeenCalledOnce();
    expect(at(created, 0).buffer?.length).toBe(128);
    expect(at(created, 0).stop).not.toHaveBeenCalled();
    expect(failure).not.toHaveBeenCalled();
    engine.dispose();
  });

  it("does not cache or schedule an obsolete decode even when the immutable key recurs", async () => {
    const { ctx, decode, created } = makeCtx();
    const stale = deferred<AudioBuffer>();
    decode.mockImplementationOnce(() => stale.promise);
    const fetch = vi.fn(async (_ref: ImmutableChunkRef) => new ArrayBuffer(64));
    const engine = new ProxyEngine(ctx, fetch, engineEvents());
    engine.setSnapshot(snapshot());
    engine.play(0);
    await vi.waitFor(() => expect(decode).toHaveBeenCalledOnce());
    engine.setSnapshot(snapshot("b".repeat(64), "replacement"));
    await vi.waitFor(() => expect(created).toHaveLength(1));
    stale.resolve({ length: 999 } as AudioBuffer);
    await stale.promise;
    await Promise.resolve();
    engine.setSnapshot(snapshot());
    await vi.waitFor(() => expect(created).toHaveLength(2));
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(at(created, 1).buffer?.length).toBe(64);
    engine.dispose();
  });

  it("can request the same chunk after a seek while an obsolete fetch is pending", async () => {
    const { ctx, decode, created } = makeCtx();
    const old = deferred<ArrayBuffer>();
    const fetch = vi.fn(
      async (_ref: ImmutableChunkRef) => new ArrayBuffer(128),
    );
    fetch.mockReturnValueOnce(old.promise);
    const engine = new ProxyEngine(ctx, fetch, engineEvents());
    engine.setSnapshot(snapshot());
    engine.play(0);
    expect(fetch).toHaveBeenCalledOnce();

    engine.seek(1);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(fetch).toHaveBeenCalledTimes(2);
    old.resolve(new ArrayBuffer(64));
    await flush();
    expect(decode).toHaveBeenCalledOnce();
    expect(at(created, 0).buffer?.length).toBe(128);
    engine.dispose();
  });

  it("invalidates pending work on pause and ignores obsolete failures", async () => {
    const { ctx, decode, created } = makeCtx();
    const pending = deferred<ArrayBuffer>();
    const failure = vi.fn();
    const engine = new ProxyEngine(
      ctx,
      () => pending.promise,
      engineEvents({ onFailure: failure, onEnded: vi.fn() }),
    );
    engine.setSnapshot(snapshot());
    engine.play(0);
    engine.pause();
    pending.reject(new Error("late failure"));
    await pending.promise.catch(() => undefined);
    await Promise.resolve();
    expect(decode).not.toHaveBeenCalled();
    expect(created).toHaveLength(0);
    expect(failure).not.toHaveBeenCalled();
    engine.dispose();
  });

  it("reports a current decode failure with its immutable reference and stops playback", async () => {
    const { ctx, decode, created, setTime } = makeCtx();
    const failure = vi.fn();
    const error = new Error("invalid audio");
    decode.mockRejectedValueOnce(error);
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onFailure: failure, onEnded: vi.fn() }),
    );
    engine.setSnapshot(snapshot());
    engine.play(2);
    await vi.waitFor(() => expect(failure).toHaveBeenCalledOnce());
    expect(failure).toHaveBeenCalledWith(
      error,
      expect.objectContaining({
        kind: "track",
        hash: "a".repeat(16),
        url: "legacy",
      }),
    );
    setTime(10);
    expect(engine.currentTimeSec()).toBe(2);
    expect(created).toHaveLength(0);
    engine.dispose();
  });

  it("scales a clip by its track's volume envelope, fades riding on it", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const next = snapshot("a".repeat(16), "legacy", 10);
    first(next.clipsByTrack.host).fade_out_ms = 8000;
    engine.setSnapshot({
      ...next,
      volumeByTrack: {
        host: [
          { time: 0, value: 0.5 },
          { time: 20, value: 0.5 },
        ],
      },
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    engine.play(16);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(gains.at(-1)?.gain.setValueAtTime).toHaveBeenCalledWith(0.25, 0);
    expect(gains.at(-1)?.gain.linearRampToValueAtTime).toHaveBeenCalledWith(
      0,
      4,
    );
    engine.dispose();
  });

  it("holds the level before an envelope step and jumps at it", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot({
      ...snapshot("a".repeat(16), "legacy", 10),
      volumeByTrack: {
        host: [
          { time: 13, value: 1 },
          { time: 13, value: 0.5 },
          { time: 15, value: 0.5 },
        ],
      },
      playUntilSec: null,
      durationSec: Number.POSITIVE_INFINITY,
    });
    engine.play(11);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    const ramps = vi.mocked(gains.at(-1)!.gain.linearRampToValueAtTime).mock
      .calls;
    expect(ramps).toContainEqual([1, expect.closeTo(2, 4)]);
    expect(ramps).toContainEqual([0.5, expect.closeTo(2, 4)]);
    expect(ramps.findIndex(([value]) => value === 1)).toBeLessThan(
      ramps.findIndex(([value]) => value === 0.5),
    );
    engine.dispose();
  });

  it("plays a clip through the track of the lane it sits on", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const next = snapshot("a".repeat(16), "legacy", 30);
    Object.assign(first(next.clipsByTrack.host), {
      track_id: "guest",
      origin_track_id: "host",
    });
    next.tracks = [
      { id: "host", gain_db: 0, muted: false },
      { id: "guest", gain_db: 0, muted: true },
    ];
    engine.setSnapshot(next);
    engine.play(1);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    const hostTrack = at(gains, 1);
    const guestTrack = at(gains, 2);
    const clipGain = at(gains, 3);
    expect(clipGain.connect).toHaveBeenCalledWith(guestTrack);
    expect(clipGain.connect).not.toHaveBeenCalledWith(hostTrack);
    engine.dispose();
  });

  it("ramps down over a mute region, holds silent, and back up", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const next = snapshot("a".repeat(16), "legacy", 30);
    Object.assign(first(next.clipsByTrack.host), {
      mute_regions: [
        { start_s: 12, end_s: 14, fade_out_ms: 100, fade_in_ms: 100 },
      ],
    });
    engine.setSnapshot(next);
    engine.play(11);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    const ramps = vi.mocked(gains.at(-1)!.gain.linearRampToValueAtTime).mock
      .calls;
    expect(ramps).toContainEqual([1, expect.closeTo(1, 4)]);
    expect(ramps).toContainEqual([
      expect.closeTo(0, 4),
      expect.closeTo(1.1, 4),
    ]);
    expect(ramps).toContainEqual([
      expect.closeTo(0, 4),
      expect.closeTo(2.9, 4),
    ]);
    expect(ramps).toContainEqual([1, expect.closeTo(3, 4)]);
    engine.dispose();
  });

  it("continues the absolute fade across chunks and a seek instead of restarting it", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const next = snapshot("a".repeat(16), "legacy", 10);
    first(next.clipsByTrack.host).fade_in_ms = 15000;
    first(next.clipsByTrack.host).fade_out_ms = 8000;
    engine.setSnapshot(next);
    engine.play(11);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(at(created, 0).start).toHaveBeenCalledWith(0, 1, 9);
    expect(gains.at(-1)?.gain.setValueAtTime).toHaveBeenCalledWith(1, 0);
    expect(gains.at(-1)?.gain.linearRampToValueAtTime).toHaveBeenCalledWith(
      0,
      9,
    );
    engine.seek(16);
    await vi.waitFor(() => expect(created).toHaveLength(2));
    expect(gains.at(-1)?.gain.setValueAtTime).toHaveBeenCalledWith(0.5, 0);
    engine.dispose();
  });

  it("connects variant bytes through one clip gain and the supplied output gain once", async () => {
    const { ctx, created, gains } = makeCtx();
    const engine = new ProxyEngine(
      ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const next = snapshot();
    const id = "b".repeat(64);
    next.manifest = {
      ...next.manifest,
      tracks: {},
      artifacts: {
        [id]: { ...recordAt(next.manifest.tracks, "host"), hash: id },
      },
      occurrences: {
        c: { artifactId: id, outputTrackId: "host", bakesMutes: true },
      },
    };
    at(next.tracks, 0).gain_db = -6;
    engine.setSnapshot(next);
    engine.play(0);
    await vi.waitFor(() => expect(created).toHaveLength(1));
    expect(at(created, 0).connect).toHaveBeenCalledExactlyOnceWith(
      at(gains, 2),
    );
    expect(at(gains, 2).connect).toHaveBeenCalledExactlyOnceWith(at(gains, 1));
    expect(at(gains, 1).gain.value).toBeCloseTo(10 ** (-6 / 20));
    expect(engine.readTrackFrame("host")?.[0]).toBe(0.5);
    engine.dispose();
  });
});

async function flush(): Promise<void> {
  for (let i = 0; i < 60; i += 1) await Promise.resolve();
}

/** Moves the audio clock to `time` and delivers each sentinel `ended` that came due, oldest first. */
async function advanceTo(
  handle: ReturnType<typeof makeCtx>,
  time: number,
): Promise<void> {
  handle.setTime(time);
  for (;;) {
    const due = handle.sentinels
      .filter(
        (node) =>
          !node.fired &&
          node.onended !== null &&
          node.stopAt !== null &&
          node.stopAt <= time,
      )
      .sort((a, b) => (a.stopAt ?? 0) - (b.stopAt ?? 0))[0];
    if (!due) break;
    due.fired = true;
    due.onended?.();
    await flush();
  }
  await flush();
}

function soundingAt(
  created: ReturnType<typeof makeCtx>["created"],
  ctxTime: number,
  rate: number,
): number {
  return created.filter(({ start, stop }) => {
    const [when, , duration] = start.mock.calls[0] ?? [];
    return (
      stop.mock.calls.length === 0 &&
      when <= ctxTime &&
      ctxTime < when + duration / rate
    );
  }).length;
}

const hashOf = (id: string) => id.padEnd(16, "0");

function episode(durationSec: number, chunkSec = 60, trackIds = ["host"]) {
  const chunkCount = Math.ceil(durationSec / chunkSec);
  const tracks: Record<string, ProxyManifest["tracks"][string]> = {};
  const clipsByTrack: Record<string, ClipRow[]> = {};
  for (const id of trackIds) {
    tracks[id] = {
      hash: hashOf(id),
      chunk_sec: chunkSec,
      overlap_ms: 200,
      chunk_count: chunkCount,
      duration_sec: durationSec,
      urls: Array.from({ length: chunkCount }, (_, i) => `${id}/c${i}`),
    };
    clipsByTrack[id] = [
      {
        id: `clip-${id}`,
        track_id: id,
        source_start: 0,
        source_end: durationSec,
        timeline_start: 0,
        timeline_end: durationSec,
        fade_in_ms: 0,
        fade_out_ms: 0,
        join_in_mode: "fade",
        source_id: null,
        source_duration_sec: null,
        recording_key: null,
      },
    ];
  }
  return {
    manifest: {
      revision: "long",
      project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
      tracks,
      artifacts: {},
      occurrences: {},
    } as ProxyManifest,
    clipsByTrack,
    tracks: trackIds.map((id) => ({ id, gain_db: 0, muted: false })),
    durationSec,
    playUntilSec: null,
  };
}

it.each([
  { rate: 1, started: 118, deadline: 120 },
  { rate: 2, started: 125, deadline: 127 },
])(
  "stops a regular listen at $deadline s when an extension started at $started s hangs at $rate x",
  async ({ rate, started, deadline }) => {
    const handle = makeCtx();
    const hung = deferred<ArrayBuffer>();
    const fetchChunk = vi.fn((ref: ImmutableChunkRef) =>
      ref.index === 2 ? hung.promise : Promise.resolve(new ArrayBuffer(64)),
    );
    const onFailure = vi.fn();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      fetchChunk,
      engineEvents({ onFailure, onEnded }),
    );
    try {
      engine.setSnapshot(episode(400));
      engine.setPlaybackRate(rate);
      engine.play(0);
      await flush();
      await advanceTo(handle, started / rate);
      expect(
        fetchChunk.mock.calls.filter(([ref]) => ref.index === 2),
      ).toHaveLength(1);
      await advanceTo(handle, (deadline - 0.5) / rate);
      expect(onFailure).not.toHaveBeenCalled();
      await advanceTo(handle, deadline / rate);
      expect(onFailure).toHaveBeenCalledExactlyOnceWith(
        expect.any(Error),
        null,
      );
      expect(engine.currentTimeSec()).toBe(deadline);
      expect(onEnded).not.toHaveBeenCalled();

      const sourceCount = handle.created.length;
      hung.resolve(new ArrayBuffer(64));
      await flush();
      await advanceTo(handle, (deadline + 5) / rate);
      expect(handle.created).toHaveLength(sourceCount);
      expect(onFailure).toHaveBeenCalledOnce();
      expect(engine.currentTimeSec()).toBe(deadline);
      expect(onEnded).not.toHaveBeenCalled();
    } finally {
      engine.dispose();
    }
  },
);

describe("audition audio-clock bounds", () => {
  it.each([
    { durationSec: 60, playUntilSec: null, at: 60, end: 60 },
    { durationSec: 60, playUntilSec: 90, at: 60, end: 60 },
    { durationSec: Infinity, playUntilSec: 20, at: 20, end: 20 },
    { durationSec: Infinity, playUntilSec: null, at: 61, end: null },
  ])(
    "arbitrates rejection at $at with duration $durationSec and bound $playUntilSec",
    async ({ durationSec, playUntilSec, at, end }) => {
      const handle = makeCtx();
      const gate = deferred<ArrayBuffer>();
      const events = engineEvents();
      const engine = new ProxyEngine(handle.ctx, () => gate.promise, events);
      try {
        engine.setSnapshot({ ...episode(60), durationSec, playUntilSec });
        engine.play(0);
        await flush();
        handle.setTime(at);
        const error = new Error("pending endpoint fetch failed");
        gate.reject(error);
        await flush();
        if (end === null) {
          expect(events.onFailure).toHaveBeenCalledExactlyOnceWith(
            error,
            expect.objectContaining({ index: 0 }),
          );
          expect(events.onEnded).not.toHaveBeenCalled();
        } else {
          expect(events.onEnded).toHaveBeenCalledExactlyOnceWith(end);
          expect(events.onFailure).not.toHaveBeenCalled();
        }
        expect(engine.currentTimeSec()).toBe(end ?? at);
        expect(handle.created).toHaveLength(0);
      } finally {
        engine.dispose();
      }
    },
  );

  it.each(
    ["initial", "extension"].flatMap((window) =>
      ["before", "at"].map((timing) => ({ window, timing })),
    ),
  )(
    "arbitrates $window scheduler exception $timing the bound",
    async ({ window, timing }) => {
      const handle = makeCtx();
      const events = engineEvents();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        events,
      );
      const error = new Error("audio source allocation failed");
      const bound = window === "initial" ? 20 : 200;
      const at = timing === "at" ? bound : bound - 0.25;
      const allocation = vi.spyOn(handle.ctx, "createConstantSource");
      const failAllocation = () => {
        handle.setTime(at);
        throw error;
      };
      try {
        engine.setSnapshot({ ...episode(400), playUntilSec: bound });
        if (window === "initial")
          allocation.mockImplementationOnce(failAllocation);
        engine.play(0);
        await flush();
        if (window === "extension") {
          allocation.mockImplementationOnce(failAllocation);
          await advanceTo(handle, 75);
        }
        expect(handle.ctx.currentTime).toBe(at);
        if (timing === "at") {
          expect(events.onEnded).toHaveBeenCalledExactlyOnceWith(bound);
          expect(events.onFailure).not.toHaveBeenCalled();
        } else {
          expect(events.onFailure).toHaveBeenCalledExactlyOnceWith(error, null);
          expect(events.onEnded).not.toHaveBeenCalled();
        }
        const count = handle.created.length;
        await advanceTo(handle, bound + 10);
        expect(handle.created).toHaveLength(count);
        expect(soundingAt(handle.created, bound + 10, 1)).toBe(0);
        expect(events.onEnded).toHaveBeenCalledTimes(timing === "at" ? 1 : 0);
        expect(events.onFailure).toHaveBeenCalledTimes(
          timing === "before" ? 1 : 0,
        );
      } finally {
        allocation.mockRestore();
        engine.dispose();
      }
    },
  );

  it.each(
    ["fetch", "decode"].flatMap((stage) =>
      ["pause and replay", "seek", "rate", "snapshot"].map((transition) => ({
        stage,
        transition,
      })),
    ),
  )(
    "ignores obsolete $stage rejection after $transition while replacement playback is active",
    async ({ stage, transition }) => {
      const handle = makeCtx();
      const fetchGate = deferred<ArrayBuffer>();
      const decodeGate = deferred<AudioBuffer>();
      const fetchChunk = vi.fn(async () => new ArrayBuffer(64));
      if (stage === "fetch")
        fetchChunk.mockImplementationOnce(() => fetchGate.promise);
      else handle.decode.mockImplementationOnce(() => decodeGate.promise);
      const events = engineEvents();
      const engine = new ProxyEngine(handle.ctx, fetchChunk, events);
      const bounded = { ...episode(60), playUntilSec: 20 };
      try {
        engine.setSnapshot(bounded);
        engine.play(0);
        await flush();
        if (stage === "decode") expect(handle.decode).toHaveBeenCalledOnce();
        handle.setTime(5);
        if (transition === "pause and replay") {
          engine.pause();
          engine.play(5);
        } else if (transition === "seek") engine.seek(5);
        else if (transition === "rate") engine.setPlaybackRate(2);
        else engine.setSnapshot({ ...bounded, playUntilSec: 40 });
        await flush();
        expect(engine.readTrackFrame("host")).not.toBeNull();
        const count = handle.created.length;
        const error = new Error("obsolete chunk failed");
        if (stage === "fetch") fetchGate.reject(error);
        else decodeGate.reject(error);
        await flush();
        handle.setTime(6);
        expect(engine.currentTimeSec()).toBe(transition === "rate" ? 7 : 6);
        expect(engine.readTrackFrame("host")).not.toBeNull();
        expect(handle.created).toHaveLength(count);
        expect(events.onFailure).not.toHaveBeenCalled();
        expect(events.onEnded).not.toHaveBeenCalled();
      } finally {
        engine.dispose();
      }
    },
  );

  it.each(["before", "rejections first", "terminal first"])(
    "settles concurrent failures once with %s",
    async (order) => {
      const handle = makeCtx();
      const gates = [deferred<ArrayBuffer>(), deferred<ArrayBuffer>()];
      const fetchChunk = vi.fn(
        (ref: ImmutableChunkRef) => at(gates, ref.index).promise,
      );
      const events = engineEvents();
      const engine = new ProxyEngine(handle.ctx, fetchChunk, events);
      try {
        engine.setSnapshot({ ...episode(120), playUntilSec: 100 });
        engine.play(0);
        await flush();
        expect(fetchChunk.mock.calls.map(([ref]) => ref.index)).toEqual([0, 1]);
        const terminalEvent = handle.sentinels.at(-1)?.onended;
        expect(terminalEvent).toBeTypeOf("function");
        handle.setTime(order === "before" ? 99.75 : 100);
        if (order === "terminal first") terminalEvent?.();
        const error = new Error("first pending chunk failed");
        at(gates, 0).reject(error);
        await flush();
        if (order === "before") {
          expect(events.onFailure).toHaveBeenCalledExactlyOnceWith(
            error,
            expect.objectContaining({ index: 0 }),
          );
          expect(events.onEnded).not.toHaveBeenCalled();
        } else {
          expect(events.onEnded).toHaveBeenCalledExactlyOnceWith(100);
          expect(events.onFailure).not.toHaveBeenCalled();
        }
        at(gates, 1).reject(new Error("second pending chunk failed"));
        await flush();
        terminalEvent?.();
        await advanceTo(handle, 110);
        expect(events.onFailure).toHaveBeenCalledTimes(
          order === "before" ? 1 : 0,
        );
        expect(events.onEnded).toHaveBeenCalledTimes(
          order === "before" ? 0 : 1,
        );
        expect(handle.created).toHaveLength(0);
        expect(engine.readTrackFrame("host")).toBeNull();
      } finally {
        engine.dispose();
      }
    },
  );

  it.each(
    ["initial", "extension"].flatMap((window) =>
      ["fetch", "decode"].flatMap((stage) =>
        [1, 4].flatMap((rate) =>
          ["before", "after"].map((timing) => ({
            window,
            stage,
            rate,
            timing,
          })),
        ),
      ),
    ),
  )(
    "handles $window $stage rejection $timing the bound at $rate x before terminal event delivery",
    async ({ window, stage, rate, timing }) => {
      const handle = makeCtx();
      const fetchGate = deferred<ArrayBuffer>();
      const decodeGate = deferred<AudioBuffer>();
      const decode = handle.decode.getMockImplementation();
      if (!decode) throw new Error("Missing decoder fixture");
      handle.decode.mockImplementation((bytes) =>
        bytes.byteLength === 128 ? decodeGate.promise : decode(bytes),
      );
      const pendingIndex = window === "initial" ? 0 : 2;
      const bound = window === "initial" ? 20 : 200;
      const start = window === "initial" ? 10 : 0;
      const fetchChunk = vi.fn((ref: ImmutableChunkRef) =>
        ref.index === pendingIndex
          ? stage === "fetch"
            ? fetchGate.promise
            : Promise.resolve(new ArrayBuffer(128))
          : Promise.resolve(new ArrayBuffer(64)),
      );
      const onEnded = vi.fn();
      const onFailure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onEnded, onFailure }),
      );
      try {
        engine.setSnapshot({
          ...episode(window === "initial" ? 60 : 400),
          playUntilSec: bound,
        });
        engine.setPlaybackRate(rate);
        engine.play(start);
        await flush();
        if (window === "extension") await advanceTo(handle, 75 / rate);
        expect(
          fetchChunk.mock.calls.filter(([ref]) => ref.index === pendingIndex),
        ).toHaveLength(1);
        if (stage === "decode")
          expect(
            handle.decode.mock.calls.some(
              ([bytes]) => bytes.byteLength === 128,
            ),
          ).toBe(true);
        const timelineSec = timing === "after" ? bound + 1 : bound - 0.25;
        const ctxSec = (timelineSec - start) / rate;
        handle.setTime(ctxSec);
        expect(engine.currentTimeSec()).toBe(Math.min(timelineSec, bound));
        expect(onEnded).not.toHaveBeenCalled();
        expect(onFailure).not.toHaveBeenCalled();
        const terminalEvent = handle.sentinels.findLast(
          (node) => node.onended !== null,
        )?.onended;
        if (!terminalEvent) throw new Error("Missing pending terminal event");
        const sourceCount = handle.created.length;
        const error = new Error("pending chunk failed");
        if (stage === "fetch") fetchGate.reject(error);
        else decodeGate.reject(error);
        await flush();
        expect.soft(handle.created).toHaveLength(sourceCount);
        expect.soft(soundingAt(handle.created, ctxSec, rate)).toBe(0);
        expect.soft(engine.readTrackFrame("host")).toBeNull();
        if (timing === "after") {
          expect.soft(onEnded).toHaveBeenCalledExactlyOnceWith(bound);
          expect.soft(onFailure).not.toHaveBeenCalled();
          expect.soft(engine.currentTimeSec()).toBe(bound);
        } else {
          expect
            .soft(onFailure)
            .toHaveBeenCalledExactlyOnceWith(
              error,
              expect.objectContaining({ index: pendingIndex }),
            );
          expect.soft(onEnded).not.toHaveBeenCalled();
        }
        terminalEvent();
        await flush();
        await advanceTo(handle, (bound + 10 - start) / rate);
        expect.soft(handle.created).toHaveLength(sourceCount);
        expect
          .soft(soundingAt(handle.created, handle.ctx.currentTime, rate))
          .toBe(0);
        if (timing === "after") {
          expect.soft(onEnded).toHaveBeenCalledExactlyOnceWith(bound);
          expect.soft(onFailure).not.toHaveBeenCalled();
        } else {
          expect
            .soft(onFailure)
            .toHaveBeenCalledExactlyOnceWith(
              error,
              expect.objectContaining({ index: pendingIndex }),
            );
          expect.soft(onEnded).not.toHaveBeenCalled();
        }
      } finally {
        engine.dispose();
      }
    },
  );

  it.each(
    ["fetch", "decode"].flatMap((stage) =>
      [1, 4].flatMap((rate) =>
        ["resolve", "reject"].map((settlement) => ({
          stage,
          rate,
          settlement,
        })),
      ),
    ),
  )(
    "ends once at a later bound while extension $stage is pending at $rate x, then ignores its $settlement",
    async ({ stage, rate, settlement }) => {
      const handle = makeCtx();
      const fetchGate = deferred<ArrayBuffer>();
      const decodeGate = deferred<AudioBuffer>();
      const decode = handle.decode.getMockImplementation();
      if (!decode) throw new Error("Missing decoder fixture");
      handle.decode.mockImplementation((bytes) =>
        bytes.byteLength === 128 ? decodeGate.promise : decode(bytes),
      );
      const fetchChunk = vi.fn((ref: ImmutableChunkRef) =>
        ref.index === 2
          ? stage === "fetch"
            ? fetchGate.promise
            : Promise.resolve(new ArrayBuffer(128))
          : Promise.resolve(new ArrayBuffer(64)),
      );
      const onEnded = vi.fn();
      const onFailure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onEnded, onFailure }),
      );
      engine.setSnapshot({ ...episode(400), playUntilSec: 200 });
      engine.setPlaybackRate(rate);
      engine.play(0);
      await flush();
      await advanceTo(handle, 75 / rate);
      expect(
        fetchChunk.mock.calls.filter(([ref]) => ref.index === 2),
      ).toHaveLength(1);
      if (stage === "decode")
        expect(
          handle.decode.mock.calls.some(([bytes]) => bytes.byteLength === 128),
        ).toBe(true);
      await advanceTo(handle, 200 / rate);
      expect(onEnded).toHaveBeenCalledExactlyOnceWith(200);
      expect(engine.currentTimeSec()).toBe(200);
      expect(engine.readTrackFrame("host")).toBeNull();
      const sourceCount = handle.created.length;
      const error = new Error("late extension failure");
      if (stage === "fetch") {
        if (settlement === "resolve") fetchGate.resolve(new ArrayBuffer(64));
        else fetchGate.reject(error);
      } else {
        if (settlement === "resolve")
          decodeGate.resolve(await decode(new ArrayBuffer(64)));
        else decodeGate.reject(error);
      }
      await flush();
      await advanceTo(handle, 220 / rate);
      expect(handle.created).toHaveLength(sourceCount);
      expect(onEnded).toHaveBeenCalledExactlyOnceWith(200);
      expect(onFailure).not.toHaveBeenCalled();
      expect(
        fetchChunk.mock.calls.filter(([ref]) => ref.index === 2),
      ).toHaveLength(1);
      engine.dispose();
    },
  );

  it("ends at the bound while a fetch from an extension started inside the give-up margin hangs", async () => {
    const handle = makeCtx();
    const hung = deferred<ArrayBuffer>();
    const fetchChunk = vi.fn((ref: ImmutableChunkRef) =>
      ref.index === 2 ? hung.promise : Promise.resolve(new ArrayBuffer(64)),
    );
    const onEnded = vi.fn();
    const onFailure = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      fetchChunk,
      engineEvents({ onEnded, onFailure }),
    );
    engine.setSnapshot({ ...episode(400), playUntilSec: 150 });
    engine.play(0);
    await flush();
    await advanceTo(handle, 118);
    expect(
      fetchChunk.mock.calls.filter(([ref]) => ref.index === 2),
    ).toHaveLength(1);
    await advanceTo(handle, 125);
    expect(onFailure).not.toHaveBeenCalled();
    expect(onEnded).not.toHaveBeenCalled();
    await advanceTo(handle, 150);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(150);
    expect(onFailure).not.toHaveBeenCalled();
    engine.dispose();
  });

  it("ends at the bound without fetching when play starts past it", async () => {
    const handle = makeCtx();
    const fetchChunk = vi.fn(async () => new ArrayBuffer(64));
    const onEnded = vi.fn();
    const onFailure = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      fetchChunk,
      engineEvents({ onEnded, onFailure }),
    );
    engine.setSnapshot({ ...episode(60), playUntilSec: 20 });
    engine.play(30);
    await flush();
    expect(fetchChunk).not.toHaveBeenCalled();
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(20);
    expect(onFailure).not.toHaveBeenCalled();
    expect(handle.created).toHaveLength(0);
    engine.dispose();
  });

  it("reports a hung extension fetch at the give-up point before a later bound", async () => {
    const handle = makeCtx();
    const hung = deferred<ArrayBuffer>();
    const fetchChunk = vi.fn((ref: ImmutableChunkRef) =>
      ref.index === 2 ? hung.promise : Promise.resolve(new ArrayBuffer(64)),
    );
    const onEnded = vi.fn();
    const onFailure = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      fetchChunk,
      engineEvents({ onEnded, onFailure }),
    );
    engine.setSnapshot({ ...episode(400), playUntilSec: 200 });
    engine.play(0);
    await flush();
    await advanceTo(handle, 75);
    await advanceTo(handle, 115);
    expect(onFailure).toHaveBeenCalledExactlyOnceWith(expect.any(Error), null);
    expect(onEnded).not.toHaveBeenCalled();
    await advanceTo(handle, 210);
    expect(onFailure).toHaveBeenCalledOnce();
    expect(onEnded).not.toHaveBeenCalled();
    engine.dispose();
  });

  it.each([1, 4])(
    "cuts a straddling source at the bound at %ix before ended delivery",
    async (rate) => {
      const handle = makeCtx();
      const onEnded = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents({ onEnded }),
      );
      const bounded = { ...episode(60), playUntilSec: 20 };
      engine.setSnapshot(bounded);
      engine.setPlaybackRate(rate);
      engine.play(10);
      await flush();
      expect(handle.created).toHaveLength(1);
      expect(handle.created[0]?.start).toHaveBeenCalledWith(0, 10, 50);
      expect(handle.created[0]?.stop).toHaveBeenCalledWith(10 / rate);
      handle.setTime(11 / rate);
      expect(onEnded).not.toHaveBeenCalled();
      expect(engine.currentTimeSec()).toBe(20);
      await advanceTo(handle, 11 / rate);
      expect(onEnded).toHaveBeenCalledExactlyOnceWith(20);
      engine.dispose();
    },
  );

  it.each([null, 40])(
    "continues from the old bound when a withheld end is replaced with %s",
    async (playUntilSec) => {
      const handle = makeCtx();
      const onEnded = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents({ onEnded }),
      );
      engine.setSnapshot({ ...episode(60), playUntilSec: 20 });
      engine.play(10);
      await flush();
      const oldEnded = handle.sentinels.at(-1)?.onended;
      expect(oldEnded).toBeTypeOf("function");
      handle.setTime(15);
      expect(engine.currentTimeSec()).toBe(20);
      expect(onEnded).not.toHaveBeenCalled();

      engine.setSnapshot({ ...episode(60), playUntilSec });
      expect(engine.currentTimeSec()).toBe(20);
      await flush();
      expect(handle.created.at(-1)?.start).toHaveBeenCalledWith(15, 20, 40);
      oldEnded?.();
      await flush();
      expect(onEnded).not.toHaveBeenCalled();
      expect(engine.currentTimeSec()).toBe(20);
      await advanceTo(handle, 16);
      expect(engine.currentTimeSec()).toBe(21);
      await advanceTo(handle, 15 + (playUntilSec ?? 60) - 20);
      expect(onEnded).toHaveBeenCalledExactlyOnceWith(playUntilSec ?? 60);
      engine.dispose();
    },
  );

  it("keeps the original clip envelope while cutting its audible tail", async () => {
    const handle = makeCtx();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    const bounded = { ...episode(60), playUntilSec: 20 };
    first(recordAt(bounded.clipsByTrack, "host")).fade_out_ms = 10000;
    engine.setSnapshot(bounded);
    engine.play(10);
    await flush();
    expect(handle.gains[2]?.gain.linearRampToValueAtTime).toHaveBeenCalledWith(
      1,
      40,
    );
    expect(handle.gains[2]?.gain.linearRampToValueAtTime).toHaveBeenCalledWith(
      0,
      50,
    );
    expect(handle.created[0]?.stop).toHaveBeenCalledWith(10);
    engine.dispose();
  });

  it.each([
    { clipEnd: 12, duration: 30, bound: 20, end: 20 },
    { clipEnd: 25, duration: 10, bound: 30, end: 25 },
    { clipEnd: 12, duration: 15, bound: 20, end: 15 },
  ])(
    "ends at $end with clip tail $clipEnd and stored duration $duration",
    async ({ clipEnd, duration, bound, end }) => {
      const handle = makeCtx();
      const onEnded = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents({ onEnded }),
      );
      engine.setSnapshot({
        ...episode(clipEnd),
        durationSec: duration,
        playUntilSec: bound,
      });
      engine.play(10);
      await flush();
      await advanceTo(handle, end - 10);
      expect(onEnded).toHaveBeenCalledExactlyOnceWith(end);
      engine.dispose();
    },
  );

  it("preserves a replacement audition when its new bound precedes the old position", async () => {
    const handle = makeCtx();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onEnded }),
    );
    engine.setSnapshot({ ...episode(60), playUntilSec: 40 });
    engine.play(30);
    await flush();
    const oldEnded = handle.sentinels.at(-1)?.onended;
    handle.setTime(5);
    engine.setSnapshot({ ...episode(60), playUntilSec: 20 });
    expect(onEnded).not.toHaveBeenCalled();
    engine.seek(10);
    oldEnded?.();
    await flush();
    expect(onEnded).not.toHaveBeenCalled();
    expect(engine.currentTimeSec()).toBe(10);
    await advanceTo(handle, 15);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(20);
    engine.dispose();
  });

  it("restores the full episode after clearing a bound and reanchors a live rate change", async () => {
    const handle = makeCtx();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onEnded }),
    );
    engine.setSnapshot({ ...episode(60), playUntilSec: 20 });
    engine.play(10);
    await flush();
    handle.setTime(2);
    engine.setPlaybackRate(4);
    await flush();
    expect(handle.created.at(-1)?.stop).toHaveBeenCalledWith(4);
    engine.setSnapshot({ ...episode(60), playUntilSec: null });
    await flush();
    await advanceTo(handle, 5);
    expect(engine.currentTimeSec()).toBe(24);
    expect(onEnded).not.toHaveBeenCalled();
    await advanceTo(handle, 14);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(60);
    engine.dispose();
  });

  it("does not start audio when initial decode settles after a withheld terminal event", async () => {
    const handle = makeCtx();
    const pending = deferred<AudioBuffer>();
    handle.decode.mockReturnValueOnce(pending.promise);
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onEnded }),
    );
    engine.setSnapshot({ ...episode(60), playUntilSec: 20 });
    engine.play(10);
    await flush();
    handle.setTime(11);
    const buffer = await handle.decode.getMockImplementation()?.(
      new ArrayBuffer(64),
    );
    if (!buffer) throw new Error("Missing decoded fixture");
    pending.resolve(buffer);
    await flush();
    expect(handle.created).toHaveLength(0);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(20);
    engine.dispose();
  });

  it("arms completion before the initial chunk finishes decoding", async () => {
    const handle = makeCtx();
    const pending = deferred<ArrayBuffer>();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      () => pending.promise,
      engineEvents({ onEnded }),
    );
    const bounded = { ...episode(60), playUntilSec: 20 };
    engine.setSnapshot(bounded);
    engine.play(10);
    await advanceTo(handle, 10);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(20);
    pending.resolve(new ArrayBuffer(64));
    await flush();
    expect(handle.created).toHaveLength(0);
    engine.dispose();
  });
});

describe("playing a timeline longer than the first window", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([1, 4])(
    "keeps exactly one source sounding to the end of a 400 s clip at %ix",
    async (rate) => {
      const handle = makeCtx();
      const fetchChunk = vi.fn(async () => new ArrayBuffer(64));
      const engine = new ProxyEngine(handle.ctx, fetchChunk, engineEvents());
      engine.setSnapshot(episode(400));
      engine.setPlaybackRate(rate);
      engine.play(0);
      await flush();
      for (let ctxSec = 1; ctxSec + 0.5 < 400 / rate; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
        expect(
          soundingAt(handle.created, ctxSec + 0.5, rate),
          `sources sounding at ctx ${ctxSec + 0.5} s (timeline ${(ctxSec + 0.5) * rate} s)`,
        ).toBe(1);
      }
      expect(handle.created).toHaveLength(7);
      expect(
        new Set(handle.created.map(({ start }) => at(start.mock.calls, 0)[0]))
          .size,
      ).toBe(7);
      expect(fetchChunk).toHaveBeenCalledTimes(7);
      engine.dispose();
    },
  );

  it("ends the episode from the audio clock without a frame callback", async () => {
    vi.stubGlobal("requestAnimationFrame", () => {
      throw new Error("the engine must not use requestAnimationFrame");
    });
    const handle = makeCtx();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onFailure: vi.fn(), onEnded: onEnded }),
    );
    engine.setSnapshot(episode(130));
    engine.play(0);
    await flush();
    for (let ctxSec = 1; ctxSec < 130; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    expect(onEnded).not.toHaveBeenCalled();
    await advanceTo(handle, 130);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(130);
    expect(handle.suspend).toHaveBeenCalled();
    const sourcesAtEnd = handle.created.length;
    await advanceTo(handle, 140);
    expect(engine.currentTimeSec()).toBe(130);
    expect(handle.created).toHaveLength(sourcesAtEnd);
    expect(engine.readTrackFrame("host")).toBeNull();
    expect(onEnded).toHaveBeenCalledTimes(1);
    engine.dispose();
  });

  it("abuts the next batch to the slice that straddles the old edge and starts that slice once", async () => {
    const handle = makeCtx();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot(episode(250, 50));
    engine.play(0);
    await flush();
    for (let ctxSec = 1; ctxSec <= 200; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    const starts = handle.created.map(({ start }) => at(start.mock.calls, 0));
    expect(starts.map(([when]) => when)).toEqual([0, 50, 100, 150, 200]);
    for (let i = 1; i < starts.length; i += 1) {
      const [previousWhen, , previousDuration] = at(starts, i - 1);
      expect(
        Math.abs(previousWhen + previousDuration - at(starts, i)[0]),
      ).toBeLessThan(1e-9);
    }
    engine.dispose();
  });

  describe("with a manifest that lags the clips", () => {
    function lagBehind(snapshot: ReturnType<typeof episode>): void {
      (snapshot.manifest as { tracks: ProxyManifest["tracks"] }).tracks = {};
    }

    it("reports the failure on play and still suspends and leaves the session", async () => {
      const handle = makeCtx();
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents({ onFailure: failure }),
      );
      const snapshot = episode(400);
      lagBehind(snapshot);
      engine.setSnapshot(snapshot);
      vi.mocked(leavePlaybackSession).mockClear();
      engine.play(0);
      await flush();
      expect(failure).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({
          message: "Missing proxy descriptor for occurrence",
        }),
        null,
      );
      expect(handle.suspend).toHaveBeenCalled();
      expect(leavePlaybackSession).toHaveBeenCalled();
      engine.dispose();
    });

    it("pauses without throwing and suspends", async () => {
      const handle = makeCtx();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents(),
      );
      const snapshot = episode(400);
      engine.setSnapshot(snapshot);
      engine.play(0);
      await flush();
      lagBehind(snapshot);
      vi.mocked(leavePlaybackSession).mockClear();
      expect(() => engine.pause()).not.toThrow();
      expect(handle.suspend).toHaveBeenCalled();
      expect(leavePlaybackSession).toHaveBeenCalled();
      engine.dispose();
    });

    it("disposes without throwing and closes the context", async () => {
      const handle = makeCtx();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents(),
      );
      const snapshot = episode(400);
      engine.setSnapshot(snapshot);
      engine.play(0);
      await flush();
      lagBehind(snapshot);
      expect(() => engine.dispose()).not.toThrow();
      expect(handle.close).toHaveBeenCalledOnce();
    });

    it("keeps pumping without throwing", async () => {
      const handle = makeCtx();
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents({ onFailure: failure }),
      );
      const snapshot = episode(400);
      engine.setSnapshot(snapshot);
      engine.play(0);
      await flush();
      lagBehind(snapshot);
      const unhandled = vi.fn();
      process.on("unhandledRejection", unhandled);
      try {
        await expect(advanceTo(handle, 10)).resolves.toBeUndefined();
        await flush();
      } finally {
        process.off("unhandledRejection", unhandled);
      }
      expect(unhandled).not.toHaveBeenCalled();
      engine.dispose();
    });
  });

  describe("while an extension is still fetching", () => {
    async function playUntilExtensionPending(rate = 1) {
      const handle = makeCtx();
      const gate = deferred<ArrayBuffer>();
      const fetchChunk = vi.fn((ref: ImmutableChunkRef) =>
        ref.index === 2 ? gate.promise : Promise.resolve(new ArrayBuffer(64)),
      );
      const failure = vi.fn();
      const onEnded = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onFailure: failure, onEnded: onEnded }),
      );
      engine.setSnapshot(episode(400));
      engine.setPlaybackRate(rate);
      engine.play(0);
      await flush();
      for (let ctxSec = 1; ctxSec <= 75; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
      }
      expect(fetchChunk.mock.calls.some(([ref]) => ref.index === 2)).toBe(true);
      return { handle, engine, gate, failure, onEnded };
    }

    it("places nothing from the extension after a seek", async () => {
      const { handle, engine, gate, failure, onEnded } =
        await playUntilExtensionPending();
      engine.seek(300);
      await flush();
      const created = handle.created.length;
      gate.resolve(new ArrayBuffer(64));
      await flush();
      expect(handle.created).toHaveLength(created);
      for (let ctxSec = 76; ctxSec < 75 + 99; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
        expect(
          soundingAt(handle.created, ctxSec + 0.5, 1),
          `sources sounding at ctx ${ctxSec + 0.5} s`,
        ).toBe(1);
      }
      expect(failure).not.toHaveBeenCalled();
      expect(onEnded).not.toHaveBeenCalled();
      engine.dispose();
    });

    it("places nothing from the extension after a pause", async () => {
      const { handle, engine, gate, failure, onEnded } =
        await playUntilExtensionPending();
      const created = handle.created.length;
      engine.pause();
      gate.resolve(new ArrayBuffer(64));
      await flush();
      await advanceTo(handle, 200);
      expect(handle.created).toHaveLength(created);
      expect(engine.readTrackFrame("host")).toBeNull();
      expect(failure).not.toHaveBeenCalled();
      expect(onEnded).not.toHaveBeenCalled();
      engine.dispose();
    });

    it("places nothing from the extension after a rate change, which reschedules on its own", async () => {
      const { handle, engine, gate, failure, onEnded } =
        await playUntilExtensionPending();
      engine.setPlaybackRate(2);
      gate.resolve(new ArrayBuffer(64));
      await flush();
      const live = handle.created.filter(
        ({ stop }) => stop.mock.calls.length === 0,
      );
      expect(
        new Set(live.map(({ start }) => at(start.mock.calls, 0)[1])).size,
      ).toBe(live.length);
      expect(soundingAt(handle.created, 76.5, 2)).toBe(1);
      expect(failure).not.toHaveBeenCalled();
      expect(onEnded).not.toHaveBeenCalled();
      engine.dispose();
    });

    it("retries the extension's failed fetch and stops everything once when the sound is nearly out", async () => {
      const { handle, engine, gate, failure, onEnded } =
        await playUntilExtensionPending();
      const error = new TypeError("Failed to fetch");
      expect(soundingAt(handle.created, 75.5, 1)).toBe(1);
      gate.reject(error);
      await flush();
      expect(failure).not.toHaveBeenCalled();
      expect(soundingAt(handle.created, 75.5, 1)).toBe(1);
      for (let ctxSec = 76; ctxSec <= 130; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
      }
      expect(failure).toHaveBeenCalledExactlyOnceWith(
        error,
        expect.objectContaining({ index: 2 }),
      );
      expect(soundingAt(handle.created, 120.5, 1)).toBe(0);
      const created = handle.created.length;
      await advanceTo(handle, 200);
      expect(handle.created).toHaveLength(created);
      expect(engine.currentTimeSec()).toBe(115);
      expect(onEnded).not.toHaveBeenCalled();
      engine.dispose();
    });

    it("reports once at the give-up point when the extension's fetch never settles", async () => {
      const { handle, engine, failure, onEnded } =
        await playUntilExtensionPending();
      for (let ctxSec = 76; ctxSec <= 114; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
      }
      expect(failure).not.toHaveBeenCalled();
      await advanceTo(handle, 115);
      expect(failure).toHaveBeenCalledExactlyOnceWith(expect.any(Error), null);
      await advanceTo(handle, 200);
      expect(failure).toHaveBeenCalledTimes(1);
      expect(engine.currentTimeSec()).toBe(115);
      expect(onEnded).not.toHaveBeenCalled();
      engine.dispose();
    });

    it.each([
      ["pause", (engine: ProxyEngine) => engine.pause()],
      ["seek", (engine: ProxyEngine) => engine.seek(300)],
      ["rate change", (engine: ProxyEngine) => engine.setPlaybackRate(2)],
    ])(
      "leaves nothing late after a %s while the extension's fetch hangs",
      async (_name, interrupt) => {
        const { handle, engine, failure } = await playUntilExtensionPending();
        interrupt(engine);
        await flush();
        const reports = failure.mock.calls.length;
        for (let ctxSec = 76; ctxSec <= 140; ctxSec += 1) {
          await advanceTo(handle, ctxSec);
        }
        expect(failure).toHaveBeenCalledTimes(reports);
        engine.dispose();
      },
    );
  });

  describe("when a chunk fetch fails during an extension", () => {
    const RETRY_GIVE_UP_SEC = 5;
    const FIRST_WINDOW_END_SEC = 120;
    const FLAKY_CHUNK_INDEX = 2;
    const SEEK_FAIL_FROM_INDEX = 5;
    const FIRST_CHUNK_INDEX = 0;

    afterEach(() => {
      vi.useRealTimers();
    });

    async function playWithFlakyChunk(failures: number) {
      vi.useFakeTimers();
      const handle = makeCtx();
      let attempts = 0;
      const fetchChunk = vi.fn(async (ref: ImmutableChunkRef) => {
        if (ref.index === FLAKY_CHUNK_INDEX) {
          attempts += 1;
          if (attempts <= failures) throw new TypeError("Failed to fetch");
        }
        return new ArrayBuffer(64);
      });
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onFailure: failure }),
      );
      engine.setSnapshot(episode(400));
      engine.play(0);
      await flush();
      for (let ctxSec = 1; ctxSec <= 75; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
      }
      return { handle, engine, fetchChunk, failure };
    }

    async function tick(handle: ReturnType<typeof makeCtx>, ctxSec: number) {
      await vi.advanceTimersByTimeAsync(1000);
      await advanceTo(handle, ctxSec);
    }

    it("keeps playing and places the retried slice on time after two failed attempts", async () => {
      const { handle, engine, failure } = await playWithFlakyChunk(2);
      for (let ctxSec = 76; ctxSec <= 190; ctxSec += 1) {
        await tick(handle, ctxSec);
        expect(failure).not.toHaveBeenCalled();
        expect(
          soundingAt(handle.created, ctxSec + 0.5, 1),
          `sources sounding at ctx ${ctxSec + 0.5} s`,
        ).toBe(1);
      }
      expect(handle.suspend).not.toHaveBeenCalled();
      expect(engine.currentTimeSec()).toBe(190);
      const retried = handle.created
        .map(({ start }) => at(start.mock.calls, 0))
        .filter(([when]) => when === FIRST_WINDOW_END_SEC);
      expect(retried).toHaveLength(1);
      expect(at(retried, 0)[2]).toBe(60);
      engine.dispose();
    });

    it.each([0, -1, Number.NaN, Number.POSITIVE_INFINITY])(
      "keeps the current playback clock and retry when given rate %s",
      async (rate) => {
        const { handle, engine, fetchChunk, failure } =
          await playWithFlakyChunk(2);
        await tick(handle, 76);
        const attempts = () =>
          fetchChunk.mock.calls.filter(
            ([ref]) => ref.index === FLAKY_CHUNK_INDEX,
          );
        expect(attempts().length).toBeGreaterThan(0);
        expect(failure).not.toHaveBeenCalled();
        try {
          engine.setPlaybackRate(rate);
          handle.setTime(77);
          expect(engine.currentTimeSec()).toBe(77);
          for (let ctxSec = 78; ctxSec <= 141; ctxSec += 1) {
            await tick(handle, ctxSec);
            expect(soundingAt(handle.created, ctxSec + 0.5, 1)).toBe(1);
          }
          expect(attempts()).toHaveLength(3);
          expect(failure).not.toHaveBeenCalled();
        } finally {
          engine.dispose();
        }
      },
    );

    it("replaces a pending retry when an edit removes the unavailable audio", async () => {
      const { handle, engine, fetchChunk, failure } = await playWithFlakyChunk(
        Number.POSITIVE_INFINITY,
      );
      await tick(handle, 76);
      const attempts = () =>
        fetchChunk.mock.calls.filter(
          ([ref]) => ref.index === FLAKY_CHUNK_INDEX,
        );
      const attemptsBeforeEdit = attempts().length;
      expect(attemptsBeforeEdit).toBeGreaterThan(0);
      expect(failure).not.toHaveBeenCalled();
      const sourcesBeforeEdit = handle.created.length;

      const edited = episode(400);
      const clip = first(recordAt(edited.clipsByTrack, "host"));
      const cutStart = FIRST_WINDOW_END_SEC - 60;
      const cutEnd = FIRST_WINDOW_END_SEC + 60;
      const editedEnd = edited.durationSec - (cutEnd - cutStart);
      edited.clipsByTrack.host = [
        {
          ...clip,
          source_end: cutStart,
          timeline_end: cutStart,
        },
        {
          ...clip,
          id: "after-cut",
          source_start: cutEnd,
          timeline_start: cutStart,
          timeline_end: editedEnd,
        },
      ];
      engine.setSnapshot({ ...edited, durationSec: editedEnd });
      await flush();
      expect(
        handle.created
          .slice(sourcesBeforeEdit)
          .some(({ start }) => at(start.mock.calls, 0)[0] === 76),
      ).toBe(true);
      for (let ctxSec = 77; ctxSec <= 140; ctxSec += 1) {
        await tick(handle, ctxSec);
        expect(soundingAt(handle.created, ctxSec + 0.5, 1)).toBe(1);
      }
      expect(attempts()).toHaveLength(attemptsBeforeEdit);
      expect(failure).not.toHaveBeenCalled();
      expect(engine.currentTimeSec()).toBe(140);
      engine.dispose();
    });

    it("reports a chunk that keeps failing once, near the end of the scheduled sound", async () => {
      const { handle, engine, failure } = await playWithFlakyChunk(
        Number.POSITIVE_INFINITY,
      );
      let reportedAtCtxSec: number | null = null;
      for (let ctxSec = 76; ctxSec <= 140; ctxSec += 1) {
        await tick(handle, ctxSec);
        if (reportedAtCtxSec === null && failure.mock.calls.length > 0)
          reportedAtCtxSec = ctxSec;
      }
      expect(failure).toHaveBeenCalledExactlyOnceWith(
        expect.any(TypeError),
        expect.objectContaining({ index: FLAKY_CHUNK_INDEX }),
      );
      expect(reportedAtCtxSec).toBeGreaterThanOrEqual(
        FIRST_WINDOW_END_SEC - RETRY_GIVE_UP_SEC,
      );
      expect(reportedAtCtxSec).toBeLessThanOrEqual(FIRST_WINDOW_END_SEC);
      expect(engine.currentTimeSec()).toBeGreaterThanOrEqual(
        FIRST_WINDOW_END_SEC - RETRY_GIVE_UP_SEC,
      );
      expect(engine.currentTimeSec()).toBeLessThanOrEqual(FIRST_WINDOW_END_SEC);
      expect(soundingAt(handle.created, 120.5, 1)).toBe(0);
      engine.dispose();
    });

    const STEP_SEC = 0.25;

    /** Plays at `rate` with the flaky chunk always failing, stepping the audio clock finely enough to see each attempt. */
    async function playWithDeadChunk(rate: number, untilTimelineSec: number) {
      vi.useFakeTimers();
      const handle = makeCtx();
      const attempts: Array<{ timelineSec: number }> = [];
      const requested: number[] = [];
      let engine: ProxyEngine | null = null;
      const fetchChunk = vi.fn(async (ref: ImmutableChunkRef) => {
        if (ref.index === FLAKY_CHUNK_INDEX) {
          attempts.push({ timelineSec: engine?.currentTimeSec() ?? 0 });
          throw new TypeError("Failed to fetch");
        }
        requested.push(ref.index);
        return new ArrayBuffer(64);
      });
      let failedAtTimelineSec: number | null = null;
      const failure = vi.fn(() => {
        failedAtTimelineSec = engine?.currentTimeSec() ?? null;
      });
      engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onFailure: failure }),
      );
      engine.setSnapshot(episode(400));
      engine.setPlaybackRate(rate);
      engine.play(0);
      await flush();
      const maxSteps = Math.ceil(untilTimelineSec / (rate * STEP_SEC));
      let steps = 0;
      while (
        steps < maxSteps &&
        engine.currentTimeSec() < untilTimelineSec &&
        failedAtTimelineSec === null
      ) {
        steps += 1;
        await vi.advanceTimersByTimeAsync(STEP_SEC * 1000);
        await advanceTo(handle, steps * STEP_SEC);
      }
      const reachedTimelineSec = engine.currentTimeSec();
      const reachedTarget =
        Number.isFinite(reachedTimelineSec) &&
        reachedTimelineSec >= untilTimelineSec;
      if (failedAtTimelineSec === null && !reachedTarget) {
        engine.dispose();
        throw new Error(
          `Retry simulation at ${rate}x stopped on step ${steps} at ${reachedTimelineSec} s without reaching ${untilTimelineSec} s or reporting failure`,
        );
      }
      return { engine, attempts, requested, failedAtTimelineSec };
    }

    function gapsOf(attempts: Array<{ timelineSec: number }>): number[] {
      return attempts
        .slice(1)
        .map((a, i) => a.timelineSec - at(attempts, i).timelineSec);
    }

    it("retries after 1 s, 2 s, then every 4 s while plenty of sound is left", async () => {
      const { engine, attempts, failedAtTimelineSec } = await playWithDeadChunk(
        1,
        FIRST_WINDOW_END_SEC - 2 * RETRY_GIVE_UP_SEC,
      );
      expect(failedAtTimelineSec).toBeNull();
      expect(gapsOf(attempts).slice(0, 4)).toEqual([1, 2, 4, 4]);
      engine.dispose();
    });

    it.each([0.5, 2])(
      "scales the backoff and the give-up point with the playback rate (%s x)",
      async (rate) => {
        const { engine, attempts, failedAtTimelineSec } =
          await playWithDeadChunk(rate, FIRST_WINDOW_END_SEC);
        const gaps = gapsOf(attempts);
        expect(gaps.slice(0, 4)).toEqual([1, 2, 4, 4].map((s) => s * rate));
        expect(failedAtTimelineSec).toBe(
          FIRST_WINDOW_END_SEC - RETRY_GIVE_UP_SEC * rate,
        );
        engine.dispose();
      },
    );

    it("asks a retry for the same chunks as the first attempt", async () => {
      const { engine, attempts, requested } = await playWithDeadChunk(
        1,
        FIRST_WINDOW_END_SEC - 2 * RETRY_GIVE_UP_SEC,
      );
      expect(attempts.length).toBeGreaterThan(2);
      // The first attempt's batch is chunks 0-3; a retry must neither widen it
      // nor shrink it so far that a chunk already fetched is asked for again.
      expect(requested.toSorted((a, b) => a - b)).toEqual([0, 1, 3]);
      engine.dispose();
    });

    it("keeps the still-downloading sibling of a failed chunk through the retry", async () => {
      vi.useFakeTimers();
      const handle = makeCtx();
      const sibling = deferred<ArrayBuffer>();
      let attempts = 0;
      const fetchChunk = vi.fn(async (ref: ImmutableChunkRef) => {
        if (ref.index === FLAKY_CHUNK_INDEX) {
          attempts += 1;
          if (attempts === 1) throw new TypeError("Failed to fetch");
        }
        if (ref.index === FLAKY_CHUNK_INDEX + 1) return sibling.promise;
        return new ArrayBuffer(64);
      });
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onFailure: failure }),
      );
      engine.setSnapshot(episode(400));
      engine.play(0);
      await flush();
      for (let ctxSec = 1; ctxSec <= 75; ctxSec += 1)
        await advanceTo(handle, ctxSec);
      expect(attempts).toBe(1);

      await tick(handle, 76);
      expect(attempts).toBe(2);
      const siblingRequests = fetchChunk.mock.calls.filter(
        ([ref]) => ref.index === FLAKY_CHUNK_INDEX + 1,
      ).length;
      sibling.resolve(new ArrayBuffer(64));
      await flush();
      expect(siblingRequests).toBe(1);
      expect(handle.decode).toHaveBeenCalledTimes(4);
      expect(soundingAt(handle.created, 130, 1)).toBe(1);
      expect(failure).not.toHaveBeenCalled();
      engine.dispose();
    });

    it("reports a chunk that fails to decode at once, without retrying", async () => {
      vi.useFakeTimers();
      const handle = makeCtx();
      const decodeError = new EvalError("Unable to decode audio data");
      handle.decode.mockImplementation(async (ab: ArrayBuffer) => {
        if (ab.byteLength === 99) throw decodeError;
        return {
          length: 48000,
          duration: 1,
          numberOfChannels: 1,
          sampleRate: 48000,
        } as AudioBuffer;
      });
      const fetchChunk = vi.fn(
        async (ref: ImmutableChunkRef) =>
          new ArrayBuffer(ref.index === FLAKY_CHUNK_INDEX ? 99 : 64),
      );
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        fetchChunk,
        engineEvents({ onFailure: failure }),
      );
      engine.setSnapshot(episode(400));
      engine.play(0);
      await flush();
      for (let ctxSec = 1; ctxSec <= 80; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
      }
      await tick(handle, 81);
      expect(failure).toHaveBeenCalledExactlyOnceWith(
        decodeError,
        expect.objectContaining({ index: FLAKY_CHUNK_INDEX }),
      );
      expect(
        fetchChunk.mock.calls.filter(
          ([ref]) => ref.index === FLAKY_CHUNK_INDEX,
        ),
      ).toHaveLength(1);
      engine.dispose();
    });

    it("reports a failing first schedule at once", async () => {
      vi.useFakeTimers();
      const handle = makeCtx();
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => {
          throw new TypeError("Failed to fetch");
        },
        engineEvents({ onFailure: failure }),
      );
      engine.setSnapshot(episode(400));
      engine.play(0);
      await flush();
      expect(failure).toHaveBeenCalledExactlyOnceWith(
        expect.any(TypeError),
        expect.objectContaining({ index: FIRST_CHUNK_INDEX }),
      );
      expect(handle.created).toHaveLength(0);
      engine.dispose();
    });

    it("reports a failing seek schedule at once", async () => {
      vi.useFakeTimers();
      const handle = makeCtx();
      const failure = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async (ref) => {
          if (ref.index >= SEEK_FAIL_FROM_INDEX)
            throw new TypeError("Failed to fetch");
          return new ArrayBuffer(64);
        },
        engineEvents({ onFailure: failure }),
      );
      engine.setSnapshot(episode(400));
      engine.play(0);
      await flush();
      expect(failure).not.toHaveBeenCalled();
      engine.seek(300);
      await flush();
      expect(failure).toHaveBeenCalledExactlyOnceWith(
        expect.any(TypeError),
        expect.objectContaining({ index: SEEK_FAIL_FROM_INDEX }),
      );
      engine.dispose();
    });

    it.each([
      ["pause", (engine: ProxyEngine) => engine.pause()],
      ["seek", (engine: ProxyEngine) => engine.seek(300)],
    ])(
      "leaves nothing late after a %s while the retry waits",
      async (_name, interrupt) => {
        const { handle, engine, fetchChunk, failure } =
          await playWithFlakyChunk(Number.POSITIVE_INFINITY);
        await tick(handle, 76);
        interrupt(engine);
        await flush();
        const reports = failure.mock.calls.length;
        const sources = handle.created.length;
        const slowFetches = () =>
          fetchChunk.mock.calls.filter(
            ([ref]) => ref.index === FLAKY_CHUNK_INDEX,
          ).length;
        const fetches = slowFetches();
        for (let ctxSec = 77; ctxSec <= 140; ctxSec += 1) {
          await tick(handle, ctxSec);
        }
        expect(failure).toHaveBeenCalledTimes(reports);
        expect(slowFetches()).toBe(fetches);
        expect(
          handle.created
            .slice(sources)
            .filter(({ start }) => at(start.mock.calls, 0)[0] === 120),
        ).toHaveLength(0);
        engine.dispose();
      },
    );
  });

  it("after a late wake fetches nothing that already ended and resumes in sync", async () => {
    const handle = makeCtx();
    const fetchChunk = vi.fn(
      async (_ref: ImmutableChunkRef) => new ArrayBuffer(64),
    );
    const engine = new ProxyEngine(handle.ctx, fetchChunk, engineEvents());
    engine.setSnapshot(episode(400));
    engine.play(0);
    await flush();
    await advanceTo(handle, 330);
    expect(
      fetchChunk.mock.calls.map(([ref]) => ref.index).sort((a, b) => a - b),
    ).toEqual([0, 1, 5, 6]);
    expect(
      handle.created.map(({ start }) => at(start.mock.calls, 0)[0]),
    ).toEqual([0, 60, 330, 360]);
    for (let ctxSec = 330; ctxSec + 0.5 < 400; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
      expect(
        soundingAt(handle.created, ctxSec + 0.5, 1),
        `sources sounding at ctx ${ctxSec + 0.5} s`,
      ).toBe(1);
    }
    const [when, offset, duration] = at(
      at(handle.created, 2).start.mock.calls,
      0,
    );
    expect(when).toBe(330);
    expect(offset).toBeCloseTo(30.2, 9);
    expect(duration).toBe(30);
    engine.dispose();
  });

  it("reuses a distant clip's decoded chunk after a late wake", async () => {
    const handle = makeCtx();
    const fetchChunk = vi.fn(
      async (_ref: ImmutableChunkRef) => new ArrayBuffer(64),
    );
    const events = engineEvents();
    const engine = new ProxyEngine(handle.ctx, fetchChunk, events);
    const base = episode(400);
    const firstClip = {
      ...first(recordAt(base.clipsByTrack, "host")),
      source_end: 20,
      timeline_end: 20,
    };
    engine.setSnapshot({
      ...base,
      clipsByTrack: {
        host: [
          firstClip,
          {
            ...firstClip,
            id: "repeat",
            timeline_start: 325,
            timeline_end: 345,
          },
        ],
      },
    });
    try {
      engine.play(0);
      await flush();
      expect(fetchChunk).toHaveBeenCalledOnce();
      expect(at(fetchChunk.mock.calls, 0)[0].index).toBe(0);
      expect(soundingAt(handle.created, 0.5, 1)).toBe(1);

      // Wake well past the old horizon, inside the second use of chunk zero.
      await advanceTo(handle, 330);
      expect(fetchChunk).toHaveBeenCalledOnce();
      expect(handle.created).toHaveLength(2);
      expect(at(handle.created, 1).buffer).toBe(at(handle.created, 0).buffer);
      const [when, offset, duration] = at(
        at(handle.created, 1).start.mock.calls,
        0,
      );
      expect(when).toBe(330);
      expect(offset).toBeCloseTo(5, 9);
      expect(duration).toBe(15);
      expect(events.onFailure).not.toHaveBeenCalled();
    } finally {
      engine.dispose();
    }
  });

  it("places a clip that starts and one that ends exactly on a batch edge once each", async () => {
    const handle = makeCtx();
    const base = episode(240);
    const guestChunks = 5;
    const baseClip = first(recordAt(base.clipsByTrack, "host"));
    const clip = (id: string, trackId: string, start: number, end: number) => ({
      ...baseClip,
      id,
      track_id: trackId,
      source_start: start,
      source_end: end,
      timeline_start: start,
      timeline_end: end,
    });
    const engine = new ProxyEngine(
      handle.ctx,
      async (ref) => new ArrayBuffer(ref.url.startsWith("g") ? 96 : 64),
      engineEvents(),
    );
    const hostManifest = recordAt(base.manifest.tracks, "host");
    engine.setSnapshot({
      ...base,
      manifest: {
        ...base.manifest,
        tracks: {
          host: hostManifest,
          guest: {
            ...hostManifest,
            chunk_count: guestChunks,
            duration_sec: 300,
            urls: Array.from({ length: guestChunks }, (_, i) => `g${i}`),
          },
        },
      },
      clipsByTrack: {
        host: [clip("h", "host", 0, 240)],
        guest: [clip("a", "guest", 0, 120), clip("b", "guest", 120, 300)],
      },
      tracks: [
        { id: "host", gain_db: 0, muted: false },
        { id: "guest", gain_db: 0, muted: false },
      ],
      playUntilSec: null,
      durationSec: 300,
    });
    engine.play(0);
    await flush();
    for (let ctxSec = 1; ctxSec <= 250; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    const whens = (bufferLength: number) =>
      handle.created
        .filter(({ buffer }) => buffer?.length === bufferLength)
        .map(({ start }) => at(start.mock.calls, 0)[0])
        .sort((a, b) => a - b);
    expect(whens(64)).toEqual([0, 60, 120, 180]);
    expect(whens(96)).toEqual([0, 60, 120, 180, 240]);
    engine.dispose();
  });

  it("keeps one source sounding to the end across a rate change after an extension", async () => {
    const handle = makeCtx();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot(episode(400));
    engine.play(0);
    await flush();
    for (let ctxSec = 1; ctxSec <= 130; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    const oldSentinel = handle.sentinels.filter(({ fired }) => !fired).at(-1);
    engine.setPlaybackRate(2);
    await flush();
    expect(oldSentinel?.onended).toBeNull();
    for (let ctxSec = 131; ctxSec + 0.5 < 130 + 135; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
      expect(
        soundingAt(handle.created, ctxSec + 0.5, 2),
        `sources sounding at ctx ${ctxSec + 0.5} s`,
      ).toBe(1);
    }
    expect(oldSentinel?.fired).toBe(false);
    engine.dispose();
  });

  it("disconnects each source once it has finished and keeps the ones still to sound", async () => {
    const handle = makeCtx();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot(episode(400));
    engine.play(0);
    await flush();
    for (let ctxSec = 1; ctxSec <= 76; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    expect(at(handle.created, 0).disconnect).toHaveBeenCalled();
    expect(at(handle.created, 1).disconnect).not.toHaveBeenCalled();
    for (let ctxSec = 77; ctxSec <= 196; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    expect(at(handle.created, 1).disconnect).toHaveBeenCalled();
    expect(handle.created.at(-1)?.disconnect).not.toHaveBeenCalled();
    engine.dispose();
  });

  it("ends an empty timeline at once, reporting the end exactly once", async () => {
    const handle = makeCtx();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onFailure: vi.fn(), onEnded: onEnded }),
    );
    engine.setSnapshot({ ...episode(60), clipsByTrack: {}, durationSec: 0 });
    engine.play(0);
    await flush();
    await advanceTo(handle, 5);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(0);
    expect(handle.created).toHaveLength(0);
    engine.dispose();
  });

  it("leaves the playback session when the episode ends", async () => {
    const handle = makeCtx();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents(),
    );
    engine.setSnapshot(episode(130));
    engine.play(0);
    await flush();
    vi.mocked(leavePlaybackSession).mockClear();
    for (let ctxSec = 1; ctxSec <= 130; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    expect(leavePlaybackSession).toHaveBeenCalled();
    engine.dispose();
  });

  it("ends at a later duration that arrives in a snapshot while playing", async () => {
    const handle = makeCtx();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onFailure: vi.fn(), onEnded: onEnded }),
    );
    engine.setSnapshot(episode(20));
    engine.play(0);
    await flush();
    await advanceTo(handle, 10);
    engine.setSnapshot({ ...episode(20), durationSec: 40 });
    await flush();
    for (let ctxSec = 11; ctxSec < 40; ctxSec += 1) {
      await advanceTo(handle, ctxSec);
    }
    expect(onEnded).not.toHaveBeenCalled();
    await advanceTo(handle, 40);
    expect(onEnded).toHaveBeenCalledExactlyOnceWith(40);
    engine.dispose();
  });

  describe("when the stored duration is shorter than the last clip", () => {
    const stale = () => ({ ...episode(30), durationSec: 20 });

    it("sounds to the clip end and reports the end there", async () => {
      const handle = makeCtx();
      const onEnded = vi.fn();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents({ onEnded }),
      );
      engine.setSnapshot(stale());
      engine.play(0);
      await flush();
      for (let ctxSec = 1; ctxSec <= 29; ctxSec += 1) {
        await advanceTo(handle, ctxSec);
      }
      expect(soundingAt(handle.created, 25.5, 1)).toBe(1);
      expect(onEnded).not.toHaveBeenCalled();
      await advanceTo(handle, 30);
      expect(onEnded).toHaveBeenCalledExactlyOnceWith(30);
      engine.dispose();
    });

    it("plays from a position past the stored duration instead of restarting", async () => {
      const handle = makeCtx();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents(),
      );
      engine.setSnapshot(stale());
      engine.play(25);
      await flush();
      expect(engine.currentTimeSec()).toBe(25);
      expect(at(handle.created, 0).start).toHaveBeenCalledWith(0, 25, 5);
      engine.dispose();
    });
  });

  it("starts over from the beginning when Play is pressed at the end", async () => {
    const handle = makeCtx();
    const onEnded = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(64),
      engineEvents({ onFailure: vi.fn(), onEnded: onEnded }),
    );
    engine.setSnapshot(episode(130));
    engine.play(130);
    await flush();
    expect(engine.currentTimeSec()).toBe(0);
    expect(at(handle.created, 0).start).toHaveBeenCalledWith(0, 0, 60);
    expect(onEnded).not.toHaveBeenCalled();
    engine.dispose();
  });

  describe("system stops", () => {
    const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
    function playing() {
      const handle = makeCtx();
      const events = engineEvents();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        events,
      );
      engine.play(0);
      return { handle, events, engine };
    }

    it("reports a context that leaves running while playing, once", async () => {
      const { handle, events } = playing();
      await settle();
      handle.changeState("interrupted");
      handle.changeState("suspended");
      expect(events.onSinkStopped).toHaveBeenCalledTimes(1);
    });

    it("stays quiet about its own pause", async () => {
      const { handle, events, engine } = playing();
      await settle();
      engine.pause();
      handle.changeState("suspended");
      expect(events.onSinkStopped).not.toHaveBeenCalled();
    });

    it("stays quiet about a late suspend event after a quick replay", () => {
      const { handle, events, engine } = playing();
      engine.pause();
      engine.play(0);
      handle.changeState("suspended");
      expect(events.onSinkStopped).not.toHaveBeenCalled();
    });

    it("stops listening when disposed", () => {
      const { handle, engine } = playing();
      engine.dispose();
      expect(handle.listenerCount()).toBe(0);
    });

    it("releases the session events it registered when disposed", () => {
      const handle = makeCtx();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents(),
      );
      engine.play(0);
      const registered = vi.mocked(enterPlaybackSession).mock.calls.at(-1)?.[0];
      engine.dispose();
      expect(registered).toBeDefined();
      expect(leavePlaybackSession).toHaveBeenLastCalledWith(registered);
      expect(releasePlaybackSession).toHaveBeenCalledWith(registered);
    });

    it("a stale first resume does not arm the stop guard for the next play", async () => {
      const handle = makeCtx();
      const resumes: Array<() => void> = [];
      Object.assign(handle.ctx, {
        resume: () => new Promise<void>((resolve) => resumes.push(resolve)),
      });
      const events = engineEvents();
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        events,
      );
      engine.play(0);
      engine.pause();
      engine.play(0);
      handle.setState("running");
      resumes[0]!();
      await settle();
      handle.changeState("suspended");
      expect(events.onSinkStopped).not.toHaveBeenCalled();
    });

    it("a resume that settles while the context is not running does not arm the stop guard", async () => {
      for (const state of ["suspended", "interrupted"]) {
        const handle = makeCtx();
        Object.assign(handle.ctx, { resume: () => Promise.resolve() });
        const events = engineEvents();
        const engine = new ProxyEngine(
          handle.ctx,
          async () => new ArrayBuffer(64),
          events,
        );
        handle.setState(state);
        engine.play(0);
        await settle();
        handle.changeState("suspended");
        expect(events.onSinkStopped).not.toHaveBeenCalled();
      }
    });

    it("a resume that rejects is not an unhandled rejection", async () => {
      const handle = makeCtx();
      Object.assign(handle.ctx, {
        resume: () => Promise.reject(new Error("not allowed")),
      });
      const engine = new ProxyEngine(
        handle.ctx,
        async () => new ArrayBuffer(64),
        engineEvents(),
      );
      expect(() => engine.play(0)).not.toThrow();
      await settle();
    });
  });
});

describe("the decoded audio the engine holds", () => {
  const CHUNK_SEC = 60;
  const CHUNK_FRAMES = 48000 * CHUNK_SEC;
  const CHUNK_BYTES = CHUNK_FRAMES * 4;
  const TRACK_IDS = ["host", "guest", "cohost", "solo"];
  /** Per track: the retained window plus one chunk of slack. */
  const CHUNKS_PER_TRACK = 5;
  const BOUND = TRACK_IDS.length * CHUNKS_PER_TRACK * CHUNK_BYTES;

  function rig(durationSec: number, trackIds = TRACK_IDS) {
    const handle = makeCtx(CHUNK_FRAMES);
    const fetched: string[] = [];
    const fetchChunk = vi.fn(async (ref: ImmutableChunkRef) => {
      fetched.push(ref.url);
      // The mock decoder supplies the logical size; no encoded audio is read.
      return new ArrayBuffer(1);
    });
    const events = engineEvents();
    const engine = new ProxyEngine(handle.ctx, fetchChunk, events);
    const held = () => ({
      buffers: Reflect.get(engine, "buffers") as Map<string, AudioBuffer>,
      lru: Reflect.get(engine, "lru") as string[],
      bytes: Reflect.get(engine, "decodedBytes") as number,
    });
    // The largest total seen at any decode, including the chunk about to land.
    let peak = 0;
    const decodeImpl = handle.decode.getMockImplementation();
    handle.decode.mockImplementation(async (ab: ArrayBuffer) => {
      peak = Math.max(peak, held().bytes + CHUNK_BYTES);
      return decodeImpl?.(ab) as Promise<AudioBuffer>;
    });
    engine.setSnapshot(episode(durationSec, CHUNK_SEC, trackIds));
    return {
      handle,
      engine,
      events,
      fetchChunk,
      fetched,
      held,
      peak: () => Math.max(peak, held().bytes),
    };
  }

  type Held = ReturnType<ReturnType<typeof rig>["held"]>;

  function expectConsistent(held: Held) {
    let sum = 0;
    for (const buf of held.buffers.values())
      sum += buf.length * buf.numberOfChannels * 4;
    expect(held.bytes).toBe(sum);
    expect(new Set(held.lru)).toEqual(new Set(held.buffers.keys()));
    expect(held.lru).toHaveLength(held.buffers.size);
  }

  const chunkIndexes = (held: Map<string, AudioBuffer>, trackId: string) =>
    [...held.keys()]
      .map((key) => JSON.parse(key) as [string, string | null, string, number])
      .filter(([, , hash]) => hash === hashOf(trackId))
      .map(([, , , index]) => index)
      .sort((a, b) => a - b);

  /** Plays on in 10 s steps until the horizon runs at least `ahead` s past the playhead, as it does just after an extension. */
  async function listenUntilAhead(
    r: ReturnType<typeof rig>,
    fromCtx: number,
    toCtx: number,
    ahead: number,
  ): Promise<number> {
    for (let ctxSec = fromCtx; ctxSec <= toCtx; ctxSec += 10) {
      await advanceTo(r.handle, ctxSec);
      const horizon = Reflect.get(r.engine, "horizon") as {
        throughSec: number;
      } | null;
      if (
        ctxSec >= toCtx - 200 &&
        horizon &&
        horizon.throughSec - ctxSec >= ahead
      )
        return ctxSec;
    }
    throw new Error("the horizon never ran far enough ahead");
  }

  it("holds a bounded window while a two-hour four-track episode plays to the end", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    for (let ctxSec = 30; ctxSec < 7200; ctxSec += 30) {
      await advanceTo(r.handle, ctxSec);
      const held = r.held();
      expect(held.bytes, `at ${ctxSec} s`).toBeLessThanOrEqual(BOUND);
      expectConsistent(held);
      expect(soundingAt(r.handle.created, ctxSec + 0.5, 1)).toBe(
        TRACK_IDS.length,
      );
      const back = Math.floor((ctxSec - 15) / CHUNK_SEC);
      for (const id of TRACK_IDS)
        expect(chunkIndexes(held.buffers, id)).toContain(back);
    }
    expect(r.peak()).toBeLessThanOrEqual(BOUND);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("skips back 15 s after a long listen without a fetch or a decode", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    const at = await listenUntilAhead(r, 10, 3000, 105);
    const fetches = r.fetchChunk.mock.calls.length;
    const decodes = r.handle.decode.mock.calls.length;
    const sources = r.handle.created.length;
    r.engine.seek(at - 15);
    await flush();
    expect(r.fetchChunk.mock.calls.length).toBe(fetches);
    expect(r.handle.decode.mock.calls.length).toBe(decodes);
    expect(r.handle.created.length).toBeGreaterThan(sources);
    expect(soundingAt(r.handle.created, at + 0.5, 1)).toBe(TRACK_IDS.length);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  /** Plays on from 50 s, where every extension lands 5 s into a chunk, until one has landed after 300 s. */
  async function playUntilExtendedEarlyInChunk(r: ReturnType<typeof rig>) {
    r.engine.play(50);
    await flush();
    let through = 0;
    for (let ctxSec = 1; ctxSec < 3000; ctxSec += 1) {
      await advanceTo(r.handle, ctxSec);
      const horizon = Reflect.get(r.engine, "horizon") as {
        throughSec: number;
      } | null;
      if (!horizon || horizon.throughSec === through) continue;
      through = horizon.throughSec;
      const timelineSec = r.engine.currentTimeSec();
      if (timelineSec > 300 && timelineSec % CHUNK_SEC === 5)
        return timelineSec;
    }
    throw new Error("no extension landed early in a chunk");
  }

  it("skips back 15 s across a chunk boundary after a long listen without a fetch or a decode", async () => {
    const r = rig(7200);
    const at = await playUntilExtendedEarlyInChunk(r);
    const back = Math.floor((at - 15) / CHUNK_SEC);
    expect(back).toBeLessThan(Math.floor(at / CHUNK_SEC));
    for (const id of TRACK_IDS)
      expect(chunkIndexes(r.held().buffers, id)).toContain(back);
    const fetches = r.fetchChunk.mock.calls.length;
    const decodes = r.handle.decode.mock.calls.length;
    r.engine.seek(at - 15);
    await flush();
    expect(r.fetchChunk.mock.calls.length).toBe(fetches);
    expect(r.handle.decode.mock.calls.length).toBe(decodes);
    expect(
      soundingAt(r.handle.created, r.handle.ctx.currentTime + 0.5, 1),
    ).toBe(TRACK_IDS.length);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("releases the chunks the playhead left behind when it pauses between wakes", async () => {
    const r = rig(7200, ["host"]);
    const at = await playUntilExtendedEarlyInChunk(r);
    const behind = Math.floor(at / CHUNK_SEC) - 1;
    r.handle.setTime(r.handle.ctx.currentTime + 70);
    await flush();
    expect(chunkIndexes(r.held().buffers, "host")).toContain(behind);
    const t = r.engine.pause();
    expect(t).toBe(at + 70);
    expect(chunkIndexes(r.held().buffers, "host")).not.toContain(behind);
    expectConsistent(r.held());
    r.engine.dispose();
  });

  it("releases the chunks the playhead left behind while an extension was fetching", async () => {
    const r = rig(7200, ["host"]);
    const gate = deferred<ArrayBuffer>();
    r.fetchChunk.mockImplementation(async (ref: ImmutableChunkRef) => {
      r.fetched.push(ref.url);
      return ref.url === "host/c4"
        ? gate.promise
        : new ArrayBuffer(48000 * CHUNK_SEC);
    });
    r.engine.play(50);
    await flush();
    await advanceTo(r.handle, 75);
    expect(r.fetched).toContain("host/c4");
    expect(chunkIndexes(r.held().buffers, "host")).toContain(1);
    r.handle.setTime(145);
    gate.resolve(new ArrayBuffer(48000 * CHUNK_SEC));
    await flush();
    expect(chunkIndexes(r.held().buffers, "host")).toContain(4);
    expect(chunkIndexes(r.held().buffers, "host")).not.toContain(1);
    expectConsistent(r.held());
    r.engine.dispose();
  });

  it("still plays a seek back beyond the margin, fetching what it needs", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    const at = await listenUntilAhead(r, 10, 3000, 105);
    const fetches = r.fetchChunk.mock.calls.length;
    r.engine.seek(at - 600);
    await flush();
    expect(r.fetchChunk.mock.calls.length).toBeGreaterThan(fetches);
    expect(soundingAt(r.handle.created, at + 0.5, 1)).toBe(TRACK_IDS.length);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("holds the same bound across far forward and far back seeks", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    let ctxSec = 0;
    for (const target of [100, 6000, 3000, 20, 7000]) {
      ctxSec += 1;
      r.handle.setTime(ctxSec);
      r.engine.seek(target);
      await flush();
      expect(soundingAt(r.handle.created, ctxSec + 0.5, 1)).toBe(
        TRACK_IDS.length,
      );
      expect(r.held().bytes).toBeLessThanOrEqual(BOUND);
      expectConsistent(r.held());
    }
    expect(r.peak()).toBeLessThanOrEqual(BOUND);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("decodes only the window from the play position", async () => {
    const r = rig(7200, ["host"]);
    r.engine.play(1000);
    await flush();
    // 1000 s is in chunk 16 (960 to 1020); the window ends at 1120, in chunk 18.
    expect(r.fetched.sort()).toEqual(["host/c16", "host/c17", "host/c18"]);
    expect(soundingAt(r.handle.created, 0.5, 1)).toBe(1);
    r.engine.dispose();
  });

  it("plays the slice that straddles the target of a seek into the middle of a chunk", async () => {
    const r = rig(7200, ["host"]);
    r.engine.play(1010);
    await flush();
    expect(r.fetched).toContain("host/c16");
    expect(soundingAt(r.handle.created, 0.5, 1)).toBe(1);
    expect(at(at(r.handle.created, 0).start.mock.calls, 0)[1]).toBeGreaterThan(
      49,
    );
    r.engine.dispose();
  });

  it("keeps the margin window while paused and resumes from it without a fetch", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    const at = await listenUntilAhead(r, 10, 3000, 105);
    const t = r.engine.pause();
    const held = r.held();
    // 30 s back and 120 s ahead span at most four chunks per track.
    expect(held.bytes).toBeLessThanOrEqual(TRACK_IDS.length * 4 * CHUNK_BYTES);
    expectConsistent(held);
    for (const id of TRACK_IDS)
      expect(chunkIndexes(held.buffers, id)).toContain(
        Math.floor((t - 15) / CHUNK_SEC),
      );
    const fetches = r.fetchChunk.mock.calls.length;
    r.handle.setTime(at + 5);
    r.engine.play(t - 15);
    await flush();
    expect(r.fetchChunk.mock.calls.length).toBe(fetches);
    expect(soundingAt(r.handle.created, at + 5.5, 1)).toBe(TRACK_IDS.length);
    r.engine.dispose();
  });

  it("drops the old decoded window on a paused seek without fetching", async () => {
    const r = rig(1200, ["host"]);
    r.engine.play(0);
    await flush();
    r.engine.pause();
    const initial = chunkIndexes(r.held().buffers, "host");
    expect(initial).toContain(0);
    const fetches = r.fetchChunk.mock.calls.length;

    r.engine.seek(20);
    expect(chunkIndexes(r.held().buffers, "host")).toEqual(initial);
    r.engine.seek(360);
    expect(r.held().bytes).toBe(0);
    expectConsistent(r.held());
    expect(r.fetchChunk.mock.calls).toHaveLength(fetches);

    r.engine.play(360);
    await flush();
    expect(chunkIndexes(r.held().buffers, "host")).toContain(6);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("drops removed tracks from a changed paused snapshot and reuses retained audio", async () => {
    const r = rig(1200, ["host", "guest"]);
    r.engine.play(0);
    await flush();
    r.engine.pause();
    const retained = chunkIndexes(r.held().buffers, "host");
    expect(retained).toContain(0);
    expect(chunkIndexes(r.held().buffers, "guest")).toContain(0);
    const fetches = r.fetchChunk.mock.calls.length;

    r.engine.setSnapshot(episode(1200, CHUNK_SEC, ["host"]));
    expect(chunkIndexes(r.held().buffers, "guest")).toEqual([]);
    expect(chunkIndexes(r.held().buffers, "host")).toEqual(retained);
    expectConsistent(r.held());
    expect(r.fetchChunk.mock.calls).toHaveLength(fetches);

    r.engine.play(0);
    await flush();
    expect(r.fetchChunk.mock.calls).toHaveLength(fetches);
    expect(soundingAt(r.handle.created, 0.5, 1)).toBe(1);
    r.engine.dispose();
  });

  it("keeps sounding while chunks behind the margin are released", async () => {
    const r = rig(7200, ["host"]);
    r.engine.play(0);
    await flush();
    for (let ctxSec = 1; ctxSec <= 200; ctxSec += 1) {
      await advanceTo(r.handle, ctxSec);
      expect(soundingAt(r.handle.created, ctxSec + 0.5, 1)).toBe(1);
    }
    expect(chunkIndexes(r.held().buffers, "host")).not.toContain(0);
    expect(
      r.handle.created.every(({ stop }) => stop.mock.calls.length === 0),
    ).toBe(true);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("holds every chunk a live source is playing from", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    for (let ctxSec = 30; ctxSec < 1500; ctxSec += 30) {
      await advanceTo(r.handle, ctxSec);
      const buffers = new Set(r.held().buffers.values());
      for (const source of r.handle.created) {
        if (source.stop.mock.calls.length > 0) continue;
        const [when, , duration] = at(source.start.mock.calls, 0);
        if (when <= ctxSec && ctxSec < when + duration)
          expect(buffers.has(source.buffer as AudioBuffer)).toBe(true);
      }
    }
    r.engine.dispose();
  });

  async function playUntilChunkInFlight(url: string) {
    const r = rig(1200, ["host"]);
    const gate = deferred<ArrayBuffer>();
    r.fetchChunk.mockImplementation(async (ref: ImmutableChunkRef) => {
      r.fetched.push(ref.url);
      return ref.url === url
        ? gate.promise
        : new ArrayBuffer(48000 * CHUNK_SEC);
    });
    r.engine.play(0);
    await flush();
    await advanceTo(r.handle, 80);
    expect(r.fetched).toContain(url);
    return { r, gate };
  }

  it("keeps the chunks of an extension that was still fetching when it lands", async () => {
    const { r, gate } = await playUntilChunkInFlight("host/c3");
    gate.resolve(new ArrayBuffer(48000 * CHUNK_SEC));
    await flush();
    expect(chunkIndexes(r.held().buffers, "host")).toContain(3);
    await advanceTo(r.handle, 100);
    expect(soundingAt(r.handle.created, 100.5, 1)).toBe(1);
    expectConsistent(r.held());
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("does not keep a chunk whose decode lands after a seek", async () => {
    const { r, gate } = await playUntilChunkInFlight("host/c3");
    r.engine.seek(900);
    await flush();
    gate.resolve(new ArrayBuffer(48000 * CHUNK_SEC));
    await flush();
    expect(chunkIndexes(r.held().buffers, "host")).not.toContain(3);
    expectConsistent(r.held());
    expect(soundingAt(r.handle.created, 80.5, 1)).toBe(1);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("fetches only the chunk it is missing when a skip back crosses a chunk boundary soon after play", async () => {
    const r = rig(7200, ["host"]);
    r.engine.play(965);
    await flush();
    r.fetched.length = 0;
    r.engine.seek(950);
    await flush();
    expect(r.fetched).toEqual(["host/c15"]);
    r.engine.dispose();
  });

  it("holds the bound at playback rate 2", async () => {
    const r = rig(7200);
    r.engine.setPlaybackRate(2);
    r.engine.play(0);
    await flush();
    for (let ctxSec = 30; ctxSec < 1800; ctxSec += 30) {
      await advanceTo(r.handle, ctxSec);
      expect(r.held().bytes, `at ${ctxSec} s`).toBeLessThanOrEqual(BOUND);
      expectConsistent(r.held());
    }
    expect(r.peak()).toBeLessThanOrEqual(BOUND);
    expect(r.events.onFailure).not.toHaveBeenCalled();
    r.engine.dispose();
  });

  it("counts every channel of a decoded buffer", async () => {
    const r = rig(600, ["host"]);
    r.handle.decode.mockImplementation(
      async () =>
        ({
          length: CHUNK_FRAMES,
          duration: 1,
          numberOfChannels: 2,
          sampleRate: 48000,
        }) as AudioBuffer,
    );
    r.engine.play(0);
    await flush();
    const held = r.held();
    expect(held.buffers.size).toBeGreaterThan(0);
    expect(held.bytes).toBe(held.buffers.size * CHUNK_BYTES * 2);
    r.engine.dispose();
  });

  it("releases everything when disposed", async () => {
    const r = rig(7200);
    r.engine.play(0);
    await flush();
    await advanceTo(r.handle, 500);
    expect(r.held().buffers.size).toBeGreaterThan(0);
    r.engine.dispose();
    expect(r.held().buffers.size).toBe(0);
    expect(r.held().lru).toEqual([]);
    expect(r.held().bytes).toBe(0);
  });
});

describe("ProxyEngine pitch-stretch worklet wiring", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("inserts the pitch-stretch worklet, forwards rate and reset on seek/pause, and stops on dispose", async () => {
    const posted: unknown[] = [];
    const workletNodes: Array<{
      connect: ReturnType<typeof vi.fn>;
      disconnect: ReturnType<typeof vi.fn>;
      port: { postMessage: ReturnType<typeof vi.fn> };
    }> = [];
    vi.stubGlobal(
      "AudioWorkletNode",
      vi.fn(function FakeWorkletNode(this: (typeof workletNodes)[number]) {
        this.connect = vi.fn();
        this.disconnect = vi.fn();
        this.port = {
          postMessage: vi.fn((msg: unknown) => {
            posted.push(msg);
          }),
        };
        workletNodes.push(this);
      }),
    );

    const handle = makeCtx();
    const addModule = vi.fn(async () => undefined);
    Object.assign(handle.ctx, { audioWorklet: { addModule } });
    const onPitchStretchAvailability = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(16),
      engineEvents({ onPitchStretchAvailability }),
    );
    await Promise.resolve();
    await Promise.resolve();

    expect(addModule).toHaveBeenCalledOnce();
    expect(onPitchStretchAvailability).toHaveBeenCalledExactlyOnceWith(true);
    expect(workletNodes).toHaveLength(1);
    const node = workletNodes[0]!;
    expect(handle.gains[0]!.connect).toHaveBeenLastCalledWith(node);
    expect(node.connect).toHaveBeenCalledWith(handle.ctx.destination);

    engine.setPlaybackRate(1.5);
    expect(posted).toContainEqual({ type: "rate", rate: 1.5 });

    posted.length = 0;
    engine.seek(12);
    expect(posted).toContainEqual({ type: "reset" });

    posted.length = 0;
    engine.pause();
    expect(posted).toContainEqual({ type: "reset" });

    posted.length = 0;
    engine.dispose();
    expect(posted).toContainEqual({ type: "stop" });
    expect(node.disconnect).toHaveBeenCalledOnce();
  });

  it("reports unavailable and stays directly connected when addModule rejects", async () => {
    vi.stubGlobal("AudioWorkletNode", vi.fn());
    const handle = makeCtx();
    const addModule = vi.fn(async () => {
      throw new Error("worklet blocked");
    });
    Object.assign(handle.ctx, { audioWorklet: { addModule } });
    const onPitchStretchAvailability = vi.fn();
    const engine = new ProxyEngine(
      handle.ctx,
      async () => new ArrayBuffer(16),
      engineEvents({ onPitchStretchAvailability }),
    );
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    expect(onPitchStretchAvailability).toHaveBeenCalledExactlyOnceWith(false);
    expect(handle.gains[0]!.connect).toHaveBeenCalledWith(
      handle.ctx.destination,
    );
    engine.dispose();
  });
});
