/**
 * Varispeed resampling for a clip whose recorder's clock drifted (#5589).
 *
 * The render plays such a clip resampled at its rate (`VarispeedAudio` in
 * `engines/audio.py`), so the web player does the same with a band-limited
 * interpolator: a Kaiser-windowed sinc (32 taps, beta 8) read from a table of
 * 1024 phases with linear interpolation between neighbouring phases, within
 * about -80 dB of the exact signal below 16 kHz at 48 kHz. A drift rate is at
 * most 1000 ppm, so the cutoff stays at the source's Nyquist frequency.
 */

const HALF_TAPS = 16;
const TAPS = HALF_TAPS * 2;
const PHASES = 1024;
const KAISER_BETA = 8;

function sinc(x: number): number {
  if (x === 0) return 1;
  const px = Math.PI * x;
  return Math.sin(px) / px;
}

/** The modified Bessel function of the first kind, order 0. */
function besselI0(x: number): number {
  let sum = 1;
  let term = 1;
  for (let k = 1; k < 32; k++) {
    term *= (x / (2 * k)) ** 2;
    sum += term;
  }
  return sum;
}

/** Row `p` holds the kernel for a read `p / PHASES` of a frame past a whole frame. */
function buildKernel(): Float32Array {
  const table = new Float32Array((PHASES + 1) * TAPS);
  const norm = besselI0(KAISER_BETA);
  const row = new Float64Array(TAPS);
  for (let p = 0; p <= PHASES; p++) {
    const frac = p / PHASES;
    let sum = 0;
    for (let t = 0; t < TAPS; t++) {
      // Tap t reads frame floor(pos) - HALF_TAPS + 1 + t.
      const x = t - HALF_TAPS + 1 - frac;
      const u = x / HALF_TAPS;
      const w =
        Math.abs(u) < 1
          ? (sinc(x) * besselI0(KAISER_BETA * Math.sqrt(1 - u * u))) / norm
          : 0;
      row[t] = w;
      sum += w;
    }
    // Unity gain at DC for every phase.
    for (let t = 0; t < TAPS; t++) table[p * TAPS + t] = (row[t] ?? 0) / sum;
  }
  return table;
}

let kernel: Float32Array | null = null;

/**
 * `count` frames of each of `inputs` read at positions `pos0`, `pos0 + step`, …
 * (in input frames). Frames beyond either end of an input read as silence.
 */
export function resampleSpan(
  inputs: readonly Float32Array[],
  pos0: number,
  step: number,
  count: number,
): Float32Array[] {
  kernel ??= buildKernel();
  const table = kernel;
  const outs = inputs.map(() => new Float32Array(count));
  const taps = new Float32Array(TAPS);
  for (let i = 0; i < count; i++) {
    const pos = pos0 + i * step;
    const whole = Math.floor(pos);
    const phase = (pos - whole) * PHASES;
    const p = Math.floor(phase);
    const mix = phase - p;
    const rowA = p * TAPS;
    const rowB = rowA + TAPS;
    for (let t = 0; t < TAPS; t++) {
      const a = table[rowA + t] as number;
      taps[t] = a + ((table[rowB + t] as number) - a) * mix;
    }
    const first = whole - HALF_TAPS + 1;
    const lo = Math.max(0, -first);
    for (let c = 0; c < inputs.length; c++) {
      const input = inputs[c] as Float32Array;
      const hi = Math.min(TAPS, input.length - first);
      let acc = 0;
      for (let t = lo; t < hi; t++)
        acc += (input[first + t] as number) * (taps[t] as number);
      (outs[c] as Float32Array)[i] = acc;
    }
  }
  return outs;
}
