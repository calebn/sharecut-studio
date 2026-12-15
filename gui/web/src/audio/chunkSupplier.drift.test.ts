import { describe, expect, it } from "vitest";
import { clipRow, descriptor, manifestOf } from "../test/proxyFixtures";
import { ChunkSupplier, type DecodedChunk } from "./chunkSupplier";
import { buildProxyLayout, SegmentIdInterner } from "./proxyLayout";
import { chunkFileStartSec } from "./proxyMath";
import { SignedRateCore } from "./transport/transportProcessor.js";

const SR = 8000;
const Q = 128;
const CHUNK_SEC = 4;
const OVERLAP_MS = 200;
const DRIFT_PPM = 1000;
const DRIFT_SCALE = 1 + DRIFT_PPM * 1e-6;
const TONE_HZ = 220;

/** A recording of a steady tone: frame i of the source is at i / SR seconds. */
const tone = (sourceSec: number) =>
  0.5 * Math.sin(2 * Math.PI * TONE_HZ * sourceSec);

function decodedTone(index: number): DecodedChunk {
  const start = Math.round(
    chunkFileStartSec(index, CHUNK_SEC, OVERLAP_MS) * SR,
  );
  const length = Math.round((CHUNK_SEC + 2 * (OVERLAP_MS / 1000)) * SR);
  const data = Float32Array.from({ length }, (_, i) => tone((start + i) / SR));
  return {
    length,
    numberOfChannels: 1,
    getChannelData: () => data,
  };
}

function rig() {
  const manifest = manifestOf({
    host: descriptor("rrrr", CHUNK_SEC, OVERLAP_MS, 2),
  });
  const built = buildProxyLayout(
    {
      manifest,
      clipsByTrack: {
        host: [
          clipRow({
            id: "c",
            source_end: 8,
            timeline_end: 8 * DRIFT_SCALE,
            timing: { steps: [], drift_ppm: DRIFT_PPM },
            timing_steps: 0,
          }),
        ],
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
      decode: async (bytes) => decodedTone(bytes.byteLength - 1),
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

describe("ChunkSupplier plays a drifting clip at its rate (#5589)", () => {
  it("lays each chunk's segment onto the timeline at the rate", () => {
    const { built } = rig();
    const segs = [...built.table.values()].sort(
      (a, b) => a.startFrame - b.startFrame,
    );
    expect(segs).toHaveLength(2);
    const [first, second] = segs as [(typeof segs)[0], (typeof segs)[0]];
    expect(first.startFrame).toBe(0);
    // The seam is source second 4, played at 4.004 s.
    expect(first.endFrame).toBe(Math.round(4 * DRIFT_SCALE * SR));
    expect(second.startFrame).toBe(first.endFrame);
    expect(second.endFrame).toBe(Math.round(8 * DRIFT_SCALE * SR));
    expect(second.drift?.scale).toBe(DRIFT_SCALE);
    expect(second.drift?.pcmStartExact).toBeCloseTo(
      chunkFileStartSec(1, CHUNK_SEC, OVERLAP_MS) * DRIFT_SCALE * SR,
      9,
    );
  });

  it("plays the source at its rate across the chunk seam", async () => {
    const r = rig();
    const from = 31000;
    r.core.seek(from);
    await r.ask();
    r.core.play({ prime: false });
    const out = await r.render(4096);
    expect(r.starved).toEqual([]);
    let worst = 0;
    for (let i = 0; i < out.length; i++) {
      const sourceSec = (from + i) / SR / DRIFT_SCALE;
      worst = Math.max(worst, Math.abs((out[i] as number) - tone(sourceSec)));
    }
    expect(worst).toBeLessThan(1e-4);
  });
});
