import { toastCopy } from "./toastCatalog";

export type TimedChapter = { id: string; at: number; title: string };

export function finiteAt(at: number): number {
  return Number.isFinite(at) ? at : 0;
}

export const MAX_CHAPTER_SEC = 1e12;

export function chapterSecond(at: number): number {
  const clamped = Math.min(Math.max(0, finiteAt(at)), MAX_CHAPTER_SEC);
  return Math.floor(Math.round(clamped * 10) / 10);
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

const EDGE_SPACE = /^[\s\u001c-\u001f\u0085]+|[\s\u001c-\u001f\u0085]+$/g;

export function chapterTitle(text: string): string {
  return text.replace(EDGE_SPACE, "");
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
  const taken = new Set(chapters.map((c) => c.title));
  let number = chapters.length + 1;
  while (taken.has(`Chapter ${number}`)) number += 1;
  return `Chapter ${number}`;
}
