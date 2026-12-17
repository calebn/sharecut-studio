import { CHAPTER_GRID_PER_SEC, MAX_CHAPTER_SEC } from "../utils/chapterRules";

const TENTHS_PER_MIN = 60 * CHAPTER_GRID_PER_SEC;
const TENTHS_PER_HOUR = 60 * TENTHS_PER_MIN;

export type TimeRange = { start: number; end: number };

function cutTenths(sec: number): number {
  return Number.isFinite(sec) && sec > 0
    ? Math.round(sec * CHAPTER_GRID_PER_SEC)
    : 0;
}

export function hasCutsSaved(sec: number): boolean {
  return cutTenths(sec) > 0;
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

export function formatCutsSaved(sec: number): string {
  return hasCutsSaved(sec) ? `${formatSpan(sec)} shorter` : "No cuts yet";
}

/** 2.94 is "2.9 s". */
export function formatSeconds(seconds: number): string {
  return `${seconds.toFixed(1)} s`;
}

export function formatClock(seconds: number, whole = false): string {
  const tenths = Number.isFinite(seconds)
    ? Math.round(
        Math.min(Math.max(0, seconds), MAX_CHAPTER_SEC) * CHAPTER_GRID_PER_SEC,
      )
    : 0;
  const hours = Math.floor(tenths / TENTHS_PER_HOUR);
  const minutes = Math.floor((tenths % TENTHS_PER_HOUR) / TENTHS_PER_MIN);
  const rest = (tenths % TENTHS_PER_MIN) / CHAPTER_GRID_PER_SEC;
  const secs = whole
    ? String(Math.floor(rest)).padStart(2, "0")
    : rest.toFixed(1).padStart(4, "0");
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, "0")}:${secs}`
    : `${minutes}:${secs}`;
}
