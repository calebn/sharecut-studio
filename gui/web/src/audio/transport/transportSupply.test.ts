import { describe, expect, it } from "vitest";
import { type CoreOptions, SignedRateCore } from "./transportProcessor.js";
import type { NeedRange, Segment, StarvedInfo } from "./transportProtocol";

const SR = 48000;
const Q = 128;
const NO_ENV: Float64Array = new Float64Array(0);

type Opts = Omit<CoreOptions, "sampleRate">;
type Core = SignedRateCore;

function seg(id: number, s: number, e: number, ch: 1 | 2 = 1, env = NO_ENV) {
  return { id, startFrame: s, endFrame: e, channels: ch, env } as Segment;
}

function coreOf(end: number, tracks: Segment[][], opts: Opts = {}): Core {
  const c = new SignedRateCore({
    sampleRate: SR,
    xfadeFrames: 0,
    glideFrames: 0,
    ...opts,
  });
  c.setLayout({
    tracks: tracks.map((segments, i) => ({ id: `t${i}`, segments })),
  });
  c.setBounds(0, end);
  return c;
}

const ramp = (n: number) => Float32Array.from({ length: n }, (_, i) => i / n);
const dc = (n: number, v: number) => new Float32Array(n).fill(v);

function put(c: Core, id: number, at: number, ...ch: Float32Array[]) {
  return c.load({ segmentId: id, startFrame: at, channels: ch });
}

function start(c: Core, frame: number, rate: number): void {
  c.seek(frame);
  c.setRate(rate);
  c.play({ prime: false });
}

function render(c: Core, frames: number) {
  const quanta = Math.ceil(frames / Q);
  const L = new Float32Array(quanta * Q);
  const R = new Float32Array(quanta * Q);
  const outL = new Float32Array(Q);
  const outR = new Float32Array(Q);
  const starved: StarvedInfo[] = [];
  const edges: string[] = [];
  for (let q = 0; q < quanta; q++) {
    const rep = c.render(outL, outR);
    L.set(outL, q * Q);
    R.set(outR, q * Q);
    for (const s of rep.starved) starved.push({ ...s });
    if (rep.edge) edges.push(rep.edge.side);
  }
  return { L, R, starved, edges };
}

function lcg(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}

const frames = (rs: NeedRange[]) => rs.reduce((n, r) => n + r.hi - r.lo, 0);
const hasNaN = (a: Float32Array) => a.some((v) => Number.isNaN(v));

function maxStep(...parts: Float32Array[]): number {
  const all = parts.flatMap((p) => Array.from(p));
  return Math.max(...all.slice(1).map((v, i) => Math.abs(v - all[i]!)));
}

describe("SignedRateCore fractional bounds", () => {
  function play(s: number, e: number, from: number, rate: number) {
    const c = coreOf(60000, [[seg(1, s, e)]]);
    put(c, 1, 0, ramp(60000));
    start(c, from, rate);
    return render(c, 1024).L;
  }

  it("fractional segment bounds are rounded to whole frames and render finite output", () => {
    for (const [from, rate] of [
      [1000.5, 1],
      [30000, 1],
    ] as const) {
      const out = play(1000.5, 50000.25, from, rate);
      expect(hasNaN(out)).toBe(false);
      expect(Array.from(out)).toEqual(
        Array.from(play(1001, 50000, from, rate)),
      );
    }
    const out = play(100.25, 1000, 100.25, 1.5);
    expect(hasNaN(out)).toBe(false);
    expect(Array.from(out)).toEqual(Array.from(play(100, 1000, 100.25, 1.5)));
  });

  it("random walk with fractional segment and timeline bounds never emits NaN", () => {
    const N = 60000;
    const src = ramp(N);
    const segs = [seg(1, 100.3, 30000.7), seg(2, 30000.7, 59999.4)];
    const opts = { aheadFrames: 4000, behindFrames: 1000, gridFrames: 500 };
    const c = coreOf(N, [segs, [seg(3, 40.6, 45000.5, 2)]], opts);
    c.setBounds(50.25, 59990.75);
    const rand = lcg(5678);
    const rates = [-4, -2, -1.5, -1, -0.75, 0.5, 1, 1.25, 2, 4];
    const outL = new Float32Array(Q);
    const outR = new Float32Array(Q);
    let now = 0;
    c.play({ prime: false });
    for (let step = 0; step < 400; step++) {
      const roll = rand();
      if (roll < 0.15) c.seek(rand() * N);
      else if (roll < 0.4) c.setRate(rates[Math.floor(rand() * rates.length)]!);
      else if (roll < 0.45) c.pause();
      if (c.state === "parked") c.setRate(-c.rate || 1);
      if (c.state === "stopped" || c.state === "parked") c.play();
      for (const r of c.pendingNeeds(now)) {
        const pcm = src.slice(r.lo, r.hi);
        put(c, r.segmentId, r.lo, pcm, pcm.slice());
      }
      c.render(outL, outR);
      now += Q;
      expect(hasNaN(outL) || hasNaN(outR)).toBe(false);
      expect(c.position).toBeGreaterThanOrEqual(50.25);
      expect(c.position).toBeLessThanOrEqual(59990.75);
    }
  });

  it("load ignores a non-integer startFrame", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]]);
    const before = c.missing();
    expect(put(c, 1, 10.5, dc(100, 1))).toEqual({
      evicted: [],
      overBudget: false,
    });
    expect(c.bytes).toBe(0);
    expect(c.missing()).toEqual(before);
  });
});

describe("SignedRateCore overlapping loads", () => {
  it("a load overlapping resident windows fills only the gaps and evicts nothing", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]]);
    put(c, 1, 0, dc(400, 0.1));
    expect(c.bytes).toBe(1600);
    expect(put(c, 1, 100, dc(10, 0.9))).toEqual({
      evicted: [],
      overBudget: false,
    });
    expect(c.bytes).toBe(1600);
    expect(put(c, 1, 300, dc(400, 0.3)).evicted).toEqual([]);
    expect(c.bytes).toBe(700 * 4);
    expect(c.missing()).toEqual([{ segmentId: 1, lo: 700, hi: 1000 }]);
    start(c, 0, 1);
    const out = render(c, 768).L;
    expect(out[150]).toBeCloseTo(0.1, 6);
    expect(out[350]).toBeCloseTo(0.1, 6);
    expect(out[500]).toBeCloseTo(0.3, 6);
  });

  it("an overlapping load at the playing head never starves the cursor", () => {
    const src = ramp(5000);
    const c = coreOf(5000, [[seg(1, 0, 5000)]]);
    put(c, 1, 0, src.slice(0, 2000));
    start(c, 500, 1);
    const first = render(c, 128);
    expect(put(c, 1, 1900, src.slice(1900)).evicted).toEqual([]);
    const run = render(c, 4 * Q);
    expect([...first.starved, ...run.starved]).toEqual([]);
    expect(Array.from(run.L)).toEqual(Array.from(src.slice(628, 628 + 4 * Q)));
  });
});

describe("SignedRateCore interval need suppression", () => {
  const small = { aheadFrames: 1000, behindFrames: 500, gridFrames: 100 };

  it("a range loaded in chunks is never re-requested while its remainder is in flight", () => {
    const c = coreOf(SR * 900, [[seg(1, 0, SR * 900)]]);
    c.seek(SR * 600);
    const asked = c.pendingNeeds(0);
    expect(frames(asked)).toBe(SR * 150);
    const chunk = new Float32Array(SR * 10);
    let again = 0;
    let now = 0;
    for (const r of asked)
      for (let at = r.lo; at < r.hi; at += chunk.length) {
        put(c, 1, at, chunk.subarray(0, Math.min(chunk.length, r.hi - at)));
        now += Q;
        again += frames(c.pendingNeeds(now));
      }
    expect(now).toBeLessThan(SR * 2);
    expect(again).toBe(0);
    expect(c.missing()).toEqual([]);
  });

  it("advancing across a grid line requests only the newly planned span", () => {
    const c = coreOf(20000, [[seg(1, 0, 20000)]], small);
    c.seek(4980);
    expect(frames(c.pendingNeeds(0))).toBe(6000 - 4400);
    c.play({ prime: false });
    render(c, 128);
    expect(c.position).toBe(5108);
    expect(c.pendingNeeds(Q)).toEqual([{ segmentId: 1, lo: 6000, hi: 6200 }]);
  });

  it("an evicted span is re-offered at once while the rest of its request stays suppressed", () => {
    const opts = { ...small, budgetBytes: 3 * 500 * 4 };
    const c = coreOf(20000, [[seg(1, 0, 20000)]], opts);
    c.seek(1000);
    expect(frames(c.pendingNeeds(0))).toBe(1500);
    put(c, 1, 1000, dc(500, 0.1));
    c.seek(10000);
    expect(frames(c.pendingNeeds(1))).toBe(1500);
    put(c, 1, 10000, dc(500, 0.1));
    put(c, 1, 10500, dc(500, 0.1));
    expect(put(c, 1, 9500, dc(500, 0.1)).evicted).toEqual([
      { segmentId: 1, startFrame: 1000 },
    ]);
    c.seek(1000);
    expect(c.pendingNeeds(2)).toEqual([{ segmentId: 1, lo: 1000, hi: 1500 }]);
  });
});

describe("SignedRateCore coalesced commands", () => {
  const sine = Float32Array.from(
    { length: 60000 },
    (_, i) => 0.8 * Math.sin((2 * Math.PI * 100 * i) / SR),
  );

  it("seek and rate coalesced behind a fade report pending until applied at fade end", () => {
    const c = coreOf(60000, [[seg(1, 0, 60000)]], { xfadeFrames: 240 });
    put(c, 1, 0, sine);
    start(c, 20000, 1);
    render(c, 512);
    expect(c.pending).toBe(false);
    c.setRate(2);
    expect(c.pending).toBe(false);
    c.setRate(-1);
    expect(c.pending).toBe(true);
    c.seek(5000);
    expect(c.pending).toBe(true);
    render(c, 128);
    expect(c.pending).toBe(true);
    render(c, 128);
    expect(c.pending).toBe(false);
    expect(c.rate).toBe(-1);
  });

  it("reaching a bound while a seek is pending continues playing from the seek target without an edge", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]], { xfadeFrames: 240 });
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 600, 1);
    render(c, 256);
    c.setRate(2);
    c.seek(300);
    const run = render(c, 3 * Q);
    expect(run.edges).toEqual([]);
    expect(c.state).toBe("playing");
    expect(c.pending).toBe(false);
    expect(c.position).toBe(300 + 2 * (3 * Q - 240));
    const after = render(c, Q);
    expect(after.edges).toEqual([]);
    expect(after.L[Q - 1]).toBe(0.5);
  });

  it("setBounds re-clamps a coalesced seek pending in a crossfade", () => {
    for (const pause of [false, true]) {
      const c = coreOf(100000, [[seg(1, 0, 100000)]], { xfadeFrames: 240 });
      put(c, 1, 0, dc(100000, 0.5));
      start(c, 1000, 1);
      render(c, Q);
      c.seek(20000);
      c.seek(10000);
      c.setBounds(50000, 60000);
      if (pause) c.pause();
      for (let q = 0; q < 8; q++) {
        render(c, Q);
        expect(c.position).toBeGreaterThanOrEqual(50000);
        expect(c.position).toBeLessThanOrEqual(60000);
      }
      expect(c.pending).toBe(false);
      expect(c.state).toBe(pause ? "stopped" : "playing");
      if (pause) expect(c.position).toBe(50000);
    }
  });

  it("setBounds clamps a coalesced seek above the range to the end bound", () => {
    for (const pause of [false, true]) {
      const c = coreOf(100000, [[seg(1, 0, 100000)]], { xfadeFrames: 240 });
      put(c, 1, 0, dc(100000, 0.5));
      start(c, 1000, 1);
      render(c, Q);
      c.seek(20000);
      c.seek(90000);
      c.setBounds(50000, 60000);
      if (pause) c.pause();
      render(c, 8 * Q);
      expect(c.pending).toBe(false);
      expect(c.position).toBe(60000);
    }
  });

  it("a seek coalesced behind a fade is crossfaded in at fade end on a 6 kHz tone", () => {
    const tone = Float32Array.from(
      { length: 60000 },
      (_, i) => 0.8 * Math.sin((2 * Math.PI * 6000 * i) / SR),
    );
    const departure = (xfadeFrames: number) => {
      const runs = [false, true].map((second) => {
        const c = coreOf(60000, [[seg(1, 0, 60000)]], { xfadeFrames });
        put(c, 1, 0, tone);
        start(c, 20000, 1);
        render(c, 512);
        c.seek(30000);
        render(c, Q);
        if (second) c.seek(40004);
        return render(c, 2 * Q).L;
      });
      const d = [0, 1, 2, 3].map(
        (j) => runs[1]![112 + j]! - runs[0]![112 + j]!,
      );
      return Math.max(...d.map(Math.abs));
    };
    expect(departure(240)).toBeLessThan(0.05);
    expect(departure(0)).toBeGreaterThan(0.5);
  });
});

describe("SignedRateCore reverse priming and cursor split", () => {
  it("reverse play parked at a segment end primes until the window below the end loads", () => {
    const c = coreOf(10000, [[seg(1, 0, 10000)]]);
    put(c, 1, 0, dc(2000, 0.5));
    c.seek(10000);
    c.setRate(-1);
    c.play();
    expect(c.state).toBe("priming");
    const held = render(c, 256);
    expect(c.state).toBe("priming");
    expect(c.position).toBe(10000);
    expect(held.starved).toEqual([]);
    put(c, 1, 9000, dc(1000, 0.5));
    const run = render(c, 128);
    expect(c.state).toBe("playing");
    expect(run.starved).toEqual([]);
    expect(run.L[127]).toBe(0.5);
  });

  it("reverse -1x across two abutting segments plays every frame of the cut", () => {
    const N = 1000;
    const src = ramp(2 * N);
    const c = coreOf(2 * N, [[seg(1, 0, N), seg(2, N, 2 * N)]]);
    put(c, 1, 0, src.slice(0, N));
    put(c, 2, N, src.slice(N));
    start(c, 2 * N - 1, -1);
    const run = render(c, 2 * N - 1);
    expect(Array.from(run.L.slice(0, 2 * N - 1))).toEqual(
      Array.from(src.slice(1)).reverse(),
    );
  });

  it("missing splits a range that straddles the cursor and lists the ahead piece first in both directions", () => {
    const c = coreOf(SR * 900, [[seg(1, 0, SR * 900)]]);
    c.seek(SR * 600);
    expect(c.missing()).toEqual([
      { segmentId: 1, lo: SR * 600 - 1, hi: SR * 720 },
      { segmentId: 1, lo: SR * 570, hi: SR * 600 - 1 },
    ]);
    c.setRate(-1);
    expect(c.missing()).toEqual([
      { segmentId: 1, lo: SR * 480, hi: SR * 600 + 3 },
      { segmentId: 1, lo: SR * 600 + 3, hi: SR * 630 },
    ]);
  });
});

describe("SignedRateCore bound holds, recovery and cubic support", () => {
  const near = {
    aheadFrames: 4000,
    behindFrames: 1000,
    gridFrames: 500,
    xfadeFrames: 240,
  };

  function firstNeedOnly(c: Core): void {
    const [first] = c.missing();
    put(c, first!.segmentId, first!.lo, dc(first!.hi - first!.lo, 0.5));
  }

  it("a seek onto the end bound and a second seek in the same quantum keep crossfading", () => {
    const c = coreOf(40000, [[seg(1, 0, 48000)]], { xfadeFrames: 240 });
    put(
      c,
      1,
      0,
      Float32Array.from({ length: 48000 }, (_, i) => (i < 20000 ? 0.5 : -0.5)),
    );
    start(c, 1000, 1);
    const before = render(c, 4 * Q);
    c.seek(40000);
    c.seek(2000);
    const after = render(c, 3 * Q);
    expect(after.edges).toEqual([]);
    expect(c.state).toBe("playing");
    expect(maxStep(before.L.subarray(-1), after.L)).toBeLessThan(0.02);
  });

  it("a starvation shorter than the declick tail recovers from the decayed level", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], { xfadeFrames: 240 });
    put(c, 1, 0, dc(1000, 0.5));
    put(c, 1, 1010, dc(3990, 0.5));
    start(c, 500, 1);
    const run = render(c, 8 * Q);
    expect(run.starved).toEqual([
      { trackIndex: 0, trackId: "t0", frame: 1000 },
    ]);
    expect(maxStep(run.L)).toBeLessThan(0.02);
    expect(run.L[1023]).toBeCloseTo(0.5, 6);
  });

  it("a cold fractional play with only the first need loaded starts without starving", () => {
    for (const [rate, at] of [
      [1, 20000.5],
      [-1, 20000.5],
      [0.5, 20000.25],
      [2.5, 20000.5],
    ] as const) {
      const c = coreOf(48000, [[seg(1, 0, 48000)]], near);
      c.setRate(rate);
      c.seek(at);
      firstNeedOnly(c);
      c.play();
      const run = render(c, Q);
      expect(c.state).toBe("playing");
      expect(run.starved).toEqual([]);
    }
  });

  it("priming waits for every cubic tap around a fractional start", () => {
    for (const [rate, lo, hi] of [
      [1, 20000, 30000],
      [-1, 10000, 20002],
    ] as const) {
      const c = coreOf(48000, [[seg(1, 0, 48000)]], near);
      put(c, 1, lo, dc(hi - lo, 0.5));
      c.setRate(rate);
      c.seek(20000.5);
      c.play();
      const held = render(c, Q);
      expect(c.state).toBe("priming");
      expect(held.starved).toEqual([]);
    }
  });

  it("a fractional seek while playing with only the first need loaded neither cuts nor starves", () => {
    for (const rate of [1, -1, 2.5]) {
      const c = coreOf(48000, [[seg(1, 0, 48000)]], near);
      put(c, 1, 0, dc(12000, 0.5));
      start(c, 6000, rate);
      const before = render(c, 4 * Q);
      c.seek(30000.5);
      firstNeedOnly(c);
      const after = render(c, 4 * Q);
      expect(after.starved).toEqual([]);
      expect(maxStep(before.L, after.L)).toBeLessThan(0.02);
      expect(after.L[4 * Q - 1]).toBeCloseTo(0.5, 6);
    }
  });

  it("reverse play from an abutting seam primes until the segment above the seam loads", () => {
    const c = coreOf(2000, [[seg(1, 0, 1000), seg(2, 1000, 2000)]], near);
    put(c, 1, 0, dc(1000, 0.5));
    c.setRate(-1);
    c.seek(1000);
    c.play();
    const held = render(c, Q);
    expect(c.state).toBe("priming");
    expect(held.starved).toEqual([]);
    put(c, 2, 1000, dc(1000, 0.5));
    const run = render(c, Q);
    expect(c.state).toBe("playing");
    expect(run.starved).toEqual([]);
  });
});

describe("SignedRateCore pause, replay, gains and channels", () => {
  it("pause while priming stops and a later load does not start playback", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]]);
    c.seek(100);
    c.play();
    expect(c.state).toBe("priming");
    c.pause();
    put(c, 1, 0, dc(5000, 0.5));
    const run = render(c, 2 * Q);
    expect(c.state).toBe("stopped");
    expect(run.L.every((v) => v === 0)).toBe(true);
  });

  it("playing again after an edge park fades in from silence", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]], { xfadeFrames: 240 });
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 600, 1);
    render(c, 4 * Q);
    expect(c.state).toBe("parked");
    c.seek(100);
    c.play({ prime: false });
    expect(Math.abs(render(c, Q).L[0]!)).toBeLessThan(0.01);
  });

  it("a muted track stays muted across a layout change", () => {
    const segs = [seg(1, 0, 1000)];
    const c = coreOf(1000, [segs]);
    c.setGains([0], 1);
    c.setLayout({ tracks: [{ id: "t0", segments: segs }] });
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 0, 1);
    expect(render(c, 2 * Q).L.every((v) => v === 0)).toBe(true);
  });

  it("stereo keeps left and right apart while playing and in the edge declick tail", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000, 2)]]);
    put(c, 1, 0, dc(1000, 0.5), dc(1000, -0.25));
    start(c, 950, 1);
    const run = render(c, Q);
    expect(run.edges).toEqual(["end"]);
    expect(run.R[10]).toBe(-0.25);
    expect(run.L[60]).not.toBe(0);
    expect(run.R[60]! / run.L[60]!).toBeCloseTo(-0.5, 6);
  });

  it("an envelope holds its first and last gain outside its breakpoints", () => {
    const env = Float64Array.from([100, 0.2, 200, 0.8]);
    const c = coreOf(1000, [[seg(1, 0, 1000, 1, env)]]);
    put(c, 1, 0, dc(1000, 1));
    start(c, 0, 1);
    const run = render(c, 3 * Q);
    expect(run.L[50]).toBeCloseTo(0.2, 6);
    expect(run.L[300]).toBeCloseTo(0.8, 6);
  });

  it("abutting segments with a fractional shared edge never sum a frame twice", () => {
    const c = coreOf(300, [[seg(1, 0, 99.4), seg(2, 99.4, 300)]]);
    put(c, 1, 0, dc(300, 0.5));
    put(c, 2, 0, dc(300, 0.5));
    start(c, 0, 1);
    const run = render(c, 2 * Q);
    expect(Math.max(...run.L)).toBeLessThanOrEqual(0.5);
    expect(run.L[99]).toBe(0.5);
  });
});

describe("SignedRateCore repeat starvation and bound holds", () => {
  const x240 = { xfadeFrames: 240 };

  it("a second short hole during a recovery ramp keeps the ramp level", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], x240);
    put(c, 1, 0, dc(1000, 0.5));
    put(c, 1, 1100, dc(20, 0.5));
    put(c, 1, 1121, dc(3879, 0.5));
    start(c, 500, 1);
    expect(maxStep(render(c, 8 * Q).L)).toBeLessThan(0.02);
  });

  it("a second starvation during the recovery ramp decays from the ramped level", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], x240);
    put(c, 1, 0, dc(1000, 0.5));
    put(c, 1, 1010, dc(10, 0.5));
    start(c, 500, 1);
    expect(maxStep(render(c, 8 * Q).L)).toBeLessThan(0.02);
  });

  it("priming into an unloaded region after an earlier recovery stays silent", () => {
    const c = coreOf(20000, [[seg(1, 0, 20000)]], {
      ...x240,
      primeTimeoutFrames: 128,
    });
    put(c, 1, 0, dc(1000, 0.5));
    put(c, 1, 1010, dc(3990, 0.5));
    start(c, 500, 1);
    render(c, 8 * Q);
    c.pause();
    render(c, 4 * Q);
    expect(c.state).toBe("stopped");
    c.seek(10000);
    c.play();
    const run = render(c, 6 * Q);
    expect(c.state).toBe("playing");
    expect(run.L.every((v) => v === 0)).toBe(true);
  });

  it("reaching the start bound in reverse while a seek is pending continues from the seek target", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]], x240);
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 400, -1);
    render(c, 256);
    c.setRate(-2);
    c.seek(700);
    const run = render(c, 3 * Q);
    expect(run.edges).toEqual([]);
    expect(c.state).toBe("playing");
    expect(c.position).toBe(700 - 2 * (3 * Q - 240));
  });

  it("a held cursor never passes an end bound that lies inside a segment", () => {
    const c = coreOf(1000, [[seg(1, 0, 2000)]], x240);
    const src = Float32Array.from({ length: 2000 }, (_, i) =>
      i < 1000 ? 0.5 : -(i - 1000) / 100,
    );
    put(c, 1, 0, src);
    start(c, 600, 1);
    render(c, 256);
    c.setRate(2);
    c.seek(300);
    for (let q = 0; q < 3; q++) {
      const run = render(c, Q);
      expect(c.position).toBeLessThanOrEqual(1000);
      expect(Math.min(...run.L)).toBeGreaterThan(-0.02);
    }
  });

  it("a pending rate at the end bound parks with an edge and keeps the new rate", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]], x240);
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 600, 1);
    render(c, 256);
    c.setRate(2);
    c.setRate(-1);
    const run = render(c, 3 * Q);
    expect(run.edges).toEqual(["end"]);
    expect(c.state).toBe("parked");
    expect(c.rate).toBe(-1);
  });

  it("seeking away from an edge park reports stopped", () => {
    const c = coreOf(1000, [[seg(1, 0, 1000)]], x240);
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 900, 1);
    render(c, 2 * Q);
    expect(c.state).toBe("parked");
    c.seek(500);
    expect(c.state).toBe("stopped");
  });
});

describe("SignedRateCore dropout recovery on tonal content", () => {
  const x240 = { xfadeFrames: 240 };
  const N = 48000;
  const tone = Float32Array.from(
    { length: N },
    (_, i) => 0.5 * Math.sin((2 * Math.PI * 1100 * i) / SR),
  );

  function toneRun(rate: number, from: number, hole: number[] | null) {
    const c = coreOf(N, [[seg(1, 0, N)]], x240);
    if (hole) {
      put(c, 1, 0, tone.subarray(0, hole[0]));
      put(c, 1, hole[1]!, tone.subarray(hole[1]));
    } else put(c, 1, 0, tone);
    start(c, from, rate);
    return maxStep(render(c, 24 * Q).L.subarray(300));
  }

  it("a 20-frame dropout in a 1100 Hz tone resumes without a step", () => {
    expect(toneRun(1, 1000, [2000, 2020])).toBeLessThan(0.08);
  });

  it("a short dropout never steps more than the tone itself at 1x, -1x, 2x and 4x", () => {
    for (const rate of [1, -1, 2, 4]) {
      const from = rate > 0 ? 10000.5 : 38000.5;
      const own = toneRun(rate, from, null);
      for (const len of [5, 20, 63]) {
        const at = Math.round(from + rate * 1500);
        const hole = rate > 0 ? [at, at + len] : [at - len, at];
        expect(toneRun(rate, from, hole)).toBeLessThan(own * 1.15);
      }
    }
  });

  it("a 32-frame second hole during a recovery ramp keeps the ramp level", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], x240);
    put(c, 1, 0, dc(1000, 0.5));
    put(c, 1, 1032, dc(10, 0.5));
    put(c, 1, 1074, dc(3926, 0.5));
    start(c, 500, 1);
    const run = render(c, 8 * Q);
    expect(maxStep(run.L)).toBeLessThan(0.02);
    expect(run.L[735]).toBeLessThan(0.48);
    expect(run.L[760]).toBeCloseTo(0.5, 6);
  });

  it("play during a pause fade-out resumes without a step", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], x240);
    put(c, 1, 0, dc(5000, 0.5));
    start(c, 100, 1);
    const a = render(c, 4 * Q);
    c.pause();
    const b = render(c, Q);
    c.play({ prime: false });
    const d = render(c, 2 * Q);
    expect(maxStep(a.L, b.L, d.L)).toBeLessThan(0.02);
  });
});
