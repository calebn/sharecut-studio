import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { GAIN_SCENARIOS, PARITY_SCENARIOS } from "../test/proxyFixtures";
import {
  buildProxyLayout,
  proxyTrackGains,
  SegmentIdInterner,
} from "./proxyLayout";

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

describe("the committed goldens are frozen from the retired scheduler", () => {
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
