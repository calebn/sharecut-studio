import { describe, expect, it } from "vitest";
import { muteSpansOf } from "../gainCurve";
import type { ClipEnvelope } from "../proxyMath";
import { compileEnvelope } from "./transportPlan";
import {
  CORE_DEFAULTS,
  type CoreOptions,
  planWindow,
  readCubic,
  SignedRateCore,
} from "./transportProcessor.js";
import type {
  Segment,
  StarvedInfo,
  TransportLayout,
  WindowKey,
} from "./transportProtocol";

const SR = 48000;
const Q = 128;
const DEFAULT_XFADE = Math.round(CORE_DEFAULTS.xfadeSec * SR);
const NO_ENV: Float64Array = new Float64Array(0);

type Opts = Omit<CoreOptions, "sampleRate">;
type Core = SignedRateCore;

function makeCore(opts: Opts = {}): SignedRateCore {
  const base = { sampleRate: SR, xfadeFrames: 0, glideFrames: 0 };
  return new SignedRateCore({ ...base, ...opts });
}

function seg(id: number, s: number, e: number, ch: 1 | 2 = 1, env = NO_ENV) {
  return { id, startFrame: s, endFrame: e, channels: ch, env };
}

function layoutOf(...tracks: Segment[][]): TransportLayout {
  return {
    tracks: tracks.map((segments, i) => ({ id: `t${i}`, segments })),
  };
}

function signal(n: number, f: (i: number) => number): Float32Array {
  return Float32Array.from({ length: n }, (_, i) => f(i));
}

const rampSignal = (n: number) => signal(n, (i) => i / 16384);
const dcSignal = (n: number, v: number) => signal(n, () => v);
const sineSignal = (n: number, hz: number, amp: number) =>
  signal(n, (i) => amp * Math.sin((2 * Math.PI * hz * i) / SR));

function put(c: Core, id: number, at: number, ...ch: Float32Array[]) {
  return c.load({ segmentId: id, startFrame: at, channels: ch });
}

function coreOf(end: number, tracks: Segment[][], opts: Opts = {}): Core {
  const c = makeCore(opts);
  c.setLayout(layoutOf(...tracks));
  c.setBounds(0, end);
  return c;
}

function loadSplit(c: Core, src: Float32Array, sizes = [src.length]) {
  for (let off = 0, k = 0; off < src.length; k++) {
    const len = Math.min(sizes[k % sizes.length]!, src.length - off);
    put(c, 1, off, src.slice(off, off + len));
    off += len;
  }
}

function oneTrack(src: Float32Array, opts: Opts = {}, sizes?: number[]) {
  const c = coreOf(src.length, [[seg(1, 0, src.length)]], opts);
  loadSplit(c, src, sizes);
  return c;
}

function start(c: SignedRateCore, frame: number, rate: number): void {
  c.seek(frame);
  c.setRate(rate);
  c.play({ prime: false });
}

interface Run {
  L: Float32Array;
  R: Float32Array;
  starved: StarvedInfo[];
  edges: { quantum: number; side: string; frame: number }[];
  evicted: WindowKey[];
}

function render(c: SignedRateCore, frames: number): Run {
  const quanta = Math.ceil(frames / Q);
  const L = new Float32Array(quanta * Q);
  const R = new Float32Array(quanta * Q);
  const outL = new Float32Array(Q);
  const outR = new Float32Array(Q);
  const run: Run = { L, R, starved: [], edges: [], evicted: [] };
  for (let q = 0; q < quanta; q++) {
    const rep = c.render(outL, outR);
    L.set(outL, q * Q);
    R.set(outR, q * Q);
    for (const s of rep.starved) run.starved.push({ ...s });
    if (rep.edge) run.edges.push({ quantum: q, ...rep.edge });
    for (const e of rep.evicted) run.evicted.push({ ...e });
  }
  return run;
}

function joined(...parts: Float32Array[]): Float32Array {
  return Float32Array.from(parts.flatMap((p) => Array.from(p)));
}

function span(a: Float32Array, from: number, to = a.length): number[] {
  return Array.from(a.subarray(from, to));
}

function expectFill(a: Float32Array, from: number, to: number, v: number) {
  expect(span(a, from, to)).toEqual(new Array(to - from).fill(v));
}

function monotone(a: Float32Array, from: number, to: number, sign: 1 | -1) {
  for (let i = from + 1; i < to; i++)
    if (sign * (a[i]! - a[i - 1]!) < 0) return false;
  return true;
}

function maxErr(n: number, f: (i: number) => number): number {
  let m = 0;
  for (let i = 0; i < n; i++) m = Math.max(m, Math.abs(f(i)));
  return m;
}

function maxDelta(a: Float32Array, from = 0): number {
  return maxErr(a.length - from - 1, (i) => a[from + i + 1]! - a[from + i]!);
}

function rms(a: ArrayLike<number>): number {
  let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i]! * a[i]!;
  return Math.sqrt(s / a.length);
}

function lcg(seed: number): () => number {
  let s = seed >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}

describe("SignedRateCore reading", () => {
  it("forward 1x is bit-exact across odd window seams", () => {
    const src = rampSignal(20000);
    const c = oneTrack(src, {}, [1000, 333, 4097]);
    start(c, 0, 1);
    const run = render(c, 20000);
    expect(span(run.L, 0, 20000)).toEqual(Array.from(src));
    expect(c.position).toBe(20000);
  });

  it("reverse -1x is the exact mirror and parks exactly at start", () => {
    const N = 10000;
    const src = rampSignal(N + 1);
    const c = oneTrack(src, {}, [1000, 333, 4097]);
    start(c, N, -1);
    const run = render(c, N + 112);
    expect(span(run.L, 0, N)).toEqual(Array.from(src.slice(1)).reverse());
    expect(c.position).toBe(0);
    expect(c.state).toBe("parked");
    expect(run.edges).toEqual([
      { quantum: Math.floor((N - 1) / Q), side: "start", frame: 0 },
    ]);
    const tail = span(run.L, N, N + 64);
    expect(tail.every((v) => Math.abs(v) <= src[1]!)).toBe(true);
    expectFill(run.L, N + 64, run.L.length, 0);
    expect(run.L.some((v) => Number.isNaN(v))).toBe(false);
  });

  it("±2x and ±4x box average matches the ramp midpoint and position advances exactly", () => {
    const src = rampSignal(20000);
    for (const rate of [2, 4, -2, -4]) {
      const c = oneTrack(src);
      const p0 = rate > 0 ? 1000 : 15000;
      start(c, p0, rate);
      const run = render(c, 256);
      const half = (Math.sign(rate) * (Math.abs(rate) - 1)) / 2;
      const mid = (i: number) => (p0 + rate * i + half) / 16384;
      expect(maxErr(256, (i) => run.L[i]! - mid(i))).toBeLessThan(1e-6);
      expect(c.position).toBe(p0 + rate * 256);
    }
  });

  it("±2x and ±4x reverse output mirrors forward output", () => {
    const src = sineSignal(20000, 300, 0.7);
    const n = 256;
    for (const r of [2, 4]) {
      const fwd = oneTrack(src);
      start(fwd, 1000, r);
      const f = render(fwd, n).L;
      const rev = oneTrack(src);
      start(rev, 1000 + r * (n - 1) + r - 1, -r);
      const b = render(rev, n).L;
      expect(maxErr(n, (i) => b[i]! - f[n - 1 - i]!)).toBeLessThan(1e-6);
    }
  });

  it("fractional ±0.5 ±0.75 ±1.5 reproduce a linear ramp within 1e-6", () => {
    const src = rampSignal(20000);
    for (const rate of [0.5, 0.75, 1.5, -0.5, -0.75, -1.5]) {
      const c = oneTrack(src, {}, [777, 1031]);
      const p0 = rate > 0 ? 2000.25 : 9000.5;
      start(c, p0, rate);
      const run = render(c, 512);
      const err = maxErr(512, (i) => run.L[i]! - (p0 + rate * i) / 16384);
      expect(err).toBeLessThan(1e-6);
    }
  });

  it("cubic error on a 1 kHz sine at ±0.75 stays below 1e-3 where linear would not", () => {
    const src = sineSignal(20000, 1000, 1);
    for (const rate of [0.75, -0.75]) {
      const c = oneTrack(src);
      const p0 = rate > 0 ? 3000 : 12000;
      start(c, p0, rate);
      const run = render(c, 1024);
      const at = (i: number) => p0 + rate * i;
      const exact = (i: number) => Math.sin((2 * Math.PI * 1000 * at(i)) / SR);
      const linear = (i: number) => {
        const i1 = Math.floor(at(i));
        const t = at(i) - i1;
        return src[i1]! * (1 - t) + src[i1 + 1]! * t;
      };
      const cubicErr = maxErr(1024, (i) => run.L[i]! - exact(i));
      const linearErr = maxErr(1024, (i) => linear(i) - exact(i));
      expect(cubicErr).toBeLessThan(1e-3);
      expect(linearErr).toBeGreaterThan(1e-3);
    }
  });

  it("box pre-filter at 4x attenuates a near-Nyquist tone versus k=1", () => {
    const src = sineSignal(20000, 20000, 0.5);
    const c = oneTrack(src);
    start(c, 1000, 4);
    const run = render(c, 512);
    const ref = Array.from({ length: 512 }, (_, i) => {
      const p = 1000 + 4 * i;
      const i1 = Math.floor(p);
      const [y0, y1, y2, y3] = src.subarray(i1 - 1, i1 + 3);
      return readCubic(y0!, y1!, y2!, y3!, p - i1);
    });
    expect(rms(run.L.subarray(0, 512))).toBeLessThan(0.5 * rms(ref));
  });

  it("cubic taps straddle seams at every offset forward and reverse", () => {
    const src = sineSignal(4000, 700, 0.9);
    const target = 1000.5;
    for (const rate of [1.5, -1.5]) {
      const p0 = target - rate * 10;
      const whole = oneTrack(src);
      start(whole, p0, rate);
      const expected = span(render(whole, 40).L, 0, 40);
      for (const offset of [-1, 0, 1, 2]) {
        const seam = Math.floor(target) + offset;
        const c = coreOf(src.length, [[seg(1, 0, src.length)]]);
        put(c, 1, 0, src.slice(0, seam));
        put(c, 1, seam, src.slice(seam));
        start(c, p0, rate);
        expect(span(render(c, 40).L, 0, 40)).toEqual(expected);
      }
    }
  });
});

describe("SignedRateCore rate changes", () => {
  const sine = sineSignal(60000, 100, 0.8);

  const tone = sineSignal(60000, 6000, 0.8);

  function departure(from: number, to: number, xfadeFrames: number) {
    const runs = [from, to].map((r) => {
      const c = oneTrack(tone, { xfadeFrames });
      start(c, 20000, from);
      render(c, 512);
      c.setRate(r);
      return { c, L: render(c, Q).L };
    });
    const [held, moved] = [runs[0]!, runs[1]!];
    const d = maxErr(4, (i) => moved.L[i]! - held.L[i]!);
    return { d, position: moved.c.position };
  }

  it("direction flip crossfades from the old stream on a 6 kHz tone and jumps without", () => {
    for (const [from, to] of [
      [1, -1],
      [-1, 4],
      [4, -4],
      [-4, 1],
    ]) {
      expect(departure(from!, to!, DEFAULT_XFADE).d).toBeLessThan(0.05);
      expect(departure(from!, to!, 0).d).toBeGreaterThan(0.5);
    }
  });

  it("flip leaves position continuous and the clock reports the new cursor", () => {
    const c = oneTrack(sine, { xfadeFrames: DEFAULT_XFADE });
    start(c, 20000, 1);
    render(c, 256);
    const p = c.position;
    expect(p).toBe(20256);
    c.setRate(-1);
    expect(c.position).toBe(p);
    expect(c.rate).toBe(-1);
    expect(c.dir).toBe(-1);
    render(c, 128);
    expect(c.position).toBe(p - 128);
  });

  it("same-sign rate change crossfades on a 6 kHz tone and jumps without (1x to 2x changes k)", () => {
    for (const [from, to] of [
      [1, 2],
      [1, 4],
      [-2, -4],
      [4, 1.5],
    ]) {
      expect(departure(from!, to!, DEFAULT_XFADE).d).toBeLessThan(0.05);
      expect(departure(from!, to!, 0).d).toBeGreaterThan(0.5);
    }
    expect(departure(1, 2, DEFAULT_XFADE).position).toBe(20512 + 2 * Q);
  });

  it("commands during a crossfade are coalesced and applied at fade end", () => {
    const c = oneTrack(sine, { xfadeFrames: 240 });
    start(c, 20000, 1);
    render(c, 512);
    c.setRate(2);
    const afterFirst = c.position;
    c.setRate(-1);
    c.seek(5000);
    expect(c.rate).toBe(2);
    expect(c.position).toBe(afterFirst);
    render(c, 128);
    expect(c.rate).toBe(2);
    expect(c.position).toBe(afterFirst + 256);
    render(c, 128);
    expect(c.rate).toBe(-1);
    expect(c.position).toBe(5000 - (256 - 240));
  });

  it("seek while playing is click-free with crossfade and clicks without", () => {
    const deltas = [DEFAULT_XFADE, 0].map((xfadeFrames) => {
      const c = oneTrack(sine, { xfadeFrames });
      start(c, 4800 - 512, 1);
      const a = render(c, 512).L;
      expect(c.position).toBe(4800);
      c.seek(12120);
      return maxDelta(joined(a, render(c, 512).L), 300);
    });
    expect(deltas[0]).toBeLessThan(0.05);
    expect(deltas[1]).toBeGreaterThan(0.5);
  });

  it("play fades in and pause ramps out while the cursor advances", () => {
    const c = oneTrack(dcSignal(20000, 1), { xfadeFrames: 100 });
    start(c, 1000, 1);
    const a = render(c, 256).L;
    expect(a[0]).toBeLessThan(0.05);
    expect(monotone(a, 0, 100, 1)).toBe(true);
    expectFill(a, 100, 256, 1);
    c.pause();
    expect(c.state).toBe("stopping");
    const b = render(c, 128).L;
    expect(b[0]).toBeGreaterThan(0.95);
    expect(monotone(b, 0, 100, -1)).toBe(true);
    expectFill(b, 100, 128, 0);
    expect(c.state).toBe("stopped");
    expect(c.position).toBe(1000 + 256 + 100);
  });
});

describe("SignedRateCore edges", () => {
  const half = dcSignal(1000, 0.5);

  it("-4x from frame 300 reaches 0 after exactly 75 frames then parks with a declick tail", () => {
    const c = oneTrack(half);
    start(c, 300, -4);
    const run = render(c, 128);
    expectFill(run.L, 0, 75, 0.5);
    expect(run.L[75]!).toBeGreaterThan(0);
    expect(run.L[75]!).toBeLessThan(0.5);
    expect(monotone(run.L, 75, 128, -1)).toBe(true);
    expect(run.L[127]).toBe(0);
    expect(c.position).toBe(0);
    expect(c.state).toBe("parked");
    expect(run.edges).toEqual([{ quantum: 0, side: "start", frame: 0 }]);
  });

  it("forward clamps exactly at endFrame", () => {
    const c = oneTrack(half);
    start(c, 900, 1.5);
    const run = render(c, 256);
    expect(c.position).toBe(1000);
    expect(c.state).toBe("parked");
    expect(run.edges).toEqual([{ quantum: 0, side: "end", frame: 1000 }]);
    expectFill(run.L, 128, 256, 0);
  });

  it("play at start with negative rate re-parks and re-reports edge; with positive rate resumes", () => {
    const c = oneTrack(half);
    start(c, 300, -4);
    render(c, 128);
    expect(c.state).toBe("parked");
    c.play({ prime: false });
    expect(c.state).toBe("parked");
    const again = render(c, 128);
    expect(again.edges).toEqual([{ quantum: 0, side: "start", frame: 0 }]);
    expectFill(again.L, 0, 128, 0);
    expect(c.position).toBe(0);
    c.setRate(1);
    c.play({ prime: false });
    expect(c.state).toBe("playing");
    const resumed = render(c, 128);
    expect(resumed.edges).toEqual([]);
    expect(resumed.L[0]).toBe(0.5);
    expect(c.position).toBe(128);
  });

  it("rate 0 holds position and outputs silence", () => {
    const c = oneTrack(dcSignal(4000, 0.5));
    start(c, 1000, 0);
    const run = render(c, 256);
    expect(c.state).toBe("playing");
    expect(c.position).toBe(1000);
    expectFill(run.L, 0, 256, 0);
    expect(run.edges).toEqual([]);
  });

  it("setRate rejects non-finite with RangeError and clamps to ±4", () => {
    const c = makeCore();
    expect(() => c.setRate(Number.NaN)).toThrow(RangeError);
    expect(() => c.setRate(Number.POSITIVE_INFINITY)).toThrow(RangeError);
    c.setRate(10);
    expect(c.rate).toBe(4);
    c.setRate(-9);
    expect(c.rate).toBe(-4);
    expect(c.dir).toBe(-1);
  });
});

describe("SignedRateCore supply and starvation", () => {
  it("gap between segments is silence without starved", () => {
    const c = coreOf(3000, [[seg(1, 0, 1000), seg(2, 2000, 3000)]]);
    put(c, 1, 0, dcSignal(1000, 0.5));
    put(c, 2, 2000, dcSignal(1000, 0.5));
    start(c, 500, 1);
    const run = render(c, 2048);
    expectFill(run.L, 0, 500, 0.5);
    expectFill(run.L, 500, 1500, 0);
    expectFill(run.L, 1500, 2048, 0.5);
    expect(run.starved).toEqual([]);
  });

  it("missing window inside a segment is silence, one starved report, clock advances, reload fades back in", () => {
    const c = coreOf(10000, [[seg(1, 0, 10000)]], { xfadeFrames: 64 });
    put(c, 1, 0, dcSignal(2000, 0.5));
    start(c, 1000, 1);
    const run = render(c, 1536);
    expect(c.position).toBe(2536);
    expect(run.starved).toMatchObject([{ trackIndex: 0, frame: 2000 }]);
    expectFill(run.L, 1064, 1536, 0);
    expect(run.L.some((v) => Number.isNaN(v))).toBe(false);
    put(c, 1, 2000, dcSignal(8000, 0.5));
    const back = render(c, 256);
    expect(back.starved).toEqual([]);
    expect(back.L[0]!).toBeLessThan(0.05);
    expect(monotone(back.L, 0, 64, 1)).toBe(true);
    expectFill(back.L, 64, 256, 0.5);
  });

  it("an underrun decays the last sample linearly to 0 over the 64-frame tail", () => {
    const c = coreOf(10000, [[seg(1, 0, 10000)]]);
    put(c, 1, 0, dcSignal(2000, 1));
    start(c, 1000, 1);
    const run = render(c, 1152);
    const tail = Array.from({ length: 65 }, (_, j) => (64 - j) / 64);
    expect(span(run.L, 999, 1064)).toEqual(tail);
    expectFill(run.L, 1064, 1152, 0);
  });

  it("starvation does not stall sibling tracks", () => {
    const c = coreOf(4000, [[seg(1, 0, 4000)], [seg(2, 0, 4000)]]);
    put(c, 1, 0, dcSignal(4000, 0.25));
    put(c, 2, 0, dcSignal(1000, 0.5));
    start(c, 500, 1);
    const run = render(c, 1024);
    expectFill(run.L, 0, 500, 0.75);
    expectFill(run.L, 600, 1024, 0.25);
    expect(run.starved).toMatchObject([{ trackIndex: 1, frame: 1000 }]);
    expect(c.position).toBe(1524);
  });

  function unloaded(opts: Opts = {}): SignedRateCore {
    const c = coreOf(10000, [[seg(1, 0, 10000)]], opts);
    c.seek(1000);
    c.play();
    return c;
  }

  it("priming holds the clock until the window loads", () => {
    const c = unloaded();
    expect(c.state).toBe("priming");
    const held = render(c, 384);
    expect(c.position).toBe(1000);
    expectFill(held.L, 0, 384, 0);
    expect(held.starved).toEqual([]);
    put(c, 1, 0, dcSignal(10000, 0.5));
    const run = render(c, 128);
    expect(c.state).toBe("playing");
    expect(c.position).toBe(1128);
    expect(run.L[127]).toBe(0.5);
  });

  it("priming times out after primeTimeoutFrames, plays, and reports starved", () => {
    const c = unloaded({ primeTimeoutFrames: 300 });
    const held = render(c, 256);
    expect(c.state).toBe("priming");
    expect(c.position).toBe(1000);
    expect(held.starved).toEqual([]);
    const run = render(c, 128);
    expect(c.state).toBe("playing");
    expect(run.starved).toMatchObject([{ trackIndex: 0, frame: 1000 }]);
    expect(c.position).toBe(1000 + (384 - 300));
    expect(render(c, 256).starved).toEqual([]);
  });
});

describe("SignedRateCore gain", () => {
  function playDc(n: number, env: Float64Array, from: number, rate: number) {
    const c = coreOf(n, [[seg(1, 0, n, 1, env)]]);
    put(c, 1, 0, dcSignal(n, 1));
    start(c, from, rate);
    return render(c, n).L;
  }

  function mirrorByPosition(makeEnv: () => Float64Array, n: number) {
    const fwd = playDc(n, makeEnv(), 0, 1).slice(0, n);
    const out = playDc(n, makeEnv(), n - 1, -1);
    const rev = new Float32Array(n);
    for (let i = 0; i < n - 1; i++) rev[n - 1 - i] = out[i]!;
    rev[0] = fwd[0]!;
    return { fwd, rev };
  }

  it("PWL fade on DC reverses as the time-mirrored forward output", () => {
    const env = () => Float64Array.from([0, 0, 4800, 1]);
    const { fwd, rev } = mirrorByPosition(env, 4800);
    expect(fwd[2400]!).toBeCloseTo(0.5, 6);
    expect(Array.from(rev)).toEqual(Array.from(fwd));
  });

  it("compiled clip envelope (fades, mute span, equal_power curve) mirrors within 1e-6 at -1x", () => {
    const clip: ClipEnvelope = {
      volume: [],
      timelineStartSec: 0,
      timelineEndSec: 1,
      sourceStartSec: 0,
      mute: muteSpansOf([
        { start_s: 0.3, end_s: 0.5, fade_out_ms: 10, fade_in_ms: 10 },
      ]),
      automaticMute: [],
      fadeInSec: 0.1,
      fadeOutSec: 0.2,
      fadeInCurve: "equal_power",
      fadeOutCurve: "linear",
      gainLinear: 0.8,
    };
    const env = () => compileEnvelope(clip, 0, 1, SR);
    const { fwd, rev } = mirrorByPosition(env, SR);
    expect(Math.abs(fwd[Math.round(0.4 * SR)]!)).toBeLessThan(1e-12);
    expect(fwd[Math.round(0.7 * SR)]!).toBeCloseTo(0.8, 6);
    expect(fwd[Math.round(0.05 * SR)]!).toBeLessThan(0.8);
    expect(maxErr(SR, (i) => rev[i]! - fwd[i]!)).toBeLessThan(1e-6);
  });

  it("gain glide reaches target linearly in exactly glideFrames", () => {
    const c = oneTrack(dcSignal(10000, 1), { glideFrames: 100 });
    c.setGains([0], 1);
    start(c, 0, 1);
    expectFill(render(c, 128).L, 0, 128, 0);
    c.setGains([1], 1);
    const run = render(c, 256);
    expect(maxErr(100, (i) => run.L[i]! - (i + 1) / 100)).toBeLessThan(1e-6);
    expect(run.L[98]!).toBeLessThan(1);
    expect(run.L[99]).toBe(1);
    expectFill(run.L, 100, 256, 1);
  });

  it("gain 0 track contributes nothing and two tracks sum", () => {
    const c = coreOf(4000, [[seg(1, 0, 4000)], [seg(2, 0, 4000)]]);
    put(c, 1, 0, dcSignal(4000, 0.25));
    put(c, 2, 0, dcSignal(4000, 0.5));
    c.setGains([0, 1], 1);
    start(c, 0, 1);
    expectFill(render(c, 128).L, 0, 128, 0.5);
    c.setGains([1, 1], 1);
    expectFill(render(c, 128).L, 0, 128, 0.75);
  });

  it("mono segment feeds both channels", () => {
    const src = sineSignal(4000, 440, 0.6);
    const c = oneTrack(src);
    start(c, 0, 1);
    const run = render(c, 512);
    expect(Array.from(run.R)).toEqual(Array.from(run.L));
    expect(span(run.L, 0, 512)).toEqual(Array.from(src.slice(0, 512)));
  });

  it("quantum peaks: ±0.5 sine at gain 0.5 reads 0.25, master equals max |out|, silent track 0", () => {
    const n = 4096;
    const sine = signal(n, (i) => 0.5 * Math.sin((Math.PI / 2) * i));
    const c = coreOf(n, [[seg(1, 0, n, 2)], [seg(2, 0, n)]]);
    put(c, 1, 0, sine, sine.slice());
    put(c, 2, 0, dcSignal(n, 0));
    c.setGains([0.5, 1], 1);
    start(c, 0, 1);
    const outL = new Float32Array(Q);
    const outR = new Float32Array(Q);
    c.render(outL, outR);
    const peaks = Array.from(c.quantumPeaks);
    expect(peaks.slice(0, 4)).toEqual([0.25, 0.25, 0, 0]);
    expect(peaks[4]).toBe(Math.max(...Array.from(outL, Math.abs)));
    expect(peaks[5]).toBe(Math.max(...Array.from(outR, Math.abs)));
    expect(peaks).toHaveLength(6);
    expect(peaks[4]).toBe(0.25);
  });
});

describe("SignedRateCore residency", () => {
  const W = 1000;
  const budgetOpts: Opts = {
    budgetBytes: 3 * W * 4,
    aheadFrames: 1000,
    behindFrames: 500,
    gridFrames: 100,
  };

  function residencyCore(): SignedRateCore {
    const c = coreOf(20000, [[seg(1, 0, 20000)]], budgetOpts);
    c.seek(5000);
    return c;
  }

  const win = (c: SignedRateCore, at: number) =>
    put(c, 1, at, dcSignal(W, 0.1));
  const dropped = (startFrame: number) => ({
    evicted: [{ segmentId: 1, startFrame }],
    overBudget: false,
  });

  it("eviction forward drops behind-farthest first", () => {
    const c = residencyCore();
    expect(win(c, 1000)).toEqual({ evicted: [], overBudget: false });
    win(c, 0);
    win(c, 8000);
    expect(win(c, 9000)).toEqual(dropped(0));
    expect(win(c, 5000)).toEqual(dropped(1000));
    expect(c.bytes).toBe(3 * W * 4);
  });

  it("eviction flips preference after setRate(-1)", () => {
    const c = residencyCore();
    c.setRate(-1);
    win(c, 9000);
    win(c, 8000);
    win(c, 0);
    expect(win(c, 1000)).toEqual(dropped(9000));
    expect(win(c, 5000)).toEqual(dropped(8000));
  });

  it("windows intersecting the protected window are never evicted; overBudget when only protected remain", () => {
    const c = residencyCore();
    win(c, 6600);
    win(c, 3600);
    win(c, 4600);
    expect(win(c, 5600)).toEqual(dropped(6600));
    expect(win(c, 8000)).toEqual({ evicted: [], overBudget: true });
    expect(c.bytes).toBe(4 * W * 4);
    expect(c.missing()).toEqual([]);
  });

  it("bytes equals the sum of len·channels·4 and an overlapping load fills only the gaps", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000, 2)]]);
    put(c, 1, 0, dcSignal(1000, 0.1), dcSignal(1000, 0.1));
    put(c, 1, 2000, dcSignal(500, 0.1));
    expect(c.bytes).toBe(1000 * 2 * 4 + 500 * 4);
    const res = put(c, 1, 500, dcSignal(1000, 0.3), dcSignal(1000, 0.3));
    expect(res.evicted).toEqual([]);
    expect(c.bytes).toBe(1000 * 2 * 4 + 500 * 4 + 500 * 2 * 4);
    start(c, 600, 1);
    const out = render(c, 640).L;
    expect(out[0]!).toBeCloseTo(0.1, 6);
    expect(out[600]!).toBeCloseTo(0.3, 6);
    const unknown = put(c, 99, 0, dcSignal(10, 1));
    expect(unknown).toEqual({ evicted: [], overBudget: false });
  });

  it("setLayout keeps windows of surviving segments and drops the rest", () => {
    const c = coreOf(10000, [[seg(1, 0, 5000), seg(2, 5000, 10000)]]);
    put(c, 1, 0, dcSignal(5000, 0.5));
    put(c, 2, 5000, dcSignal(5000, 0.5));
    expect(c.bytes).toBe(10000 * 4);
    const next = [seg(1, 0, 5000), seg(2, 5000, 9000), seg(3, 9000, 9500)];
    c.setLayout(layoutOf(next));
    expect(c.bytes).toBe(5000 * 4);
    start(c, 100, 1);
    const run = render(c, 128);
    expect(run.evicted).toEqual([{ segmentId: 2, startFrame: 5000 }]);
    expect(run.L[0]).toBe(0.5);
    expect(run.starved).toEqual([]);
  });

  it("planWindow is direction-aware and grid-snapped", () => {
    const fwd = { lo: 4500, hi: 6100 };
    expect(planWindow(5050, 1, 1000, 500, 100)).toEqual(fwd);
    expect(planWindow(5050, -1, 1000, 500, 100)).toEqual({
      lo: 4000,
      hi: 5600,
    });
    expect(planWindow(5050, 0, 1000, 500, 100)).toEqual(fwd);
  });

  it("missing returns only in-segment uncovered ranges nearest-first along dir", () => {
    const c = makeCore(budgetOpts);
    const a = [seg(3, 4000, 5100), seg(4, 4500, 4800)];
    c.setLayout(layoutOf(a, [seg(1, 0, 3000), seg(2, 5200, 20000)]));
    c.setBounds(0, 20000);
    put(c, 2, 5200, dcSignal(300, 0.1));
    c.seek(5000);
    expect(c.missing()).toEqual([
      { segmentId: 3, lo: 4999, hi: 5100 },
      { segmentId: 2, lo: 5500, hi: 6000 },
      { segmentId: 3, lo: 4500, hi: 4999 },
      { segmentId: 4, lo: 4500, hi: 4800 },
    ]);
    c.setRate(-1);
    expect(c.missing()).toEqual([
      { segmentId: 3, lo: 4000, hi: 5003 },
      { segmentId: 4, lo: 4500, hi: 4800 },
      { segmentId: 3, lo: 5003, hi: 5100 },
    ]);
  });

  it("pendingNeeds suppresses repeats within requestTtlFrames then re-offers", () => {
    const c = makeCore({ ...budgetOpts, requestTtlFrames: 1000 });
    c.setLayout(layoutOf([seg(1, 0, 20000)]));
    c.seek(5000);
    const first = c.pendingNeeds(0);
    expect(first).toEqual([
      { segmentId: 1, lo: 4999, hi: 6000 },
      { segmentId: 1, lo: 4500, hi: 4999 },
    ]);
    expect(c.pendingNeeds(500)).toEqual([]);
    expect(c.pendingNeeds(999)).toEqual([]);
    expect(c.pendingNeeds(1000)).toEqual(first);
  });

  it("random walk of seeks and rates under a tiny budget never starves a supplied track", () => {
    const N = 200000;
    const src = sineSignal(N, 220, 0.5);
    const budgetBytes = 12000 * 4;
    const tiny = { budgetBytes, aheadFrames: 4000, behindFrames: 1000 };
    const c = coreOf(N, [[seg(1, 0, N)]], { ...tiny, gridFrames: 500 });
    const rand = lcg(5677);
    const pick = <T>(xs: T[]) => xs[Math.floor(rand() * xs.length)]!;
    const rates = [-4, -2, -1.5, -1, -0.75, 0.5, 1, 1.25, 2, 4];
    let now = 0;
    const supply = () => {
      for (const r of c.pendingNeeds(now))
        put(c, r.segmentId, r.lo, src.slice(r.lo, r.hi));
    };
    const outL = new Float32Array(Q);
    const outR = new Float32Array(Q);
    let starved = 0;
    let rendered = 0;
    c.play({ prime: false });
    for (let step = 0; step < 400; step++) {
      const roll = rand();
      if (roll < 0.15) c.seek(Math.floor(rand() * N));
      else if (roll < 0.4) c.setRate(pick(rates));
      if (c.state === "parked") c.setRate(-c.rate || 1);
      if (c.state !== "playing") c.play({ prime: false });
      supply();
      starved += c.render(outL, outR).starved.length;
      rendered++;
      now += Q;
      supply();
    }
    expect(rendered).toBe(400);
    expect(starved).toBe(0);
    expect(c.bytes).toBeLessThanOrEqual(3 * budgetBytes);
  });
});
