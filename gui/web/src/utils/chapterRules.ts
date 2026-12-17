import { chapterTitle } from "./chapterTitle";
import { toastCopy } from "./toastCatalog";

export { chapterTitle } from "./chapterTitle";

export type TimedChapter = { id: string; at: number; title: string };

export function finiteAt(at: number): number {
  return Number.isFinite(at) ? at : 0;
}

export const MAX_CHAPTER_SEC = 1e12;
/** Tenth-of-a-second steps per second (0.1 s chapter grid). */
export const CHAPTER_GRID_PER_SEC = 10;

export function chapterSecond(at: number): number {
  const clamped = Math.min(Math.max(0, finiteAt(at)), MAX_CHAPTER_SEC);
  return Math.floor(
    Math.round(clamped * CHAPTER_GRID_PER_SEC) / CHAPTER_GRID_PER_SEC,
  );
}

export function chapterInSecond<T extends TimedChapter>(
  chapters: readonly T[],
  at: number,
  exceptId?: string,
): T | undefined {
  const second = chapterSecond(at);
  return chapters.find(
    (c) => c.id !== exceptId && chapterSecond(c.at) === second,
  );
}

export function retimeBlocker<T extends TimedChapter>(
  chapters: readonly T[],
  id: string,
  at: number,
): T | undefined {
  const own = chapters.find((c) => c.id === id);
  if (own && chapterSecond(own.at) === chapterSecond(at)) return undefined;
  return chapterInSecond(chapters, at, id);
}

export function chapterClock(at: number): string {
  const total = chapterSecond(at);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = String(total % 60).padStart(2, "0");
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, "0")}:${secs}`
    : `${minutes}:${secs}`;
}

export function chapterName(chapter: { title: string }): string {
  return chapterTitle(chapter.title) || "A chapter";
}

export type ChapterRefusalCode =
  | "chapter_title_required"
  | "chapter_time_taken";

export type ChapterRefusal<T> = {
  code: ChapterRefusalCode;
  message: string;
  holder: T | null;
};

export function chapterEditRefusal<T extends TimedChapter>(
  chapters: readonly T[],
  edit: { id?: string; at: number; title: string },
): ChapterRefusal<T> | undefined {
  const old =
    edit.id === undefined ? undefined : chapters.find((c) => c.id === edit.id);
  if (!chapterTitle(edit.title)) {
    const kept = old ? chapterTitle(old.title) : "";
    if (!old || kept) {
      return {
        code: "chapter_title_required",
        message: toastCopy("chapters.needsTitle", kept),
        holder: null,
      };
    }
  }
  const holder = old
    ? retimeBlocker(chapters, old.id, edit.at)
    : chapterInSecond(chapters, edit.at);
  if (!holder) return undefined;
  return {
    code: "chapter_time_taken",
    message: toastCopy(
      "chapters.timeTaken",
      chapterName(holder),
      chapterClock(holder.at),
    ),
    holder,
  };
}

export function timedChapters(
  markers: readonly { time: number; title: string }[],
): TimedChapter[] {
  return markers.map((m, index) => ({
    id: String(index),
    at: m.time,
    title: m.title,
  }));
}

export function nextChapterTitle(
  chapters: readonly { title: string }[],
): string {
  const taken = new Set(chapters.map((c) => chapterTitle(c.title)));
  chapters.forEach((chapter, index) => {
    if (!chapterTitle(chapter.title)) {
      taken.add(`Chapter ${index + 1}`);
      taken.add(`Chapter ${index + 2}`);
    }
  });
  let number = chapters.length + 1;
  while (taken.has(`Chapter ${number}`)) number += 1;
  return `Chapter ${number}`;
}

function snapMaxTenths(duration: number): number {
  if (Number.isNaN(duration) || duration <= 0) return 0;
  if (!Number.isFinite(duration) || duration >= MAX_CHAPTER_SEC) {
    return MAX_CHAPTER_SEC * CHAPTER_GRID_PER_SEC;
  }
  return Math.floor(duration * CHAPTER_GRID_PER_SEC + 1e-9);
}

function snapRawTenths(at: number, maxTenths: number): number {
  if (at === Number.POSITIVE_INFINITY) return maxTenths;
  if (at <= 0 || at === Number.NEGATIVE_INFINITY) return 0;
  if (at >= MAX_CHAPTER_SEC) {
    return Math.min(MAX_CHAPTER_SEC * CHAPTER_GRID_PER_SEC, maxTenths);
  }
  return Math.min(
    Math.max(0, Math.round(at * CHAPTER_GRID_PER_SEC)),
    maxTenths,
  );
}

/** Snap a chapter time onto the 0.1 s grid within `[0, duration]`. */
export function snapChapterGrid(at: number, duration: number): number {
  return snapRawTenths(at, snapMaxTenths(duration)) / CHAPTER_GRID_PER_SEC;
}

/**
 * Snap a dragged chapter time to the nearest 0.1 s grid step in `[0, duration]`
 * outside any whole second held by another chapter (preserving the chapter's
 * own starting second when legacy chapters share it, and returning the dragged
 * chapter's current time unchanged if no free grid step exists in bounds).
 */
export function snapChapterTime<T extends TimedChapter>(
  chapters: readonly T[],
  id: string,
  at: number,
  duration: number,
): number {
  const own = chapters.find((c) => c.id === id);
  if (Number.isNaN(at)) {
    if (own) return own.at;
    return snapChapterTime(chapters, id, 0, duration);
  }
  const maxTenths = snapMaxTenths(duration);
  const rawTenths = snapRawTenths(at, maxTenths);
  const candidate = rawTenths / CHAPTER_GRID_PER_SEC;
  if (!retimeBlocker(chapters, id, candidate)) {
    return candidate;
  }
  const ownSecond = own === undefined ? null : chapterSecond(own.at);
  const taken = new Set<number>();
  for (const chapter of chapters) {
    if (chapter.id !== id) {
      taken.add(chapterSecond(chapter.at));
    }
  }
  if (ownSecond !== null) {
    taken.delete(ownSecond);
  }
  const startSecond = Math.floor(rawTenths / CHAPTER_GRID_PER_SEC);
  let leftSecond = startSecond - 1;
  while (leftSecond >= 0 && taken.has(leftSecond)) {
    leftSecond -= 1;
  }
  const leftTenths =
    leftSecond >= 0
      ? leftSecond * CHAPTER_GRID_PER_SEC + (CHAPTER_GRID_PER_SEC - 1)
      : null;
  let rightSecond = startSecond + 1;
  while (
    rightSecond * CHAPTER_GRID_PER_SEC <= maxTenths &&
    taken.has(rightSecond)
  ) {
    rightSecond += 1;
  }
  const rightTenths =
    rightSecond * CHAPTER_GRID_PER_SEC <= maxTenths
      ? rightSecond * CHAPTER_GRID_PER_SEC
      : null;
  if (leftTenths !== null && rightTenths !== null) {
    return (
      (rawTenths - leftTenths <= rightTenths - rawTenths
        ? leftTenths
        : rightTenths) / CHAPTER_GRID_PER_SEC
    );
  }
  if (leftTenths !== null) return leftTenths / CHAPTER_GRID_PER_SEC;
  if (rightTenths !== null) return rightTenths / CHAPTER_GRID_PER_SEC;
  return own ? own.at : candidate;
}
