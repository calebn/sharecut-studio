import { describe, expect, it } from "vitest";
import {
  CORE_DEFAULTS,
  type CoreOptions,
  SignedRateCore,
} from "./transportProcessor.js";
import type { Segment, TransportTrack } from "./transportProtocol";

const Q = 128;
const NO_ENV = new Float64Array(0);

function seg(
  id: number,
  startFrame: number,
  endFrame: number,
  channels: 1 | 2 = 1,
  env = NO_ENV,
): Segment {
  return { id, startFrame, endFrame, channels, env };
}

function tracksOf(...tracks: Segment[][]): TransportTrack[] {
  return tracks.map((segments, i) => ({ id: `t${i}`, segments }));
}

function dc(length: number, value: number): Float32Array {
  return new Float32Array(length).fill(value);
}

function sine(
  length: number,
  freqHz: number,
  sampleRate: number,
  amp = 0.8,
  phase = 0,
): Float32Array {
  const out = new Float32Array(length);
  for (let i = 0; i < length; i++) {
    out[i] = amp * Math.sin((2 * Math.PI * freqHz * i) / sampleRate + phase);
  }
  return out;
}

function put(
  core: SignedRateCore,
  segmentId: number,
  startFrame: number,
  ...channels: Float32Array[]
): void {
  core.load({ segmentId, startFrame, channels });
}

function render(core: SignedRateCore, frames: number) {
  const quanta = Math.ceil(frames / Q);
  const L = new Float32Array(quanta * Q);
  const R = new Float32Array(quanta * Q);
  const outL = new Float32Array(Q);
  const outR = new Float32Array(Q);
  for (let q = 0; q < quanta; q++) {
    core.render(outL, outR);
    L.set(outL, q * Q);
    R.set(outR, q * Q);
  }
  return { L, R };
}

function concat(...parts: Float32Array[]): Float32Array {
  const total = parts.reduce((sum, p) => sum + p.length, 0);
  const out = new Float32Array(total);
  let offset = 0;
  for (const p of parts) {
    out.set(p, offset);
    offset += p.length;
  }
  return out;
}

function maxStep(samples: Float32Array): number {
  let worst = 0;
  for (let i = 1; i < samples.length; i++) {
    const d = Math.abs(samples[i]! - samples[i - 1]!);
    if (d > worst) worst = d;
  }
  return worst;
}

function allFinite(samples: Float32Array): boolean {
  for (let i = 0; i < samples.length; i++) {
    if (!Number.isFinite(samples[i])) return false;
  }
  return true;
}

function makePlaying(
  sampleRate: number,
  endFrame: number,
  tracks: Segment[][],
  opts: Partial<CoreOptions> = {},
): SignedRateCore {
  const core = new SignedRateCore({ sampleRate, ...opts });
  core.setLayout({ tracks: tracksOf(...tracks) });
  core.setBounds(0, endFrame);
  return core;
}

describe("SignedRateCore live layout crossfade", () => {
  it.each([48000, 44100])(
    "smoothly crossfades an abrupt live layout swap at %i Hz vs hard swap baseline",
    (sr) => {
      const len = sr;
      const expectedXfade = Math.round(CORE_DEFAULTS.layoutXfadeSec * sr);
      expect(expectedXfade).toBeGreaterThanOrEqual(Math.round(0.015 * sr));
      expect(expectedXfade).toBeLessThanOrEqual(Math.round(0.02 * sr));

      const run = (layoutXfadeFrames?: number) => {
        const core = makePlaying(
          sr,
          len,
          [[seg(1, 0, len)]],
          layoutXfadeFrames === undefined
            ? {}
            : { layoutXfadeFrames, xfadeFrames: 0 },
        );
        put(core, 1, 0, dc(len, 0.8));
        core.seek(4000);
        core.play({ prime: false });
        // Settle play fade-in first.
        render(core, 1024);
        const before = render(core, 2 * Q);

        // Swap to opposite-polarity segment (-0.8) mid-playback.
        core.setLayout({ tracks: tracksOf([seg(2, 0, len)]) });
        put(core, 2, 0, dc(len, -0.8));
        const after = render(core, expectedXfade + 4 * Q);
        return {
          joinedL: concat(before.L, after.L),
          joinedR: concat(before.R, after.R),
          afterL: after.L,
        };
      };

      const smooth = run();
      const hard = run(0);

      expect(allFinite(smooth.joinedL)).toBe(true);
      expect(allFinite(smooth.joinedR)).toBe(true);
      expect(maxStep(hard.joinedL)).toBeGreaterThan(1.5);
      expect(maxStep(smooth.joinedL)).toBeLessThan(0.01);
      expect(maxStep(smooth.joinedR)).toBeLessThan(0.01);
      // Starts smoothly from outgoing (+0.8) and converges to incoming (-0.8) after layoutXfadeFrames.
      expect(smooth.afterL[0]).toBeGreaterThan(0.75);
      expect(smooth.afterL[expectedXfade]).toBeCloseTo(-0.8, 5);
      expect(smooth.afterL[smooth.afterL.length - 1]).toBeCloseTo(-0.8, 5);
    },
  );

  it("preserves stereo separation and crossfades phase-discontinuous tones smoothly", () => {
    const sr = 48000;
    const len = sr;
    const core = makePlaying(sr, len, [[seg(1, 0, len, 2)]]);
    put(
      core,
      1,
      0,
      sine(len, 440, sr, 0.7, 0),
      sine(len, 330, sr, 0.5, Math.PI / 3),
    );
    core.seek(4000);
    core.play({ prime: false });
    render(core, 1024);
    const before = render(core, 2 * Q);

    // Swap to inverted-phase / different-frequency stereo signal.
    core.setLayout({ tracks: tracksOf([seg(2, 0, len, 2)]) });
    put(
      core,
      2,
      0,
      sine(len, 880, sr, 0.7, Math.PI),
      sine(len, 660, sr, 0.5, -Math.PI / 2),
    );
    const after = render(core, 16 * Q);
    const joinedL = concat(before.L, after.L);
    const joinedR = concat(before.R, after.R);

    expect(allFinite(joinedL)).toBe(true);
    expect(allFinite(joinedR)).toBe(true);
    // Natural step of an 880 Hz 0.7-amp sine at 48 kHz is ~0.081; no click spike.
    expect(maxStep(joinedL)).toBeLessThan(0.1);
    expect(maxStep(joinedR)).toBeLessThan(0.08);
    // Channels remain distinct after convergence.
    const tailL = after.L.subarray(10 * Q, 12 * Q);
    const tailR = after.R.subarray(10 * Q, 12 * Q);
    expect(tailL.some((v, i) => Math.abs(v - tailR[i]!) > 0.1)).toBe(true);
  });

  it("crossfades track additions, removals, envelope edits, and reverse/2x playback without clicks", () => {
    const sr = 48000;
    const len = sr;
    const core = makePlaying(sr, len, [[seg(1, 0, len)], [seg(2, 0, len)]]);
    put(core, 1, 0, dc(len, 0.4));
    put(core, 2, 0, dc(len, 0.5));
    core.seek(20000);
    core.play({ prime: false });
    render(core, 1024);
    const a = render(core, 2 * Q);

    // Remove track t1 while playing.
    core.setLayout({ tracks: [{ id: "t0", segments: [seg(1, 0, len)] }] });
    const b = render(core, 10 * Q);
    expect(maxStep(concat(a.L, b.L))).toBeLessThan(0.01);
    expect(b.L[b.L.length - 1]).toBeCloseTo(0.4, 5);

    // Envelope drop on surviving segment at reverse speed (-1x).
    core.setRate(-1);
    render(core, 4 * Q);
    const c = render(core, 2 * Q);
    const halfEnv = Float64Array.from([0, 0.25, len, 0.25]);
    core.setLayout({
      tracks: [{ id: "t0", segments: [seg(1, 0, len, 1, halfEnv)] }],
    });
    const d = render(core, 10 * Q);
    expect(maxStep(concat(c.L, d.L))).toBeLessThan(0.01);
    expect(d.L[d.L.length - 1]).toBeCloseTo(0.1, 5);

    // Fast-forward 2x track addition.
    core.setRate(2);
    render(core, 4 * Q);
    const e = render(core, 2 * Q);
    core.setLayout({
      tracks: [
        { id: "t0", segments: [seg(1, 0, len, 1, halfEnv)] },
        { id: "t2", segments: [seg(3, 0, len)], gain: 1 },
      ],
    });
    put(core, 3, 0, dc(len, 0.5));
    const f = render(core, 10 * Q);
    expect(maxStep(concat(e.L, f.L))).toBeLessThan(0.01);
    expect(f.L[f.L.length - 1]).toBeCloseTo(0.6, 5);
  });

  it("handles rapid back-to-back setLayout updates mid-crossfade without clicks or stuck ramps", () => {
    const sr = 48000;
    const len = sr;
    const core = makePlaying(sr, len, [[seg(1, 0, len)]]);
    put(core, 1, 0, dc(len, 0.8));
    core.seek(2000);
    core.play({ prime: false });
    render(core, 1024);

    const chunks: Float32Array[] = [render(core, 2 * Q).L];
    const sequence = [
      { id: 2, amp: -0.8 },
      { id: 3, amp: 0.6 },
      { id: 4, amp: -0.5 },
      { id: 5, amp: 0.7 },
      { id: 6, amp: -0.3 },
    ];
    // Fire each update after only 2 quanta (256 frames < 864-frame crossfade).
    for (const step of sequence) {
      core.setLayout({ tracks: tracksOf([seg(step.id, 0, len)]) });
      put(core, step.id, 0, dc(len, step.amp));
      chunks.push(render(core, 2 * Q).L);
    }

    // Burst 3 back-to-back layouts on the exact same frame (0 frames rendered between them).
    core.setLayout({ tracks: tracksOf([seg(7, 0, len)]) });
    core.setLayout({ tracks: tracksOf([seg(8, 0, len)]) });
    core.setLayout({ tracks: tracksOf([seg(9, 0, len)]) });
    put(core, 9, 0, dc(len, 0.4));

    const tail = render(core, 12 * Q).L;
    chunks.push(tail);
    const full = concat(...chunks);

    expect(allFinite(full)).toBe(true);
    expect(maxStep(full)).toBeLessThan(0.015);
    // Final samples settle cleanly onto the last layout (no stuck fade).
    for (let i = tail.length - 64; i < tail.length; i++) {
      expect(tail[i]).toBeCloseTo(0.4, 5);
    }
  });

  it("keeps identical audio dip-free across an upstream ripple cut with anchored seek", () => {
    const sr = 48000;
    const total = 2 * sr;
    const wave = sine(total, 220, sr, 0.75);
    const cutFrames = 12000;

    // Reference: continuous uncut playback of wave starting at frame 30000.
    const refCore = makePlaying(sr, total, [[seg(1, 0, total)]]);
    put(refCore, 1, 0, wave.slice());
    refCore.seek(30000);
    refCore.play({ prime: false });
    render(refCore, 1024);
    const refAfter = render(refCore, 12 * Q).L;

    // Live core: same wave shifted earlier by cutFrames, paired with anchored seekFrame.
    const liveCore = makePlaying(sr, total, [[seg(1, 0, total)]]);
    put(liveCore, 1, 0, wave.slice());
    liveCore.seek(30000);
    liveCore.play({ prime: false });
    render(liveCore, 1024);
    const posBefore = liveCore.position;
    const shiftedLen = total - cutFrames;
    liveCore.setBounds(0, shiftedLen);
    liveCore.setLayout(
      { tracks: tracksOf([seg(2, 0, shiftedLen)]) },
      { seekFrame: posBefore - cutFrames },
    );
    put(liveCore, 2, 0, wave.slice(cutFrames));
    const liveAfter = render(liveCore, 12 * Q).L;

    expect(liveCore.position).toBe(posBefore - cutFrames + 12 * Q);
    let maxDiff = 0;
    for (let i = 0; i < liveAfter.length; i++) {
      maxDiff = Math.max(maxDiff, Math.abs(liveAfter[i]! - refAfter[i]!));
    }
    expect(maxDiff).toBeLessThan(1e-5);
  });

  it.each(["atomic", "layout-then-seek", "seek-then-layout"] as const)(
    "coalesces co-arrival of setLayout + seek (%s) into one clean crossfade without double-ramping",
    (order) => {
      const sr = 48000;
      const len = sr;
      const xfade = Math.round(CORE_DEFAULTS.layoutXfadeSec * sr);
      const core = makePlaying(sr, len, [[seg(1, 0, len)]]);
      put(core, 1, 0, dc(len, 0.8));
      core.seek(20000);
      core.play({ prime: false });
      render(core, 1024);
      const before = render(core, 2 * Q).L;

      // Incoming layout has a decoy region (+0.9) at old pos 21280 and target (-0.6) at anchored pos 8000.
      const incoming = new Float32Array(len).fill(0.9);
      incoming.fill(-0.6, 7000, 14000);
      const nextLayout = { tracks: tracksOf([seg(2, 0, len)]) };

      if (order === "atomic") {
        core.setLayout(nextLayout, { seekFrame: 8000 });
        put(core, 2, 0, incoming);
      } else if (order === "layout-then-seek") {
        core.setLayout(nextLayout);
        put(core, 2, 0, incoming);
        core.seek(8000);
      } else {
        core.seek(8000);
        core.setLayout(nextLayout);
        put(core, 2, 0, incoming);
      }

      expect(core.position).toBe(8000);
      const after = render(core, xfade + 4 * Q).L;
      const full = concat(before, after);

      expect(allFinite(full)).toBe(true);
      expect(maxStep(full)).toBeLessThan(0.01);
      // Strictly non-increasing transition from +0.8 -> -0.6 (proves no decoy +0.9 bleed or double-ramp!).
      for (let i = 1; i <= xfade; i++) {
        expect(after[i]!).toBeLessThanOrEqual(after[i - 1]! + 1e-6);
      }
      expect(after[0]).toBeGreaterThan(0.75);
      expect(after[xfade]).toBeCloseTo(-0.6, 5);
    },
  );

  it("captures pre-clamp outgoing audio when setBounds shrinks right before setLayout + seek", () => {
    const sr = 48000;
    const core = makePlaying(sr, 40000, [[seg(1, 0, 40000)]]);
    // Outgoing audio at 35000..39000 is +0.7; earlier audio at 20000..30000 is -0.9.
    const oldPcm = new Float32Array(40000).fill(-0.9);
    oldPcm.fill(0.7, 34000, 40000);
    put(core, 1, 0, oldPcm);
    core.seek(35000);
    core.play({ prime: false });
    render(core, 1024);
    const before = render(core, 2 * Q).L;
    expect(before[before.length - 1]).toBeCloseTo(0.7, 5);

    // Bounds shrink to 28000 (clamping cur.pos from 36280 -> 28000), immediately followed by setLayout + anchored seek to 22000.
    core.setBounds(0, 28000);
    core.setLayout(
      { tracks: tracksOf([seg(2, 0, 28000)]) },
      { seekFrame: 22000 },
    );
    put(core, 2, 0, dc(28000, 0.2));
    const after = render(core, 10 * Q).L;

    // Must crossfade smoothly from +0.7 (pre-clamp) -> +0.2, never dipping to -0.9!
    expect(maxStep(concat(before, after))).toBeLessThan(0.01);
    expect(after[0]).toBeGreaterThan(0.65);
    expect(Math.min(...after)).toBeGreaterThan(0.19);
    expect(after[after.length - 1]).toBeCloseTo(0.2, 5);
  });

  it("swaps immediately with no phantom tail for paused, initial, empty, and single-frame layouts", () => {
    const sr = 48000;
    const len = sr;

    // 1. Paused: swap while stopped -> play starts directly on new layout (no outgoing tail).
    const pausedCore = makePlaying(sr, len, [[seg(1, 0, len)]], {
      xfadeFrames: 0,
      layoutXfadeFrames: 864,
    });
    put(pausedCore, 1, 0, dc(len, 0.9));
    pausedCore.seek(1000);
    pausedCore.setLayout({ tracks: tracksOf([seg(2, 0, len)]) });
    put(pausedCore, 2, 0, dc(len, -0.4));
    pausedCore.play({ prime: false });
    const pausedOut = render(pausedCore, Q).L;
    expect(pausedOut.every((v) => Math.abs(v - -0.4) < 1e-6)).toBe(true);

    // 2. Empty incoming layout while playing: instant swap, zero phantom tail.
    const emptyCore = makePlaying(sr, len, [[seg(1, 0, len)]]);
    put(emptyCore, 1, 0, dc(len, 0.8));
    emptyCore.seek(1000);
    emptyCore.play({ prime: false });
    render(emptyCore, 1024);
    emptyCore.setLayout({ tracks: [] });
    const emptyOut = render(emptyCore, 2 * Q).L;
    expect(emptyOut.every((v) => v === 0)).toBe(true);

    // 3. Initial layout while already playing on empty core: instant swap, no fade-in tail from silence.
    const initCore = new SignedRateCore({
      sampleRate: sr,
      xfadeFrames: 0,
      layoutXfadeFrames: 864,
    });
    initCore.setBounds(0, len);
    initCore.play({ prime: false });
    render(initCore, Q);
    initCore.setLayout({ tracks: tracksOf([seg(1, 0, len)]) });
    put(initCore, 1, 0, dc(len, 0.5));
    const initOut = render(initCore, Q).L;
    expect(initOut.every((v) => Math.abs(v - 0.5) < 1e-6)).toBe(true);

    // 4. Single-frame layout: instant swap, no phantom tail.
    const singleCore = makePlaying(sr, len, [[seg(1, 0, len)]]);
    put(singleCore, 1, 0, dc(len, 0.75));
    singleCore.seek(1000);
    singleCore.play({ prime: false });
    render(singleCore, 1024);
    const singleAt = singleCore.position;
    singleCore.setLayout({
      tracks: tracksOf([seg(2, singleAt, singleAt + 1)]),
    });
    put(singleCore, 2, singleAt, dc(1, -0.25));
    const singleOut = render(singleCore, Q).L;
    expect(singleOut[0]).toBeCloseTo(-0.25, 5);
    expect(singleOut.subarray(1).every((v) => v === 0)).toBe(true);

    // 5. Pause mid-crossfade clears tail so resuming never leaks old audio.
    const stopCore = makePlaying(sr, len, [[seg(1, 0, len)]], {
      xfadeFrames: 64,
      layoutXfadeFrames: 864,
    });
    put(stopCore, 1, 0, dc(len, 0.9));
    stopCore.seek(1000);
    stopCore.play({ prime: false });
    render(stopCore, 2 * Q);
    stopCore.setLayout({ tracks: tracksOf([seg(2, 0, len)]) });
    put(stopCore, 2, 0, dc(len, -0.5));
    render(stopCore, Q); // mid-crossfade
    stopCore.pause();
    render(stopCore, 2 * Q); // settles to stopped
    expect(stopCore.state).toBe("stopped");
    stopCore.play({ prime: false });
    const resumed = render(stopCore, 2 * Q).L;
    // Play ramps cleanly from 0 down to -0.5; never positive (+0.9) from the cleared old tail.
    expect(Math.max(...resumed)).toBeLessThanOrEqual(0);
    expect(resumed[resumed.length - 1]).toBeCloseTo(-0.5, 5);
  });

  it("drains pending rate when seek arrives during a same-frame layout crossfade", () => {
    const sr = 48000;
    const len = sr;
    const core = makePlaying(sr, len, [[seg(1, 0, len)]]);
    put(core, 1, 0, dc(len, 0.5));
    core.seek(4000);
    core.play({ prime: false });
    render(core, 1024);

    // Same-frame batch: setLayout -> setRate(2) -> setRate(1.5) (queues _pendingRate) -> seek(8000).
    core.setLayout({ tracks: tracksOf([seg(2, 0, len)]) });
    put(core, 2, 0, dc(len, -0.5));
    core.setRate(2);
    core.setRate(1.5);
    expect(core.pending).toBe(true);
    core.seek(8000);

    // _pendingRate and _pendingSeek must both drain cleanly; core.pending must not wedge.
    expect(core.pending).toBe(false);
    expect(core.rate).toBe(1.5);
    expect(core.position).toBe(8000);
    const out = render(core, 10 * Q).L;
    expect(allFinite(out)).toBe(true);
    expect(core.pending).toBe(false);
    expect(core.rate).toBe(1.5);
    expect(core.position).toBe(8000 + 10 * Q * 1.5);
    expect(out[out.length - 1]).toBeCloseTo(-0.5, 5);
  });

  it("clears in-flight seek fade and pending seek on non-faded setLayout with seekFrame", () => {
    const sr = 48000;
    const len = sr;

    // 1. Swapping to empty layout with seekFrame while seek + pendingSeek are armed.
    const emptyCore = makePlaying(sr, len, [[seg(1, 0, len)]]);
    put(emptyCore, 1, 0, dc(len, 0.5));
    emptyCore.seek(4000);
    emptyCore.play({ prime: false });
    render(emptyCore, 1024);
    emptyCore.seek(20000);
    emptyCore.seek(30000);
    expect(emptyCore.pending).toBe(true);
    emptyCore.setLayout({ tracks: [] }, { seekFrame: 0 });
    expect(emptyCore.pending).toBe(false);
    expect(emptyCore.position).toBe(0);
    const emptyOut = render(emptyCore, 4 * Q).L;
    expect(emptyOut.every((v) => v === 0)).toBe(true);
    expect(emptyCore.position).toBe(4 * Q);

    // 2. Non-faded (layoutXfadeFrames: 0) layout swap with seekFrame does not blend stale prev cursor.
    const noFade = makePlaying(sr, len, [[seg(1, 0, len)]], {
      xfadeFrames: 240,
      layoutXfadeFrames: 0,
    });
    const pcm1 = new Float32Array(len).fill(0.8);
    pcm1.fill(-0.4, 15000, 25000);
    put(noFade, 1, 0, pcm1);
    noFade.seek(4000);
    noFade.play({ prime: false });
    render(noFade, 1024);
    noFade.seek(20000); // arms _fadeLeft = 240 with prev at 5024 (+0.8)
    noFade.setLayout(
      { tracks: tracksOf([seg(2, 0, len)]) },
      { seekFrame: 10000 },
    );
    put(noFade, 2, 0, dc(len, -0.3));
    const noFadeOut = render(noFade, 2 * Q).L;
    expect(noFadeOut.every((v) => Math.abs(v - -0.3) < 1e-6)).toBe(true);

    // 3. Same-layout atomic seek returning to the pre-seek cursor cancels an unrendered seek cleanly.
    const sameLayout = { tracks: tracksOf([seg(1, 0, len)]) };
    const cancelCore = makePlaying(sr, len, [[seg(1, 0, len)]]);
    put(cancelCore, 1, 0, pcm1);
    cancelCore.seek(4000);
    cancelCore.play({ prime: false });
    render(cancelCore, 1024);
    const beforePos = cancelCore.position;
    cancelCore.seek(20000); // unrendered seek (_fadePos === 0, prev at beforePos)
    cancelCore.setLayout(sameLayout, { seekFrame: beforePos });
    expect(cancelCore.position).toBe(beforePos);
    const cancelOut = render(cancelCore, 4 * Q).L;
    expect(cancelOut.every((v) => Math.abs(v - 0.8) < 1e-5)).toBe(true);
  });
});
