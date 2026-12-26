import { CHAPTER_GRID_PER_SEC } from "./chapterRules";

export function cutTenths(sec: number): number {
  return Number.isFinite(sec) && sec > 0
    ? Math.round(sec * CHAPTER_GRID_PER_SEC)
    : 0;
}

/** Under 10 s one decimal ("3.2 s"); from 10 s whole units ("12 s", "1 min 12 s"). */
export function formatSpan(sec: number): string {
  const tenths = cutTenths(sec);
  if (tenths < 10 * CHAPTER_GRID_PER_SEC) {
    return `${(tenths / CHAPTER_GRID_PER_SEC).toFixed(1)} s`;
  }
  const total = Math.round(sec);
  const min = Math.floor(total / 60);
  const rest = total % 60;
  if (min === 0) return `${rest} s`;
  return rest === 0 ? `${min} min` : `${min} min ${rest} s`;
}
