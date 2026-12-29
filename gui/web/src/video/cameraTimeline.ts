import type { VideoCameraTimelineResponse } from "../types/api.generated";

/** Where the edited show reads one camera's files, as the host maps it. */
export type CameraTimeline = VideoCameraTimelineResponse;
export type CameraTimelines = Readonly<Record<string, CameraTimeline>>;

/** A moment in one camera file. `rate` is file seconds per show second. */
export type FileTime = {
  readonly quickFp: string | null;
  readonly sec: number;
  readonly rate: number;
};

/** From `showSec` on, the show plays a file from its second `fileSec`, at `rate`. */
export type FilePlace = {
  readonly showSec: number;
  readonly fileSec: number;
  readonly rate: number;
};

/** The playhead stops up to this far past the end of the show. */
export const HOLD_LAST_FRAME_SEC = 0.15;

/** Close enough to the end of a stretch to be its last frame, and still in it. */
export const INSIDE_END_SEC = 0.01;
/** Longer than any file, so a stretch behind counts only when there is no other. */
const BEHIND_SEC = 1e9;

type SpanRow = CameraTimeline["spans"][number];

/** The last row that starts at or before `showSec`. */
export function spanIndexAt(
  spans: readonly (readonly [number, ...unknown[]])[],
  showSec: number,
): number {
  let low = 0;
  let high = spans.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if ((spans[mid]?.[0] ?? Number.POSITIVE_INFINITY) <= showSec) low = mid + 1;
    else high = mid;
  }
  return low - 1;
}

/**
 * The file moment a camera shows at `showSec`, or null where the show has no
 * picture from it. A camera that is not synced yet has no place in the show, so
 * its file runs from the start of the show.
 */
export function fileTimeAt(
  timeline: CameraTimeline,
  showSec: number,
): FileTime | null {
  if (!timeline.synced) {
    return { quickFp: timeline.files[0] ?? null, sec: showSec, rate: 1 };
  }
  const { spans, files } = timeline;
  const index = spanIndexAt(spans, showSec);
  const span = spans[index];
  if (!span) return null;
  const [start, end, file, fileSec, rate] = span;
  const last = index === spans.length - 1;
  if (last ? showSec > end + HOLD_LAST_FRAME_SEC : showSec >= end) return null;
  return {
    quickFp: files[file] ?? null,
    sec: fileSec + (Math.min(showSec, end) - start) * rate,
    rate,
  };
}

/** Whether the show can use a picture of this camera at `showSec`, as its saved shots do. */
export function hasPictureAt(
  timeline: CameraTimeline,
  showSec: number,
): boolean {
  const span = timeline.spans[spanIndexAt(timeline.spans, showSec)];
  return timeline.synced && span !== undefined && showSec < span[1];
}

/** Where the stretch at `showSec` starts; undefined for a file that runs with the show. */
export function filePlaceAt(
  timeline: CameraTimeline | null | undefined,
  showSec: number,
): FilePlace | undefined {
  if (!timeline?.synced) return undefined;
  const span = timeline.spans[spanIndexAt(timeline.spans, showSec)];
  return span && { showSec: span[0], fileSec: span[3], rate: span[4] };
}

/** The file shown at `showSec`; without a picture there, the one shown before it. */
export function shownFileAt(
  timeline: CameraTimeline,
  showSec: number,
): string | null {
  const { files, spans } = timeline;
  const span = spans[Math.max(0, spanIndexAt(spans, showSec))];
  return files[span ? span[2] : 0] ?? null;
}

/** The file that the show moves on to after the one at `showSec`. */
export function nextFileAt(
  timeline: CameraTimeline,
  showSec: number,
): string | null {
  const { files, spans } = timeline;
  if (files.length < 2) return null;
  const shown = shownFileAt(timeline, showSec);
  const next = spans
    .slice(Math.max(0, spanIndexAt(spans, showSec)))
    .find((span) => files[span[2]] !== shown);
  return (next && files[next[2]]) ?? null;
}

const distance = (value: number, low: number, high: number): number =>
  Math.max(low - value, value - high, 0);

/** The span of `quickFp` closest by `distanceTo`; of equals, the one closest to `showSec`. */
function nearestSpan(
  timeline: CameraTimeline,
  quickFp: string,
  showSec: number,
  distanceTo: (span: SpanRow) => number,
): SpanRow | null {
  let best: SpanRow | null = null;
  let bestAway = Number.POSITIVE_INFINITY;
  let bestFromShow = Number.POSITIVE_INFINITY;
  for (const span of timeline.spans) {
    if (timeline.files[span[2]] !== quickFp) continue;
    const away = distanceTo(span);
    const fromShow = distance(showSec, span[0], span[1]);
    if (away < bestAway || (away === bestAway && fromShow < bestFromShow)) {
      best = span;
      bestAway = away;
      bestFromShow = fromShow;
    }
  }
  return best;
}

const clamp = (value: number, low: number, high: number): number =>
  Math.min(high, Math.max(low, value));

/** The second of `quickFp` shown at `showSec`, or the closest one the show uses. */
export function nearestFileSec(
  timeline: CameraTimeline,
  quickFp: string,
  showSec: number,
): number {
  const shown = fileTimeAt(timeline, showSec);
  if (shown?.quickFp === quickFp || !timeline.synced) {
    return shown?.sec ?? showSec;
  }
  const span = nearestSpan(timeline, quickFp, showSec, ([start, end]) =>
    distance(showSec, start, end),
  );
  if (!span) return 0;
  const [start, end, , fileSec, rate] = span;
  return fileSec + (clamp(showSec, start, end) - start) * rate;
}

/**
 * The show second that reads `fileSec` of `quickFp`, or the closest one after a
 * cut. Where the show uses it more than once, the use closest to `showSec`.
 * A `direction` steps over a part that was cut out instead of back to its edge.
 */
export function nearestShowSec(
  timeline: CameraTimeline,
  quickFp: string,
  fileSec: number,
  showSec: number,
  direction = 0,
): number {
  if (!timeline.synced) return fileSec;
  const span = nearestSpan(
    timeline,
    quickFp,
    showSec,
    ([start, end, , from, rate]) => {
      const to = from + (end - start) * rate;
      const behind =
        (direction > 0 && to <= fileSec) || (direction < 0 && from >= fileSec);
      return distance(fileSec, from, to) + (behind ? BEHIND_SEC : 0);
    },
  );
  if (!span) return 0;
  const [start, end, , from, rate] = span;
  // The end itself already belongs to what comes after it.
  const last = Math.max(start, end - INSIDE_END_SEC);
  return rate > 0 ? clamp(start + (fileSec - from) / rate, start, last) : start;
}

/** {@link nearestFileSec} for whichever camera holds `quickFp`. */
export function fileSecOf(
  timelines: CameraTimelines | null,
  quickFp: string,
  showSec: number,
): number {
  const timeline = Object.values(timelines ?? {}).find((row) =>
    row.files.includes(quickFp),
  );
  return timeline ? nearestFileSec(timeline, quickFp, showSec) : showSec;
}
