import type { ProgramView } from "../types/project.generated";

export const REVIEW_LEAD_SEC = 1.5;

type Shots = Pick<ProgramView, "shots">;

const unreviewed = (video: Shots) =>
  video.shots
    .filter((shot) => shot.source === "auto" && !shot.reviewed)
    .sort((a, b) => a.start - b.start);

export function firstReviewId(
  video: Shots,
  playheadSec: number,
): string | null {
  const queue = unreviewed(video);
  return (queue.find((shot) => shot.end > playheadSec) ?? queue[0])?.id ?? null;
}

export function stepReviewId(
  video: Shots,
  fromId: string,
  direction: "prev" | "next",
  playheadSec = 0,
): string | null {
  const at =
    video.shots.find((shot) => shot.id === fromId)?.start ?? playheadSec;
  const queue = unreviewed(video);
  const found =
    direction === "next"
      ? queue.find((shot) => shot.start > at)
      : queue.filter((shot) => shot.start < at).at(-1);
  return found?.id ?? null;
}

export interface ReviewAfterMark {
  readonly id: string | null;
  readonly wrapped: boolean;
}

export function nextAfterId(video: Shots, id: string): ReviewAfterMark {
  const from = video.shots.find((shot) => shot.id === id);
  const rest = unreviewed(video).filter((shot) => shot.id !== id);
  const ahead = from
    ? rest.find((shot) => shot.start >= from.start)
    : undefined;
  if (ahead) return { id: ahead.id, wrapped: false };
  return { id: rest[0]?.id ?? null, wrapped: rest.length > 0 };
}

export function directorShotIds(video: Shots): string[] {
  return video.shots
    .filter((shot) => shot.source === "auto")
    .sort((a, b) => a.start - b.start)
    .map((shot) => shot.id);
}

export function reviewPosition(
  video: Shots,
  id: string,
  roster: readonly string[] = [],
): { readonly index: number; readonly total: number } | null {
  const kept = new Set(roster);
  const rows = video.shots
    .filter(
      (shot) => shot.source === "auto" || kept.has(shot.id) || shot.id === id,
    )
    .sort((a, b) => a.start - b.start);
  const index = rows.findIndex((shot) => shot.id === id);
  return index < 0 ? null : { index, total: rows.length };
}

export function allReviewedText(total: number): string {
  return `All ${String(total)} ${total === 1 ? "switch" : "switches"} reviewed`;
}

export function reviewTotals(video: Shots): {
  readonly total: number;
  readonly left: number;
} {
  const total = video.shots.filter((shot) => shot.source === "auto").length;
  return { total, left: unreviewed(video).length };
}
