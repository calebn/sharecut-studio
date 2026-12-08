import { describe, expect, it } from "vitest";
import { type CoreOptions, SignedRateCore } from "./transportProcessor.js";
import type {
  NeedRange,
  Segment,
  StarvedInfo,
  TransportTrack,
  WindowKey,
} from "./transportProtocol";

const SR = 48000;
const Q = 128;
const NO_ENV: Float64Array = new Float64Array(0);

type Opts = Omit<CoreOptions, "sampleRate">;
type Core = SignedRateCore;

function seg(id: number, s: number, e: number, env = NO_ENV): Segment {
  return { id, startFrame: s, endFrame: e, channels: 1, env };
}

const tracksOf = (...tracks: Segment[][]): TransportTrack[] =>
  tracks.map((segments, i) => ({ id: `t${i}`, segments }));

function coreOf(end: number, tracks: Segment[][], opts: Opts = {}): Core {
  const c = new SignedRateCore({
    sampleRate: SR,
    xfadeFrames: 0,
    glideFrames: 0,
    ...opts,
  });
  c.setLayout({ tracks: tracksOf(...tracks) });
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
  const outL = new Float32Array(Q);
  const outR = new Float32Array(Q);
  const starved: StarvedInfo[] = [];
  const edges: string[] = [];
  const evicted: WindowKey[] = [];
  for (let q = 0; q < quanta; q++) {
    const rep = c.render(outL, outR);
    L.set(outL, q * Q);
    for (const s of rep.starved) starved.push({ ...s });
    for (const e of rep.evicted) evicted.push({ ...e });
    if (rep.edge) edges.push(rep.edge.side);
  }
  return { L, starved, edges, evicted };
}

function maxStep(...parts: Float32Array[]): number {
  const all = parts.flatMap((p) => Array.from(p));
  return Math.max(...all.slice(1).map((v, i) => Math.abs(v - all[i]!)));
}

const frames = (rs: NeedRange[]) => rs.reduce((n, r) => n + r.hi - r.lo, 0);

function holed(to = 1010) {
  const c = coreOf(5000, [[seg(1, 0, 5000)]], { xfadeFrames: 240 });
  put(c, 1, 0, dc(1000, 0.5));
  put(c, 1, to, dc(5000 - to, 0.5));
  return c;
}

function twin(
  make: () => Core,
  before: (c: Core) => void,
  resend: (c: Core) => void,
  after: number,
) {
  const runs = [false, true].map((again) => {
    const c = make();
    before(c);
    const a = render(c, 5 * Q);
    if (again) resend(c);
    const b = render(c, after);
    return { c, L: [...a.L, ...b.L], starved: [...a.starved, ...b.starved] };
  });
  return { ref: runs[0]!, got: runs[1]! };
}

const dup = () => ({
  tracks: [
    { id: "t0", segments: [seg(1, 0, 5000)] },
    { id: "t0", segments: [seg(2, 0, 5000)] },
  ],
});

describe("SignedRateCore layout resend keeps track state by id", () => {
  it("C1 resend during a recovery ramp is inaudible", () => {
    const same = { tracks: tracksOf([seg(1, 0, 5000)]) };
    const { ref, got } = twin(
      () => holed(1100),
      (c) => start(c, 500, 1),
      (c) => c.setLayout(same),
      4 * Q,
    );
    expect(got.L).toEqual(ref.L);
    expect(got.starved).toHaveLength(1);
    expect(maxStep(Float32Array.from(got.L))).toBeLessThan(0.02);
  });

  it("C2 resend during a hold keeps one starved report", () => {
    const same = { tracks: tracksOf([seg(1, 0, 5000)]) };
    const { ref, got } = twin(
      () => holed(1400),
      (c) => start(c, 500, 1),
      (c) => c.setLayout(same),
      4 * Q,
    );
    expect(got.L).toEqual(ref.L);
    expect(got.starved).toEqual([
      { trackIndex: 0, trackId: "t0", frame: 1000 },
    ]);
  });

  it("C3 resend mid-glide keeps the glide", () => {
    const same = { tracks: tracksOf([seg(1, 0, 5000)]) };
    const make = () => {
      const c = coreOf(5000, [[seg(1, 0, 5000)]], { glideFrames: 2000 });
      put(c, 1, 0, dc(5000, 1));
      return c;
    };
    const before = (c: Core) => {
      start(c, 0, 1);
      render(c, Q);
      c.setGains([0.1], 1);
    };
    const { ref, got } = twin(make, before, (c) => c.setLayout(same), 12 * Q);
    expect(got.L).toEqual(ref.L);
    expect(got.L.at(-1)).toBeCloseTo(0.1, 6);
  });

  it("C4 reorder moves gains and peaks with the id", () => {
    const a = [seg(1, 0, 5000)];
    const b = [seg(2, 0, 5000)];
    const c = coreOf(5000, [a, b]);
    put(c, 1, 0, dc(5000, 0.25));
    put(c, 2, 0, dc(5000, 0.5));
    c.setGains([0, 1], 1);
    start(c, 0, 1);
    render(c, Q);
    c.setLayout({
      tracks: [
        { id: "t1", segments: b },
        { id: "t0", segments: a },
      ],
    });
    expect(render(c, Q).L.every((v) => v === 0.5)).toBe(true);
    expect(Array.from(c.quantumPeaks.slice(0, 4))).toEqual([0.5, 0.5, 0, 0]);
  });

  it("C5 an added track takes its layout gain and a re-added id starts fresh", () => {
    const a = { id: "t0", segments: [seg(1, 0, 5000)] };
    const b = { id: "t2", segments: [seg(2, 0, 5000)] };
    const c = coreOf(5000, [a.segments]);
    put(c, 1, 0, dc(5000, 0.5));
    c.setGains([0.5], 1);
    c.setLayout({ tracks: [a, { ...b, gain: 0.25 }] });
    put(c, 2, 0, dc(5000, 0.5));
    start(c, 0, 1);
    expect(render(c, Q).L[10]).toBeCloseTo(0.375, 6);
    c.setLayout({ tracks: [b] });
    c.setLayout({ tracks: [b, a] });
    put(c, 1, 0, dc(5000, 0.5));
    expect(render(c, Q).L[10]).toBeCloseTo(0.625, 6);
  });

  it("C6 a new segment id under a starved track keeps its hold", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], { xfadeFrames: 240 });
    put(c, 1, 0, dc(1000, 0.5));
    start(c, 500, 1);
    const a = render(c, 6 * Q);
    c.setLayout({ tracks: tracksOf([seg(2, 0, 5000)]) });
    const b = render(c, Q);
    expect(b.evicted).toContainEqual({ segmentId: 1, startFrame: 0 });
    expect([...a.starved, ...b.starved]).toHaveLength(1);
    expect(c.missing()[0]!.segmentId).toBe(2);
    put(c, 2, 0, dc(5000, 0.5));
    expect(maxStep(a.L, b.L, render(c, 4 * Q).L)).toBeLessThan(0.02);
  });

  it("C7 duplicate ids keep separate gliders", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]], { glideFrames: 100 });
    c.setLayout({
      tracks: [
        { id: "t0", segments: [seg(1, 0, 5000)] },
        { id: "t0", segments: [seg(2, 0, 5000)] },
      ],
    });
    put(c, 1, 0, dc(5000, 0.25));
    put(c, 2, 0, dc(5000, 0.5));
    c.setGains([0, 0], 1);
    start(c, 0, 1);
    render(c, Q);
    c.setGains([1, 1], 1);
    const L = render(c, Q).L;
    for (let i = 0; i < 100; i++)
      expect(L[i]).toBeCloseTo((0.75 * (i + 1)) / 100, 6);
  });

  it("C7b an identical resend of duplicate ids keeps the output", () => {
    const make = () => {
      const c = coreOf(5000, [[seg(1, 0, 5000)]]);
      c.setLayout(dup());
      put(c, 1, 0, dc(5000, 1));
      put(c, 2, 0, dc(5000, 0));
      c.setGains([0.2, 0.7], 1);
      return c;
    };
    const { ref, got } = twin(
      make,
      (c) => start(c, 0, 1),
      (c) => c.setLayout(dup()),
      2 * Q,
    );
    expect(got.L).toEqual(ref.L);
  });

  it("C7c the first old duplicate survives a relayout", () => {
    const c = coreOf(5000, [[seg(1, 0, 5000)]]);
    c.setLayout(dup());
    put(c, 2, 0, dc(5000, 0.5));
    start(c, 500, 1);
    const a = render(c, 2 * Q);
    c.setLayout({ tracks: tracksOf([seg(1, 0, 5000)]) });
    const b = render(c, 2 * Q);
    expect([...a.starved, ...b.starved]).toEqual([
      { trackIndex: 0, trackId: "t0", frame: 500 },
    ]);
  });

  it("C8 an envelope-only change keeps windows and applies at once", () => {
    const c = coreOf(4000, [[seg(1, 0, 4000)]]);
    put(c, 1, 0, dc(4000, 0.5));
    start(c, 0, 1);
    render(c, Q);
    const env = Float64Array.from([0, 0.5, 4000, 0.5]);
    c.setLayout({ tracks: tracksOf([seg(1, 0, 4000, env)]) });
    const run = render(c, Q);
    expect(run.L.every((v) => Math.abs(v - 0.25) < 1e-6)).toBe(true);
    expect(run.evicted).toEqual([]);
    expect(c.missing()).toEqual([]);
  });

  it("LY2 resending the same layout re-posts no needs", () => {
    const c = coreOf(60 * SR, [[seg(1, 0, 60 * SR)]]);
    expect(frames(c.pendingNeeds(0))).toBeGreaterThan(0);
    c.setLayout({ tracks: tracksOf([seg(1, 0, 60 * SR)]) });
    expect(c.pendingNeeds(10)).toEqual([]);
  });
});

describe("SignedRateCore holds, seams and rate edges", () => {
  it("H6d fractional-position hold", () => {
    const c = holed();
    start(c, 500.5, 0.5);
    expect(maxStep(render(c, 16 * Q).L)).toBeLessThan(0.02);
  });

  it("H6f recovery ramp floor", () => {
    const c = holed();
    start(c, 500, 1);
    const L = render(c, 8 * Q).L;
    expect(Math.min(...L.subarray(300, 700))).toBeGreaterThan(0.41);
  });

  it("D2a forward seam priming", () => {
    const c = coreOf(2000, [[seg(1, 0, 1000), seg(2, 1000, 2000)]]);
    put(c, 2, 1000, dc(1000, 0.5));
    c.seek(1000);
    c.play();
    expect(c.state).toBe("playing");
    expect(render(c, Q).starved).toEqual([]);
  });

  it("K10 box average at 2.5x", () => {
    const c = coreOf(60000, [[seg(1, 0, 60000)]]);
    put(c, 1, 0, ramp(60000));
    start(c, 1000, 2.5);
    const L = render(c, Q).L;
    for (let i = 0; i < Q; i++)
      expect(L[i]).toBeCloseTo((1000 + 2.5 * i + 0.5) / 60000, 6);
  });

  it("K15b play from the end bound parks", () => {
    const c = coreOf(1000, [[seg(1, 0, 2000)]]);
    c.seek(1000);
    c.play();
    const run = render(c, Q);
    expect(run.edges).toEqual(["end"]);
    expect(c.state).toBe("parked");
  });

  it("K11 rate 0 keeps direction", () => {
    const c = coreOf(60000, [[seg(1, 0, 60000)]]);
    put(c, 1, 0, ramp(60000));
    start(c, 1000, 1);
    render(c, Q);
    c.setRate(0);
    render(c, Q);
    expect(c.dir).toBe(1);
  });
});
