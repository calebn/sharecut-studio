import { runInNewContext } from "node:vm";
import { describe, expect, it, vi } from "vitest";
import { WsolaPitchShifter } from "./pitchStretchProcessor.js";
import processorSource from "./pitchStretchProcessor.js?raw";

const BLOCK = 128;

/** Compute DFT magnitude at frequency fHz over [start, start + len) via Goertzel with a Hann window. */
function dftMagnitude(
  signal: Float32Array,
  start: number,
  len: number,
  sampleRate: number,
  fHz: number,
): number {
  const omega = (2 * Math.PI * fHz) / sampleRate;
  const coeff = 2 * Math.cos(omega);
  const hannStep = (2 * Math.PI) / len;
  let s1 = 0;
  let s2 = 0;
  for (let i = 0; i < len; i++) {
    const x = signal[start + i]! * (0.5 * (1 - Math.cos(hannStep * i)));
    const s0 = x + coeff * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  const re = s1 - s2 * Math.cos(omega);
  const im = s2 * Math.sin(omega);
  return Math.hypot(re, im) / (len * 0.25);
}

/** Find the dominant frequency in [minHz, maxHz] with coarse 2 Hz + fine 0.25 Hz search. */
function findPeakFrequency(
  signal: Float32Array,
  start: number,
  len: number,
  sampleRate: number,
  minHz: number,
  maxHz: number,
): { freqHz: number; magnitude: number } {
  let bestFreq = minHz;
  let bestMag = -1;
  for (let f = minHz; f <= maxHz; f += 2) {
    const mag = dftMagnitude(signal, start, len, sampleRate, f);
    if (mag > bestMag) {
      bestMag = mag;
      bestFreq = f;
    }
  }
  let fineFreq = bestFreq;
  let fineMag = bestMag;
  const lo = Math.max(minHz, bestFreq - 3);
  const hi = Math.min(maxHz, bestFreq + 3);
  for (let f = lo; f <= hi; f += 0.25) {
    const mag = dftMagnitude(signal, start, len, sampleRate, f);
    if (mag > fineMag) {
      fineMag = mag;
      fineFreq = f;
    }
  }
  return { freqHz: fineFreq, magnitude: fineMag };
}

function processStereo(
  shifter: WsolaPitchShifter,
  inL: Float32Array,
  inR: Float32Array,
): { outL: Float32Array; outR: Float32Array } {
  const total = inL.length;
  const outL = new Float32Array(total);
  const outR = new Float32Array(total);
  const bInL = new Float32Array(BLOCK);
  const bInR = new Float32Array(BLOCK);
  const bOutL = new Float32Array(BLOCK);
  const bOutR = new Float32Array(BLOCK);
  for (let off = 0; off < total; off += BLOCK) {
    const n = Math.min(BLOCK, total - off);
    bInL.set(inL.subarray(off, off + n));
    bInR.set(inR.subarray(off, off + n));
    shifter.processBlock(
      bInL.subarray(0, n),
      bInR.subarray(0, n),
      bOutL.subarray(0, n),
      bOutR.subarray(0, n),
    );
    outL.set(bOutL.subarray(0, n), off);
    outR.set(bOutR.subarray(0, n), off);
  }
  return { outL, outR };
}

function makeSine(
  len: number,
  sampleRate: number,
  freqHz: number,
  amp = 0.8,
  phaseOffset = 0,
): Float32Array {
  const out = new Float32Array(len);
  const step = (2 * Math.PI * freqHz) / sampleRate;
  for (let i = 0; i < len; i++) {
    out[i] = amp * Math.sin(step * i + phaseOffset);
  }
  return out;
}

function makeVoicedHarmonics(
  len: number,
  sampleRate: number,
  f0Hz: number,
): Float32Array {
  const out = new Float32Array(len);
  const harmonics: readonly [number, number][] = [
    [1, 0.5],
    [2, 0.3],
    [3, 0.18],
    [4, 0.1],
  ];
  for (let i = 0; i < len; i++) {
    let v = 0;
    for (const [k, amp] of harmonics) {
      v += amp * Math.sin((2 * Math.PI * f0Hz * k * i) / sampleRate);
    }
    out[i] = v;
  }
  return out;
}

function rms(signal: Float32Array, start: number, len: number): number {
  let sum = 0;
  for (let i = start; i < start + len; i++) {
    const v = signal[i]!;
    sum += v * v;
  }
  return Math.sqrt(sum / len);
}

describe("WsolaPitchShifter", () => {
  it("provides exact zero-latency pass-through at 1x", () => {
    const sr = 48000;
    const shifter = new WsolaPitchShifter(sr);
    shifter.setRate(1);
    const inL = makeSine(2048, sr, 200, 0.7);
    const inR = makeSine(2048, sr, 310, 0.4);
    const { outL, outR } = processStereo(shifter, inL, inR);
    for (let i = 0; i < inL.length; i++) {
      expect(outL[i]).toBe(inL[i]);
      expect(outR[i]).toBe(inR[i]);
    }
  });

  it.each([
    [48000, 120, 1.25],
    [48000, 120, 1.5],
    [48000, 120, 2.0],
    [48000, 120, 4.0],
    [48000, 200, 1.25],
    [48000, 200, 1.5],
    [48000, 200, 2.0],
    [48000, 200, 4.0],
    [48000, 300, 1.25],
    [48000, 300, 1.5],
    [48000, 300, 2.0],
    [48000, 300, 4.0],
    [44100, 120, 1.5],
    [44100, 200, 1.25],
    [44100, 200, 2.0],
    [44100, 300, 4.0],
  ])(
    "preserves pitch at %i Hz sample rate for %i Hz sine at %sx speed within +-3 Hz",
    (sr, f0, rate) => {
      const shifter = new WsolaPitchShifter(sr);
      shifter.setRate(rate);
      const total = Math.ceil(sr * 0.6);
      // Upstream AudioBufferSourceNode plays f0 at playbackRate = rate -> input freq = f0 * rate.
      const inSig = makeSine(total, sr, f0 * rate, 0.8);
      const { outL, outR } = processStereo(shifter, inSig, inSig);

      for (let i = 0; i < outL.length; i++) {
        expect(Number.isFinite(outL[i])).toBe(true);
        expect(Number.isFinite(outR[i])).toBe(true);
      }

      const analysisStart = Math.floor(sr * 0.2);
      const analysisLen = Math.floor(sr * 0.3);
      const peak = findPeakFrequency(
        outL,
        analysisStart,
        analysisLen,
        sr,
        60,
        Math.max(1500, f0 * rate + 200),
      );
      expect(Math.abs(peak.freqHz - f0)).toBeLessThanOrEqual(3);
      expect(peak.magnitude).toBeGreaterThan(0.5);
      // Shifted input pitch R*f0 must be suppressed well below restored f0.
      const shiftedMag = dftMagnitude(
        outL,
        analysisStart,
        analysisLen,
        sr,
        f0 * rate,
      );
      expect(shiftedMag).toBeLessThan(peak.magnitude * 0.15);

      const level = rms(outL, analysisStart, analysisLen);
      expect(level).toBeGreaterThan(0.45);
      expect(level).toBeLessThan(0.75);
    },
  );

  it.each([1.25, 1.5, 2.0, 4.0])(
    "preserves fundamental and harmonic structure of multi-harmonic voiced signal at %sx",
    (rate) => {
      const sr = 48000;
      const f0 = 200;
      const shifter = new WsolaPitchShifter(sr);
      shifter.setRate(rate);
      const total = Math.ceil(sr * 0.6);
      const inSig = makeVoicedHarmonics(total, sr, f0 * rate);
      const { outL } = processStereo(shifter, inSig, inSig);

      const analysisStart = Math.floor(sr * 0.2);
      const analysisLen = Math.floor(sr * 0.3);
      const fundamental = findPeakFrequency(
        outL,
        analysisStart,
        analysisLen,
        sr,
        120,
        320,
      );
      expect(Math.abs(fundamental.freqHz - f0)).toBeLessThanOrEqual(3);

      const h2 = findPeakFrequency(
        outL,
        analysisStart,
        analysisLen,
        sr,
        340,
        460,
      );
      expect(Math.abs(h2.freqHz - 400)).toBeLessThanOrEqual(3);

      const h3 = findPeakFrequency(
        outL,
        analysisStart,
        analysisLen,
        sr,
        540,
        660,
      );
      expect(Math.abs(h3.freqHz - 600)).toBeLessThanOrEqual(3);

      expect(fundamental.magnitude).toBeGreaterThan(0.3);
      expect(h2.magnitude).toBeGreaterThan(0.15);
      expect(h3.magnitude).toBeGreaterThan(0.08);
    },
  );

  it("maintains 100% stereo phase coherence across L and R channels", () => {
    const sr = 48000;
    const rate = 1.5;
    const f0 = 200;
    const shifter = new WsolaPitchShifter(sr);
    shifter.setRate(rate);
    const total = Math.ceil(sr * 0.5);
    const inL = makeSine(total, sr, f0 * rate, 0.8);
    const inR = makeSine(total, sr, f0 * rate, 0.4);
    const { outL, outR } = processStereo(shifter, inL, inR);

    const start = Math.floor(sr * 0.15);
    let maxRatioErr = 0;
    for (let i = start; i < total; i++) {
      // Because L = 2 * R everywhere and WSOLA uses the same shift on both channels,
      // outL[i] === 2 * outR[i] to floating-point precision.
      maxRatioErr = Math.max(maxRatioErr, Math.abs(outL[i]! - 2 * outR[i]!));
    }
    expect(maxRatioErr).toBeLessThan(1e-5);
  });

  it("handles silence cleanly without NaN or Infinity", () => {
    const shifter = new WsolaPitchShifter(48000);
    shifter.setRate(2);
    const zeros = new Float32Array(8192);
    const { outL, outR } = processStereo(shifter, zeros, zeros);
    for (let i = 0; i < outL.length; i++) {
      expect(outL[i]).toBe(0);
      expect(outR[i]).toBe(0);
    }
  });

  it("clears stale buffered audio on reset() across seeks", () => {
    const sr = 48000;
    const shifter = new WsolaPitchShifter(sr);
    shifter.setRate(1.5);
    const loud = makeSine(8192, sr, 300, 0.9);
    processStereo(shifter, loud, loud);

    shifter.reset();
    const silence = new Float32Array(4096);
    const { outL, outR } = processStereo(shifter, silence, silence);
    let maxAbs = 0;
    for (let i = 0; i < outL.length; i++) {
      maxAbs = Math.max(maxAbs, Math.abs(outL[i]!), Math.abs(outR[i]!));
    }
    expect(maxAbs).toBe(0);
  });

  it("transitions smoothly across rate changes (1x -> 1.5x -> 2x -> 1x) without click spikes", () => {
    const sr = 48000;
    const shifter = new WsolaPitchShifter(sr);
    const blockLen = 128;
    const totalBlocks = 120;
    const out = new Float32Array(totalBlocks * blockLen);
    const bIn = new Float32Array(blockLen);
    const bOutL = new Float32Array(blockLen);
    const bOutR = new Float32Array(blockLen);
    let phase = 0;

    for (let b = 0; b < totalBlocks; b++) {
      let rate = 1;
      if (b >= 30 && b < 60) rate = 1.5;
      else if (b >= 60 && b < 90) rate = 2.0;
      shifter.setRate(rate);
      const dPhase = (2 * Math.PI * 200 * rate) / sr;
      for (let i = 0; i < blockLen; i++) {
        bIn[i] = 0.6 * Math.sin(phase);
        phase += dPhase;
      }
      shifter.processBlock(bIn, bIn, bOutL, bOutR);
      out.set(bOutL, b * blockLen);
    }

    let maxDelta = 0;
    for (let i = 1; i < out.length; i++) {
      expect(Number.isFinite(out[i])).toBe(true);
      maxDelta = Math.max(maxDelta, Math.abs(out[i]! - out[i - 1]!));
    }
    // A hard click between +/-0.6 waveforms has delta ~1.2; smooth crossfade stays well below 0.25.
    expect(maxDelta).toBeLessThan(0.25);
  });

  it("scales parameters cleanly at 96 kHz within ring headroom", () => {
    const shifter = new WsolaPitchShifter(96000);
    expect(shifter.windowSize).toBe(4096);
    expect(shifter.hopSize).toBe(2048);
    expect(
      shifter.windowSize + shifter.targetLag + shifter.maxSearch,
    ).toBeLessThan(16384);
  });
});

describe("SharecutPitchStretchProcessor worklet registration", () => {
  type Processor = {
    port: {
      onmessage: ((event: { data: Record<string, unknown> }) => void) | null;
      close: ReturnType<typeof vi.fn>;
    };
    process: (inputs: Float32Array[][], outputs: Float32Array[][]) => boolean;
  };

  function makeProcessor(sr = 48000): Processor {
    let ProcessorClass: (new () => Processor) | null = null;
    class AudioWorkletProcessor {
      port = { onmessage: null, close: vi.fn() };
    }
    const script = processorSource.replace(
      /\bexport\s+class\s+WsolaPitchShifter\b/,
      "class WsolaPitchShifter",
    );
    runInNewContext(script, {
      AudioWorkletProcessor,
      sampleRate: sr,
      registerProcessor: (name: string, ctor: new () => Processor) => {
        expect(name).toBe("sharecut-pitch-stretch");
        ProcessorClass = ctor;
      },
    });
    expect(ProcessorClass).not.toBeNull();
    return new ProcessorClass!();
  }

  it("registers sharecut-pitch-stretch and handles rate, reset, and stop messages", () => {
    const processor = makeProcessor(48000);
    const inL = makeSine(128, 48000, 200, 0.5);
    const inR = makeSine(128, 48000, 200, 0.5);
    const outL = new Float32Array(128);
    const outR = new Float32Array(128);

    // Bypass at default 1x
    expect(processor.process([[inL, inR]], [[outL, outR]])).toBe(true);
    expect(outL[10]).toBeCloseTo(inL[10]!, 5);

    // Switch rate and reset cleanly
    processor.port.onmessage?.({ data: { type: "rate", rate: 1.5 } });
    processor.port.onmessage?.({ data: { type: "reset" } });
    expect(processor.process([[]], [[outL, outR]])).toBe(true);
    expect(outL.every((v) => v === 0)).toBe(true);

    // Stop closes port and returns false
    processor.port.onmessage?.({ data: { type: "stop" } });
    expect(processor.port.close).toHaveBeenCalledOnce();
    expect(processor.process([[inL, inR]], [[outL, outR]])).toBe(false);
  });
});
