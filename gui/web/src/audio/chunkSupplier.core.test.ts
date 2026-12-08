import { describe, expect, it } from "vitest";
import { clipRow, descriptor, manifestOf } from "../test/proxyFixtures";
import { ChunkSupplier, type DecodedChunk } from "./chunkSupplier";
import { buildProxyLayout, SegmentIdInterner } from "./proxyLayout";
import { chunkFileStartSec } from "./proxyMath";
import {
  type CoreOptions,
  SignedRateCore,
} from "./transport/transportProcessor.js";

const SR = 8000;
const Q = 128;
const CHUNK_SEC = 4;
const OVERLAP_MS = 200;
const SCALE = 100000;

function decodedRamp(index: number): DecodedChunk {
  const start = Math.round(
    chunkFileStartSec(index, CHUNK_SEC, OVERLAP_MS) * SR,
  );
  const length = Math.round((CHUNK_SEC + 2 * (OVERLAP_MS / 1000)) * SR);
  const data = Float32Array.from({ length }, (_, i) => (start + i) / SCALE);
  return {
    length,
    numberOfChannels: 1,
    getChannelData: () => data,
  };
}

function rig(coreOpts: Partial<CoreOptions> = {}) {
  const manifest = manifestOf({
    host: descriptor("rrrr", CHUNK_SEC, OVERLAP_MS, 2),
  });
  const built = buildProxyLayout(
    {
      manifest,
      clipsByTrack: {
        host: [clipRow({ id: "c", source_end: 8, timeline_end: 8 })],
      },
      tracks: [{ id: "host", gain_db: 0, muted: false }],
      durationSec: Number.POSITIVE_INFINITY,
      playUntilSec: null,
    },
    SR,
    new SegmentIdInterner(),
  );
  const core = new SignedRateCore({
    sampleRate: SR,
    xfadeFrames: 0,
    glideFrames: 0,
    ...coreOpts,
  });
  const fetched: number[] = [];
  const starved: number[] = [];
  let evicted = 0;
  let loads = 0;
  const supplier = new ChunkSupplier(
    {
      fetchChunk: async (ref) => {
        fetched.push(ref.index);
        return new ArrayBuffer(ref.index + 1);
      },
      decode: async (bytes) => decodedRamp(bytes.byteLength - 1),
      load: (segmentId, startFrame, channels) => {
        loads += 1;
        const res = core.load({ segmentId, startFrame, channels });
        if (res.evicted.length > 0) {
          evicted += res.evicted.length;
          supplier.onEvicted({
            type: "evicted",
            keys: res.evicted,
            bytes: 0,
            overBudget: res.overBudget,
          });
        }
      },
      playhead: () => ({
        frame: core.position,
        rate: core.rate,
        sounding: core.state === "playing" || core.state === "priming",
      }),
      sampleRate: SR,
    },
    { onFailure: () => undefined },
  );
  supplier.setTable(built.table);
  core.setLayout(built.layout);
  core.setGains([1], 1);
  core.setBounds(0, built.bounds.endSec * SR);
  let now = 0;
  const settle = async () => {
    for (let i = 0; i < 40; i++) await Promise.resolve();
  };
  const ask = async () => {
    const ranges = core.pendingNeeds(now);
    if (ranges.length > 0) supplier.onNeed({ dir: core.dir, ranges });
    await settle();
  };
  const outL = new Float32Array(Q);
  const outR = new Float32Array(Q);
  const render = async (frames: number) => {
    const out = new Float32Array(Math.ceil(frames / Q) * Q);
    for (let q = 0; q < out.length / Q; q++) {
      await ask();
      const report = core.render(outL, outR);
      for (const s of report.starved) {
        starved.push(s.frame);
        supplier.onStarved({ trackId: s.trackId, frame: s.frame });
      }
      out.set(outL, q * Q);
      now += Q;
    }
    return out;
  };
  return {
    core,
    supplier,
    built,
    fetched,
    starved,
    ask,
    render,
    settle,
    stats: () => ({ evicted, loads }),
  };
}

const value = (frame: number) => Math.fround(frame / SCALE);

describe("ChunkSupplier against the signed-rate core", () => {
  it("plays across the chunk seam forward without a gap or a doubled frame", async () => {
    const r = rig();
    r.core.seek(31000);
    await r.ask();
    r.core.play({ prime: false });
    const out = await r.render(4096);
    expect(r.starved).toEqual([]);
    expect(r.core.state).toBe("playing");
    for (let i = 0; i < out.length; i++) expect(out[i]).toBe(value(31000 + i));
    expect(r.fetched.sort((a, b) => a - b)).toEqual([0, 1]);
  });

  it("plays across the chunk seam in reverse with a steady step", async () => {
    const r = rig();
    r.core.seek(33000);
    r.core.setRate(-1);
    await r.ask();
    r.core.play({ prime: false });
    const out = await r.render(4096);
    expect(r.starved).toEqual([]);
    expect(r.core.state).toBe("playing");
    expect(Math.abs((out[0] as number) - value(33000))).toBeLessThanOrEqual(
      2 / SCALE,
    );
    for (let i = 1; i < out.length; i++)
      expect(
        Math.abs((out[i - 1] as number) - (out[i] as number) - 1 / SCALE),
      ).toBeLessThan(2e-7);
    expect(r.fetched.sort((a, b) => a - b)).toEqual([0, 1]);
  });

  it("loads the whole span of each segment from one fetch", async () => {
    const r = rig();
    r.core.seek(30000);
    await r.ask();
    expect(r.stats().loads).toBe(2);
    expect(r.fetched.sort((a, b) => a - b)).toEqual([0, 1]);
    expect(r.core.missing()).toEqual([]);
  });

  it("serves a re-need after an eviction from the decoded cache", async () => {
    const r = rig({
      budgetBytes: 130000,
      aheadFrames: 20000,
      behindFrames: 4000,
      gridFrames: 2000,
    });
    r.core.seek(2000);
    await r.ask();
    r.core.seek(50000);
    await r.ask();
    expect(r.stats().evicted).toBeGreaterThan(0);
    expect(r.fetched.sort((a, b) => a - b)).toEqual([0, 1]);
    const before = r.stats().loads;
    r.core.seek(2000);
    const ranges = r.core.pendingNeeds(100000);
    expect(ranges.length).toBeGreaterThan(0);
    r.supplier.onNeed({ dir: 1, ranges });
    expect(r.stats().loads).toBeGreaterThan(before);
    expect(r.fetched).toHaveLength(2);
    r.core.play({ prime: false });
    const out = await r.render(1024);
    for (let i = 0; i < out.length; i++) expect(out[i]).toBe(value(2000 + i));
  });

  it("is built from the same table the layout names", () => {
    const r = rig();
    const ids = r.built.layout.tracks.flatMap((t) =>
      t.segments.map((s) => s.id),
    );
    expect([...r.built.table.keys()].sort((a, b) => a - b)).toEqual(
      [...ids].sort((a, b) => a - b),
    );
  });
});
