import type { OverviewTick } from "../../system/OverviewStrip";
import type { HearMode, PlayerChapter } from "../../system/Player";
import { hasCutsSaved } from "../../system/seconds";
import type { ChapterMarker } from "../../types/project";
import type { AuditionMode } from "../../types/session";
import { formatSpan } from "../../utils/formatSpan";
import { upperBound } from "../../utils/math";
import { clampToSession, formatTimeShort } from "../../utils/time";

const HEAR_FOR_AUDITION = {
  mix: "mix",
  fx: "edited",
  raw: "original",
} as const satisfies Record<AuditionMode, HearMode>;

const AUDITION_FOR_HEAR: Record<HearMode, AuditionMode> = {
  mix: "mix",
  edited: "fx",
  original: "raw",
};

export function hearModeOf<T extends AuditionMode>(
  mode: T,
): (typeof HEAR_FOR_AUDITION)[T] {
  return HEAR_FOR_AUDITION[mode];
}

export function auditionOf(mode: HearMode): AuditionMode {
  return AUDITION_FOR_HEAR[mode];
}

export function auditionSideOf(mode: AuditionMode): "A" | "B" {
  return mode === "raw" ? "A" : "B";
}

/** The edited-length delta the Cuts pill shows, e.g. `−4 min 10 s`; nothing when no cut has been applied. */
export function cutsLabel(removedSec: number): string | undefined {
  return hasCutsSaved(removedSec) ? `−${formatSpan(removedSec)}` : undefined;
}

/** Chapters by time. The Player's chapter indexes are positions in this order. */
export function sortChapters(
  chapters: readonly ChapterMarker[],
): ChapterMarker[] {
  return [...chapters].sort((a, b) => a.time - b.time);
}

/** The Player's chapters for markers already in `sortChapters` order. */
export function playerChapters(
  sorted: readonly ChapterMarker[],
  durationSec: number,
): PlayerChapter[] {
  return sorted.map((chapter) => {
    const time =
      durationSec > 0
        ? clampToSession(chapter.time, durationSec)
        : chapter.time;
    return {
      title: chapter.title,
      time: formatTimeShort(time),
      at: durationSec > 0 ? time / durationSec : 0,
    };
  });
}

type ChapterIndex = {
  readonly sorted: boolean;
  readonly times: number[];
};

const chapterIndexCache = new WeakMap<readonly ChapterMarker[], ChapterIndex>();

function getChapterIndex(sorted: readonly ChapterMarker[]): ChapterIndex {
  const existing = chapterIndexCache.get(sorted);
  if (existing) return existing;
  const n = sorted.length;
  const times = new Array<number>(n);
  let prev = Number.NEGATIVE_INFINITY;
  let isSorted = true;
  for (let i = 0; i < n; i += 1) {
    const t = sorted[i]!.time;
    if (!Number.isFinite(t) || t < prev) {
      isSorted = false;
      break;
    }
    prev = t;
    times[i] = t;
  }
  const entry: ChapterIndex = isSorted
    ? { sorted: true, times }
    : { sorted: false, times: [] };
  chapterIndexCache.set(sorted, entry);
  return entry;
}

/** The chapter the playhead is in: the last one that has started. */
export function chapterIndexAt(
  sorted: readonly ChapterMarker[],
  playheadSec: number,
): number | undefined {
  if (sorted.length === 0) return undefined;
  const cached = getChapterIndex(sorted);
  if (cached.sorted && Number.isFinite(playheadSec)) {
    const idx = upperBound(cached.times, playheadSec) - 1;
    return idx < 0 ? undefined : idx;
  }
  const index = sorted.findLastIndex((chapter) => chapter.time <= playheadSec);
  return index < 0 ? undefined : index;
}

export function playerTicks(
  chapters: readonly PlayerChapter[],
  commentTimes: readonly number[],
  durationSec: number,
  suggestionTimes: readonly number[] = [],
): OverviewTick[] {
  const at = (time: number) => Math.min(1, Math.max(0, time / durationSec));
  const comments: OverviewTick[] =
    durationSec > 0
      ? commentTimes.map((time) => ({ at: at(time), kind: "comment" }))
      : [];
  // Clamp before deduping so two times past the end share one tick (and key).
  const suggestions: OverviewTick[] =
    durationSec > 0
      ? [...new Set(suggestionTimes.map(at))].map((a) => ({
          at: a,
          kind: "suggestion",
        }))
      : [];
  return [
    ...[...new Set(chapters.map((chapter) => chapter.at))].map((at) => ({
      at,
      kind: "chapter" as const,
    })),
    ...comments,
    ...suggestions,
  ];
}
