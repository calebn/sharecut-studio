const RING_SIZE = 16384;
const RING_MASK = RING_SIZE - 1;
const FADE_LEN = 128;
const BYPASS_EPS = 1.0001;
const MIN_ENERGY = 1e-10;

function readCubic(buf, pos) {
  if (pos < 0) return 0;
  const i1 = Math.floor(pos);
  const t = pos - i1;
  const y0 = i1 >= 1 ? buf[(i1 - 1) & RING_MASK] : 0;
  const y1 = buf[i1 & RING_MASK];
  const y2 = buf[(i1 + 1) & RING_MASK];
  const y3 = buf[(i1 + 2) & RING_MASK];
  const c0 = y1;
  const c1 = 0.5 * (y2 - y0);
  const c2 = y0 - 2.5 * y1 + 2 * y2 - 0.5 * y3;
  const c3 = 0.5 * (y3 - y0) + 1.5 * (y1 - y2);
  return ((c3 * t + c2) * t + c1) * t + c0;
}

/**
 * Stereo-coherent WSOLA pitch shifter that compensates for an upstream
 * playbackRate > 1 (shifting pitch down by 1 / rate at fixed 1:1 quantum
 * duration so timeline clock and pitch both stay exact).
 *
 * All buffers are allocated upfront so processBlock performs zero allocations.
 */
export class WsolaPitchShifter {
  constructor(sampleRate = 48000) {
    const sr =
      Number.isFinite(sampleRate) && sampleRate > 0 ? sampleRate : 48000;
    this.sampleRate = sr;
    const rawWin = Math.round((sr * 0.04267) / 2) * 2;
    this.windowSize = Math.max(512, Math.min(4096, rawWin));
    this.hopSize = this.windowSize >> 1;
    this.maxSearch = Math.max(32, Math.round(sr * 0.0067));
    this.corrLen = Math.max(64, Math.round(sr * 0.0107));
    // Headroom behind the write cursor so both NCC lookahead and cubic reads stay valid.
    this.targetLag = this.maxSearch + this.corrLen + 4;

    this.win = new Float32Array(this.windowSize);
    const twoPiOverW = (2 * Math.PI) / this.windowSize;
    for (let i = 0; i < this.windowSize; i++) {
      this.win[i] = 0.5 * (1 - Math.cos(twoPiOverW * i));
    }

    this.bufL = new Float32Array(RING_SIZE);
    this.bufR = new Float32Array(RING_SIZE);
    this.bufM = new Float32Array(RING_SIZE);

    this.rate = 1;
    this.activeRate = 1;
    this.activeStep = 1;
    this.mix = 0;
    this.targetMix = 0;
    this.writePos = 0;
    this.wsolaRunning = false;

    this.grainA = { start: 0, pos: 0, step: 1 };
    this.grainB = { start: 0, pos: this.hopSize, step: 1 };
  }

  setRate(rate) {
    if (!Number.isFinite(rate) || rate <= 0) return;
    this.rate = rate;
    if (rate <= BYPASS_EPS) {
      this.targetMix = 0;
    } else {
      this.activeRate = rate;
      this.activeStep = 1 / rate;
      this.targetMix = 1;
    }
  }

  reset() {
    this.bufL.fill(0);
    this.bufR.fill(0);
    this.bufM.fill(0);
    this.writePos = 0;
    this.wsolaRunning = false;
    this.mix = this.targetMix;
    this.grainA.start = 0;
    this.grainA.pos = 0;
    this.grainA.step = this.activeStep;
    this.grainB.start = 0;
    this.grainB.pos = this.hopSize;
    this.grainB.step = this.activeStep;
  }

  initGrains(cursor) {
    const start = cursor - this.targetLag;
    const step = this.activeStep;
    this.grainA.start = start;
    this.grainA.pos = 0;
    this.grainA.step = step;
    this.grainB.start = start - this.hopSize * step;
    this.grainB.pos = this.hopSize;
    this.grainB.step = step;
    this.wsolaRunning = true;
  }

  findBestDelta(refInt, nomInt) {
    const oldest = Math.max(0, this.writePos - RING_SIZE + 4);
    const maxS = this.maxSearch;
    const corrLen = this.corrLen;
    if (refInt < oldest || nomInt - maxS < oldest) {
      return 0;
    }
    const buf = this.bufM;

    let refEnergy = 0;
    for (let m = 0; m < corrLen; m += 4) {
      const r = buf[(refInt + m) & RING_MASK];
      refEnergy += r * r;
    }
    if (refEnergy < MIN_ENERGY) {
      return 0;
    }

    let bestDelta = 0;
    let bestScore = -2;
    for (let d = -maxS; d <= maxS; d += 4) {
      let dot = 0;
      let candEnergy = 0;
      const base = nomInt + d;
      for (let m = 0; m < corrLen; m += 4) {
        const r = buf[(refInt + m) & RING_MASK];
        const c = buf[(base + m) & RING_MASK];
        dot += r * c;
        candEnergy += c * c;
      }
      if (candEnergy < MIN_ENERGY) continue;
      const score = dot / Math.sqrt(refEnergy * candEnergy);
      if (score > bestScore) {
        bestScore = score;
        bestDelta = d;
      }
    }

    let fullRefEnergy = 0;
    for (let m = 0; m < corrLen; m++) {
      const r = buf[(refInt + m) & RING_MASK];
      fullRefEnergy += r * r;
    }
    if (fullRefEnergy < MIN_ENERGY) {
      return 0;
    }

    const lo = Math.max(-maxS, bestDelta - 4);
    const hi = Math.min(maxS, bestDelta + 4);
    let fineBestDelta = bestDelta;
    let fineBestScore = -2;
    for (let d = lo; d <= hi; d++) {
      let dot = 0;
      let candEnergy = 0;
      const base = nomInt + d;
      for (let m = 0; m < corrLen; m++) {
        const r = buf[(refInt + m) & RING_MASK];
        const c = buf[(base + m) & RING_MASK];
        dot += r * c;
        candEnergy += c * c;
      }
      if (candEnergy < MIN_ENERGY) continue;
      const score = dot / Math.sqrt(fullRefEnergy * candEnergy);
      if (score > fineBestScore) {
        fineBestScore = score;
        fineBestDelta = d;
      }
    }
    return fineBestScore > -2 ? fineBestDelta : 0;
  }

  respawnGrain(finished, surviving, cursor) {
    const refPos = surviving.start + this.hopSize * surviving.step;
    const refInt = Math.floor(refPos);
    const refFrac = refPos - refInt;
    const nomInt = cursor - this.targetLag;
    const delta = this.findBestDelta(refInt, nomInt);
    finished.start = nomInt + delta + refFrac;
    finished.pos = 0;
    finished.step = this.activeStep;
  }

  processBlock(inL, inR, outL, outR) {
    const len = outL.length;
    const bufL = this.bufL;
    const bufR = this.bufR;
    const bufM = this.bufM;
    const blockStartCursor = this.writePos;

    // Always ingest into the ring buffer so bypass -> active transitions have warm audio.
    for (let i = 0; i < len; i++) {
      const l = inL[i];
      const r = inR ? inR[i] : l;
      const idx = (blockStartCursor + i) & RING_MASK;
      bufL[idx] = l;
      bufR[idx] = r;
      bufM[idx] = 0.5 * (l + r);
    }
    this.writePos = blockStartCursor + len;

    // Pure zero-latency bypass at 1x.
    if (this.mix === 0 && this.targetMix === 0) {
      this.wsolaRunning = false;
      for (let i = 0; i < len; i++) {
        const l = inL[i];
        outL[i] = l;
        if (outR) outR[i] = inR ? inR[i] : l;
      }
      return;
    }

    if (!this.wsolaRunning) {
      this.initGrains(blockStartCursor);
    }

    const win = this.win;
    const winSize = this.windowSize;
    const gA = this.grainA;
    const gB = this.grainB;
    const fadeStep = 1 / FADE_LEN;

    for (let i = 0; i < len; i++) {
      const cursor = blockStartCursor + i;
      if (gA.pos >= winSize) {
        this.respawnGrain(gA, gB, cursor);
      } else if (gB.pos >= winSize) {
        this.respawnGrain(gB, gA, cursor);
      }

      const wA = win[gA.pos];
      const wB = win[gB.pos];
      const posA = gA.start + gA.pos * gA.step;
      const posB = gB.start + gB.pos * gB.step;

      const sL = readCubic(bufL, posA) * wA + readCubic(bufL, posB) * wB;
      const sR = outR
        ? readCubic(bufR, posA) * wA + readCubic(bufR, posB) * wB
        : sL;

      gA.pos += 1;
      gB.pos += 1;

      if (this.mix < this.targetMix) {
        this.mix = Math.min(this.targetMix, this.mix + fadeStep);
      } else if (this.mix > this.targetMix) {
        this.mix = Math.max(this.targetMix, this.mix - fadeStep);
      }

      const m = this.mix;
      if (m >= 1) {
        outL[i] = sL;
        if (outR) outR[i] = sR;
      } else if (m <= 0) {
        const l = inL[i];
        outL[i] = l;
        if (outR) outR[i] = inR ? inR[i] : l;
      } else {
        const l = inL[i];
        const r = inR ? inR[i] : l;
        const dry = 1 - m;
        outL[i] = dry * l + m * sL;
        if (outR) outR[i] = dry * r + m * sR;
      }
    }

    if (this.mix === 0 && this.targetMix === 0) {
      this.wsolaRunning = false;
    }
  }
}

if (
  typeof AudioWorkletProcessor !== "undefined" &&
  typeof registerProcessor === "function"
) {
  class SharecutPitchStretchProcessor extends AudioWorkletProcessor {
    constructor() {
      super();
      this.shifter = new WsolaPitchShifter(sampleRate);
      this.zeroBlock = new Float32Array(128);
      this.stopped = false;
      this.port.onmessage = (event) => {
        const msg = event.data;
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "stop") {
          this.stopped = true;
          this.port.close();
          return;
        }
        if (msg.type === "rate") {
          this.shifter.setRate(msg.rate);
          return;
        }
        if (msg.type === "reset") {
          this.shifter.reset();
        }
      };
    }

    process(inputs, outputs) {
      if (this.stopped) return false;
      const out0 = outputs[0];
      if (!out0 || out0.length === 0) return true;
      const outL = out0[0];
      const outR = out0.length > 1 ? out0[1] : null;
      const in0 = inputs[0];
      let inL;
      let inR;
      if (in0 && in0.length > 0 && in0[0] && in0[0].length === outL.length) {
        inL = in0[0];
        inR =
          in0.length > 1 && in0[1] && in0[1].length === outL.length
            ? in0[1]
            : inL;
      } else {
        if (this.zeroBlock.length !== outL.length) {
          this.zeroBlock = new Float32Array(outL.length);
        }
        inL = this.zeroBlock;
        inR = this.zeroBlock;
      }
      this.shifter.processBlock(inL, inR, outL, outR);
      return true;
    }
  }

  registerProcessor("sharecut-pitch-stretch", SharecutPitchStretchProcessor);
}
