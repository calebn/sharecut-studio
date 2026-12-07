export type TimedChapter = { id: string; at: number; title: string };

export function finiteAt(at: number): number {
  return Number.isFinite(at) ? at : 0;
}

export function chapterSecond(at: number): number {
  return Math.floor(Math.round(Math.max(0, finiteAt(at)) * 10) / 10);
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

export function chapterName(chapter: { title: string }): string {
  return chapter.title.trim() || "A chapter";
}
