type StartedEntry = { start: number; index: number };
type StartedIndex = { entries: StartedEntry[]; hasNaN: boolean };

const startedIndexes = new WeakMap<readonly (number | null)[], StartedIndex>();

function startedIndexOf(wordStarts: readonly (number | null)[]): StartedIndex {
  const cached = startedIndexes.get(wordStarts);
  if (cached) return cached;
  const entries: StartedEntry[] = [];
  let sorted = true;
  let hasNaN = false;
  for (let index = 0; index < wordStarts.length; index++) {
    const start = wordStarts[index];
    if (start === null || start === undefined) continue;
    if (Number.isNaN(start)) {
      hasNaN = true;
      continue;
    }
    const prev = entries[entries.length - 1];
    if (
      sorted &&
      prev !== undefined &&
      !(prev.start < start || (prev.start === start && prev.index <= index))
    ) {
      sorted = false;
    }
    entries.push({ start, index });
  }
  if (!sorted) {
    entries.sort((a, b) => a.start - b.start || a.index - b.index);
  }
  const built = { entries, hasNaN };
  startedIndexes.set(wordStarts, built);
  return built;
}

function linearLastStartedWordAt(
  wordStarts: readonly (number | null)[],
  seconds: number,
): number | undefined {
  let best: number | undefined;
  wordStarts.forEach((start, index) => {
    if (start === null || start > seconds) return;
    if (best === undefined || start >= (wordStarts[best] ?? 0)) best = index;
  });
  return best;
}

export function lastStartedWordAt(
  wordStarts: readonly (number | null)[],
  seconds: number,
): number | undefined {
  if (wordStarts.length === 0) return undefined;
  if (Number.isNaN(seconds))
    return linearLastStartedWordAt(wordStarts, seconds);
  const { entries, hasNaN } = startedIndexOf(wordStarts);
  if (hasNaN) return linearLastStartedWordAt(wordStarts, seconds);
  let lo = 0;
  let hi = entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (entries[mid]!.start <= seconds) lo = mid + 1;
    else hi = mid;
  }
  return lo > 0 ? entries[lo - 1]!.index : undefined;
}

export type GuestEmpty = "none" | "cut" | "unplaced" | "untimed";

export const GUEST_EMPTY_COPY: Record<GuestEmpty, string> = {
  none: "The host has not made a transcript of this version.",
  cut: "Every word of this version has been cut or ignored.",
  unplaced: "The words of this version are not on the timeline yet.",
  untimed: "The transcript of this version has no word timings yet.",
};
