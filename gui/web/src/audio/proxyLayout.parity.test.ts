import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it, vi } from "vitest";
import {
  GAIN_SCENARIOS,
  manifestOf,
  PARITY_SCENARIOS,
  type ParityScenario,
} from "../test/proxyFixtures";
import { ProxyEngine } from "./proxyEngine";
import {
  buildProxyLayout,
  proxyTrackGains,
  SegmentIdInterner,
} from "./proxyLayout";
import { chunkRefKey, type ImmutableChunkRef } from "./proxyMath";

vi.mock("./playbackSession", () => ({
  enterPlaybackSession: vi.fn(),
  leavePlaybackSession: vi.fn(),
  releasePlaybackSession: vi.fn(),
}));

const SR = 48000;
const GOLDEN_PATH = join(
  dirname(fileURLToPath(import.meta.url)),
  "__fixtures__",
  "proxyLayoutParity.json",
);

interface RecordedSource {
  track: string;
  chunkKey: string;
  when: number;
  offset: number;
  duration: number;
  gain: [number, number][];
}

interface SchedulerRecording {
  name: string;
  sources: RecordedSource[];
  trackGains: Record<string, number>;
}

interface Golden {
  scenarios: SchedulerRecording[];
  gains: SchedulerRecording[];
}

interface FakeGain {
  gain: {
    value: number;
    cancelScheduledValues: () => void;
    setTargetAtTime: () => void;
    setValueAtTime: (v: number, t: number) => void;
    linearRampToValueAtTime: (v: number, t: number) => void;
  };
  points: [number, number][];
  connect: (to: FakeGain) => void;
  disconnect: () => void;
  parent: FakeGain | null;
}

function fakeContext(chunkOf: (id: number) => string) {
  const gains: FakeGain[] = [];
  const sources: {
    buffer: { length: number } | null;
    start: (when: number, offset: number, duration: number) => void;
    clipGain: FakeGain | null;
    args: [number, number, number] | null;
  }[] = [];
  const ctx = {
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    state: "running",
    currentTime: 0,
    destination: {},
    createGain: (): FakeGain => {
      const g: FakeGain = {
        gain: {
          value: 1,
          cancelScheduledValues: () => undefined,
          setTargetAtTime: () => undefined,
          setValueAtTime: (v, t) => g.points.push([t, v]),
          linearRampToValueAtTime: (v, t) => g.points.push([t, v]),
        },
        points: [],
        connect: (to) => {
          g.parent = to;
        },
        disconnect: () => undefined,
        parent: null,
      };
      gains.push(g);
      return g;
    },
    createConstantSource: () => ({
      offset: { value: 1 },
      onended: null,
      connect: () => undefined,
      disconnect: () => undefined,
      start: () => undefined,
      stop: () => undefined,
    }),
    createBufferSource: () => {
      const s = {
        buffer: null as { length: number } | null,
        playbackRate: { value: 1 },
        clipGain: null as FakeGain | null,
        args: null as [number, number, number] | null,
        connect: (to: FakeGain) => {
          s.clipGain = to;
        },
        disconnect: () => undefined,
        start: (when: number, offset: number, duration: number) => {
          s.args = [when, offset, duration];
        },
        stop: () => undefined,
      };
      sources.push(s);
      return s;
    },
    decodeAudioData: async (ab: ArrayBuffer) => ({
      length: ab.byteLength,
      duration: 1,
      numberOfChannels: 1,
      sampleRate: SR,
    }),
    resume: async () => undefined,
    suspend: async () => undefined,
    close: async () => undefined,
  };
  return { ctx: ctx as unknown as AudioContext, gains, sources, chunkOf };
}

async function recordScheduler(
  scenario: Pick<
    ParityScenario,
    "name" | "manifest" | "clipsByTrack" | "tracks" | "volumeByTrack"
  >,
  mutes: {
    listenMute?: Record<string, boolean>;
    solo?: Record<string, boolean>;
  },
  play: boolean,
): Promise<SchedulerRecording> {
  const keys: string[] = [];
  const idOf = (key: string) => {
    const i = keys.indexOf(key);
    if (i >= 0) return i + 1;
    keys.push(key);
    return keys.length;
  };
  const { ctx, gains, sources } = fakeContext((id) => keys[id - 1] ?? "");
  const fetchChunk = async (ref: ImmutableChunkRef) =>
    new ArrayBuffer(idOf(chunkRefKey(ref)));
  const engine = new ProxyEngine(ctx, fetchChunk, {
    onFailure: () => undefined,
    onEnded: () => undefined,
    onSinkStopped: () => undefined,
    onSystemPlay: () => undefined,
  });
  engine.setSnapshot({
    manifest: scenario.manifest,
    clipsByTrack: scenario.clipsByTrack,
    tracks: scenario.tracks,
    volumeByTrack: scenario.volumeByTrack,
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
  });
  engine.setSolo(mutes.solo ?? {});
  engine.setListenMute(mutes.listenMute ?? {});
  const trackGains: Record<string, number> = {};
  scenario.tracks.forEach((t, i) => {
    trackGains[t.id] = gains[1 + i]?.gain.value ?? Number.NaN;
  });
  const recorded: RecordedSource[] = [];
  if (play) {
    engine.play(0);
    await new Promise((resolve) => setTimeout(resolve, 20));
    for (const s of sources) {
      const track = scenario.tracks.findIndex(
        (_, i) => gains[1 + i] === s.clipGain?.parent,
      );
      if (!s.args || !s.buffer || track < 0) continue;
      recorded.push({
        track: scenario.tracks[track]?.id ?? "",
        chunkKey: keys[s.buffer.length - 1] ?? "",
        when: s.args[0],
        offset: s.args[1],
        duration: s.args[2],
        gain: s.clipGain?.points ?? [],
      });
    }
  }
  engine.dispose();
  return { name: scenario.name, sources: recorded, trackGains };
}

async function recordAll(): Promise<Golden> {
  const scenarios: SchedulerRecording[] = [];
  for (const s of PARITY_SCENARIOS)
    scenarios.push(await recordScheduler(s, {}, true));
  const gains: SchedulerRecording[] = [];
  for (const g of GAIN_SCENARIOS)
    gains.push(
      await recordScheduler(
        {
          name: g.name,
          manifest: manifestOf({}),
          clipsByTrack: {},
          tracks: g.tracks,
        },
        { listenMute: g.listenMute, solo: g.solo },
        false,
      ),
    );
  return { scenarios, gains };
}

function golden(): Golden {
  try {
    return JSON.parse(readFileSync(GOLDEN_PATH, "utf8")) as Golden;
  } catch {
    return { scenarios: [], gains: [] };
  }
}

function envAt(env: Float64Array, frame: number): number {
  const n = env.length / 2;
  if (frame <= (env[0] as number)) return env[1] as number;
  for (let i = 1; i < n; i++) {
    const f1 = env[2 * i] as number;
    if (frame <= f1) {
      const f0 = env[2 * i - 2] as number;
      const g0 = env[2 * i - 1] as number;
      const g1 = env[2 * i + 1] as number;
      return f1 === f0 ? g1 : g0 + ((g1 - g0) * (frame - f0)) / (f1 - f0);
    }
  }
  return env[env.length - 1] as number;
}

function localSlope(env: Float64Array, frame: number): number {
  let worst = 0;
  for (let i = 1; i < env.length / 2; i++) {
    const f0 = env[2 * i - 2] as number;
    const f1 = env[2 * i] as number;
    if (f1 < frame - 2 || f0 > frame + 2) continue;
    const dg = Math.abs(
      (env[2 * i + 1] as number) - (env[2 * i - 1] as number),
    );
    worst = Math.max(worst, dg / Math.max(f1 - f0, 1e-9));
  }
  return worst;
}

describe.runIf(process.env.RECORD_PARITY_GOLDENS === "1")(
  "recording the parity goldens",
  () => {
    it("writes them from the existing ProxyEngine", async () => {
      writeFileSync(
        GOLDEN_PATH,
        `${JSON.stringify(await recordAll(), null, 1)}\n`,
      );
    });
  },
);

describe("the committed goldens are what the existing scheduler records", () => {
  it("matches a fresh run of ProxyEngine", async () => {
    expect(await recordAll()).toEqual(golden());
  });

  it("covers every fixture scenario with sound", () => {
    const g = golden();
    expect(g.scenarios.map((s) => s.name)).toEqual(
      PARITY_SCENARIOS.map((s) => s.name),
    );
    for (const s of g.scenarios) expect(s.sources.length).toBeGreaterThan(0);
  });
});

describe.each(PARITY_SCENARIOS)("layout parity: $name", (scenario) => {
  const recording = golden().scenarios.find((s) => s.name === scenario.name);
  const built = buildProxyLayout(
    {
      manifest: scenario.manifest,
      clipsByTrack: scenario.clipsByTrack,
      tracks: scenario.tracks,
      volumeByTrack: scenario.volumeByTrack,
      durationSec: Number.POSITIVE_INFINITY,
      playUntilSec: null,
    },
    SR,
    new SegmentIdInterner(),
  );
  const flat = built.layout.tracks.flatMap((t) =>
    t.segments.map((segment) => ({ trackId: t.id, segment })),
  );
  const byOrder = <T>(items: T[], key: (t: T) => [string, number, string]) =>
    [...items].sort((a, b) => {
      const [ta, wa, ca] = key(a);
      const [tb, wb, cb] = key(b);
      return ta.localeCompare(tb) || wa - wb || ca.localeCompare(cb);
    });
  const expected = byOrder(recording?.sources ?? [], (s) => [
    s.track,
    s.when,
    s.chunkKey,
  ]);
  const actual = byOrder(flat, (f) => {
    const src = built.table.get(f.segment.id);
    return [f.trackId, f.segment.startFrame, src?.chunkKey ?? ""];
  });

  it("has one segment per scheduled source", () => {
    expect(built.missing).toBeNull();
    expect(actual).toHaveLength(expected.length);
  });

  it("places every segment within one frame of the scheduler", () => {
    const slack = scenario.aligned ? 1e-6 : 1;
    expected.forEach((src, i) => {
      const seg = (actual[i] as (typeof actual)[number]).segment;
      const source = built.table.get(seg.id);
      expect(source?.chunkKey).toBe(src.chunkKey);
      expect(Math.abs(seg.startFrame - src.when * SR)).toBeLessThanOrEqual(
        slack,
      );
      expect(
        Math.abs(seg.endFrame - (src.when + src.duration) * SR),
      ).toBeLessThanOrEqual(slack);
      expect(
        Math.abs(
          seg.startFrame - (source?.pcmStartFrame ?? 0) - src.offset * SR,
        ),
      ).toBeLessThanOrEqual(slack);
    });
  });

  it("reproduces the scheduled clip gain at every ramp point", () => {
    expected.forEach((src, i) => {
      const seg = (actual[i] as (typeof actual)[number]).segment;
      for (const [time, value] of src.gain) {
        const frame = time * SR;
        const tol = scenario.aligned
          ? 1e-6
          : 1e-6 + 1.5 * localSlope(seg.env, frame);
        expect(Math.abs(envAt(seg.env, frame) - value)).toBeLessThanOrEqual(
          tol,
        );
      }
    });
  });
});

describe("gain parity", () => {
  const g = golden();
  it.each(GAIN_SCENARIOS)("$name", (scenario) => {
    const recorded = g.gains.find((r) => r.name === scenario.name);
    const gains = proxyTrackGains(
      scenario.tracks,
      scenario.listenMute,
      scenario.solo,
    );
    expect(Object.keys(gains)).toEqual(scenario.tracks.map((t) => t.id));
    for (const t of scenario.tracks)
      expect(gains[t.id]).toBeCloseTo(
        recorded?.trackGains[t.id] ?? Number.NaN,
        9,
      );
  });
});
