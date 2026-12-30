/** `value` limited to `[lo, hi]`; `hi` wins when the range is inverted. */
export function clamp(value: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, value));
}

/** First index in sorted ascending `values` with `values[i] >= target`. */
export function lowerBound(values: readonly number[], target: number): number {
  let lo = 0;
  let hi = values.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    const v = values[mid];
    if (v !== undefined && v < target) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  return lo;
}

/** First index in sorted ascending `values` with `values[i] > target`. */
export function upperBound(values: readonly number[], target: number): number {
  let lo = 0;
  let hi = values.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    const v = values[mid];
    if (v !== undefined && v <= target) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  return lo;
}
