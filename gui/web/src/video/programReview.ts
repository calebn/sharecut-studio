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
): string | null {
  const queue = unreviewed(video);
  const at = queue.findIndex((shot) => shot.id === fromId);
  if (at < 0) return queue[0]?.id ?? null;
  const to = direction === "prev" ? at - 1 : at + 1;
  return queue[to]?.id ?? null;
}

export function nextAfterId(video: Shots, id: string): string | null {
  const from = video.shots.find((shot) => shot.id === id);
  if (!from) return null;
  return (
    unreviewed(video).find((shot) => shot.id !== id && shot.start >= from.start)
      ?.id ?? null
  );
}

export function reviewTotals(video: Shots): {
  readonly total: number;
  readonly left: number;
} {
  const total = video.shots.filter((shot) => shot.source === "auto").length;
  return { total, left: unreviewed(video).length };
}
