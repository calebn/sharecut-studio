import { TIME_EPS_SEC } from "../types/limits.generated";
import type { ProjectView } from "../types/project";
import { anchoredPlayheadAfterProject } from "./playheadAnchor";

type Show = ProjectView | null;
type Span = { readonly start: number; readonly end: number };

/** Shorter than this, nothing is left to show: the host refuses such an overlay too. */
const MIN_LEFT_SEC = 0.05;
/** How far inside a stretch its first and last moments are read. */
const INSIDE_SEC = TIME_EPS_SEC / 2;

/** How much later the moment at *sec* of *before* is in *now*. */
function movedBy(before: Show, now: Show, sec: number): number {
  const moved = anchoredPlayheadAfterProject(before, now, sec);
  return moved === null ? 0 : moved - sec;
}

/**
 * Where a moment of *before* is in *now*, after edits by anyone, an Undo too: at the same
 * words. A moment that was cut is where the show goes on after the cut.
 */
export function followedSec(before: Show, now: Show, sec: number): number {
  // The very start of the show is a moment like others: an intro can push it back.
  return Math.max(0, sec + movedBy(before, now, Math.max(sec, INSIDE_SEC)));
}

/** Where a stretch of *before* is in *now*, or null when next to nothing of it is left. */
export function followedSpan(before: Show, now: Show, span: Span): Span | null {
  const start = followedSec(before, now, span.start);
  // By its last moment: what comes after it can have moved elsewhere.
  const end = span.end + movedBy(before, now, span.end - INSIDE_SEC);
  return end - start < MIN_LEFT_SEC ? null : { start, end };
}
