type ScrubModifiers = {
  readonly shiftKey: boolean;
  readonly altKey: boolean;
};

type ScrubBounds = {
  readonly min?: number;
  readonly max?: number;
  readonly exact?: boolean;
};

const COARSE = 10;
const FINE = 0.1;
/** Steps a Shift press covers in a multiplicative field: ten factors would be a leap, three is about double at 1.25. */
const COARSE_FACTORS = 3;
const MINUS = "−";

export function modifierScale({ shiftKey, altKey }: ScrubModifiers): number {
  return (shiftKey ? COARSE : 1) * (altKey ? FINE : 1);
}

/** The exponent of a multiplicative step: Shift takes three factors at once, Alt a tenth of one. */
export function factorScale({ shiftKey, altKey }: ScrubModifiers): number {
  return (shiftKey ? COARSE_FACTORS : 1) * (altKey ? FINE : 1);
}

export function clamp(value: number, { min, max }: ScrubBounds): number {
  return Math.min(
    max ?? Number.POSITIVE_INFINITY,
    Math.max(min ?? Number.NEGATIVE_INFINITY, value),
  );
}

export function roundTo(value: number, decimals: number): number {
  const scaled = value * 10 ** decimals;
  if (!Number.isFinite(scaled)) return value;
  return Math.round(scaled) / 10 ** decimals || 0;
}

export function roundWithinBounds(
  value: number,
  decimals: number,
  bounds: ScrubBounds,
  origin?: number,
): number {
  const bounded = bounds.exact ? clamp(value, bounds) : value;
  let nearest = clamp(roundTo(bounded, decimals), bounds);
  if (bounds.exact) {
    for (const candidate of [bounds.min, bounds.max, origin]) {
      if (
        candidate !== undefined &&
        inBounds(candidate, bounds) &&
        Math.abs(candidate - bounded) < Math.abs(nearest - bounded)
      ) {
        nearest = candidate;
      }
    }
  }
  return nearest;
}

export function placesOf(step: number): number {
  const [mantissa = "", exponent = "0"] = String(step).split("e");
  const fraction = mantissa.split(".")[1] ?? "";
  return Math.max(0, fraction.length - Number(exponent));
}

export function formatScrub(value: number, decimals: number): string {
  return value.toFixed(decimals).replace("-", MINUS);
}

export function parseScrub(text: string, unit?: string): number | null {
  let body = text.trim();
  if (unit && body.endsWith(unit)) body = body.slice(0, -unit.length).trim();
  if (/,\d{3}(\D|$)/.test(body)) return null;
  if (unit === "s") {
    const clock = /^(?:(\d+):([0-5]?\d):|(\d+):)([0-5]?\d(?:\.\d+)?)$/.exec(
      body,
    );
    if (clock) {
      const hours = Number(clock[1] ?? 0);
      const minutes = Number(clock[2] ?? clock[3]);
      return hours * 3600 + minutes * 60 + Number(clock[4]);
    }
  }
  body = body.replace(MINUS, "-").replace(",", ".");
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(body)) return null;
  const parsed = Number(body);
  return Number.isFinite(parsed) ? parsed : null;
}

export function inBounds(value: number, bounds: ScrubBounds): boolean {
  return clamp(value, bounds) === value;
}

export function fillRatio(
  value: number,
  { min, max }: Required<Pick<ScrubBounds, "min" | "max">>,
): number {
  if (max <= min) return 0;
  return Math.min(1, Math.max(0, (value - min) / (max - min)));
}

export function steppedValue(
  value: number,
  direction: 1 | -1,
  step: number,
  modifiers: ScrubModifiers,
  decimals: number,
  bounds: ScrubBounds,
): number {
  return roundWithinBounds(
    value + direction * step * modifierScale(modifiers),
    decimals,
    bounds,
    value,
  );
}

export function rangeHint(bounds: ScrubBounds, unit?: string): string {
  const suffix = unit ? ` ${unit}` : "";
  const formatLimit = (limit: number) =>
    bounds.exact ? String(limit) : formatScrub(limit, placesOf(limit));
  if (bounds.min !== undefined && bounds.max !== undefined)
    return `Enter a number from ${formatLimit(bounds.min)} to ${formatLimit(bounds.max)}${suffix}`;
  if (bounds.min !== undefined)
    return `Enter a number of at least ${formatLimit(bounds.min)}${suffix}`;
  if (bounds.max !== undefined)
    return `Enter a number of at most ${formatLimit(bounds.max)}${suffix}`;
  return "Enter a number";
}
