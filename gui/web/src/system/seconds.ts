import { CHAPTER_GRID_PER_SEC, MAX_CHAPTER_SEC } from "../utils/chapterRules";
import { cutTenths, formatSpan } from "../utils/formatSpan";

const TENTHS_PER_MIN = 60 * CHAPTER_GRID_PER_SEC;
const TENTHS_PER_HOUR = 60 * TENTHS_PER_MIN;

export type TimeRange = { start: number; end: number };

export function hasCutsSaved(sec: number): boolean {
  return cutTenths(sec) > 0;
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
