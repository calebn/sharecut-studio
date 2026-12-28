import type { CaptionCueResponse } from "../api";

/** The caption on screen at a moment, or before it the one that comes next. */
export type CaptionMoment = {
  /** Its place in the list, -1 between captions. */
  readonly shown: number;
  /** The first one that starts later; the list's length after the last. */
  readonly next: number;
};

type CaptionTimes = Pick<CaptionCueResponse, "start_sec" | "end_sec">;

/** Where *sec* falls in *cues*, which follow each other in time. */
export function captionMoment(
  cues: readonly CaptionTimes[],
  sec: number,
): CaptionMoment {
  let low = 0;
  let high = cues.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if ((cues[middle]?.start_sec ?? 0) <= sec) low = middle + 1;
    else high = middle;
  }
  const last = cues[low - 1];
  return {
    shown: last !== undefined && sec < last.end_sec ? low - 1 : -1,
    next: low,
  };
}
