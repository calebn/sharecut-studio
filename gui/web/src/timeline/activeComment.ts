import type { TimelineComment } from "../types/project";
import { upperBound } from "../utils/math";

const INSTANT_EPS = 0.35;

type CommentSpan = { start: number; end: number };

type CommentIndex = {
  byId: Map<string, CommentSpan | CommentSpan[]>;
  starts: number[];
  ends: number[];
  ids: string[];
  origIndex: number[];
  prefixMaxEnds: number[];
};

const commentIndexCache = new WeakMap<
  readonly TimelineComment[],
  CommentIndex
>();

function buildCommentIndex(comments: readonly TimelineComment[]): CommentIndex {
  const byId = new Map<string, CommentSpan | CommentSpan[]>();
  const entries: {
    start: number;
    end: number;
    id: string;
    origIndex: number;
  }[] = [];

  for (let i = 0; i < comments.length; i += 1) {
    const c = comments[i]!;
    const start = c.timeline_start;
    if (Number.isNaN(start)) {
      continue;
    }
    const end =
      c.timeline_end != null && c.timeline_end > start
        ? c.timeline_end
        : start + INSTANT_EPS;
    const span: CommentSpan = { start, end };
    const existing = byId.get(c.id);
    if (existing === undefined) {
      byId.set(c.id, span);
    } else if (Array.isArray(existing)) {
      existing.push(span);
    } else {
      byId.set(c.id, [existing, span]);
    }
    entries.push({ start, end, id: c.id, origIndex: i });
  }

  entries.sort((a, b) =>
    a.start < b.start ? -1 : a.start > b.start ? 1 : a.origIndex - b.origIndex,
  );

  const n = entries.length;
  const starts = new Array<number>(n);
  const ends = new Array<number>(n);
  const ids = new Array<string>(n);
  const origIndex = new Array<number>(n);
  const prefixMaxEnds = new Array<number>(n);
  let maxEnd = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < n; i += 1) {
    const e = entries[i]!;
    starts[i] = e.start;
    ends[i] = e.end;
    ids[i] = e.id;
    origIndex[i] = e.origIndex;
    if (e.end > maxEnd) {
      maxEnd = e.end;
    }
    prefixMaxEnds[i] = maxEnd;
  }

  return { byId, starts, ends, ids, origIndex, prefixMaxEnds };
}

function getCommentIndex(comments: readonly TimelineComment[]): CommentIndex {
  let index = commentIndexCache.get(comments);
  if (!index) {
    index = buildCommentIndex(comments);
    commentIndexCache.set(comments, index);
  }
  return index;
}

function selectedCovers(
  selected: CommentSpan | CommentSpan[],
  playheadSec: number,
): boolean {
  if (!Array.isArray(selected)) {
    return playheadSec >= selected.start && playheadSec <= selected.end;
  }
  for (let i = 0; i < selected.length; i += 1) {
    const span = selected[i]!;
    if (playheadSec >= span.start && playheadSec <= span.end) {
      return true;
    }
  }
  return false;
}

/** The comment to show at `playheadSec`: the selected one, else the nearest start. */
export function activeCommentId(
  comments: readonly TimelineComment[],
  playheadSec: number,
  selectedCommentId: string | null,
): string | null {
  if (comments.length === 0 || !Number.isFinite(playheadSec)) {
    return null;
  }
  const index = getCommentIndex(comments);
  if (selectedCommentId != null) {
    const selected = index.byId.get(selectedCommentId);
    if (selected !== undefined && selectedCovers(selected, playheadSec)) {
      return selectedCommentId;
    }
  }

  const hi = upperBound(index.starts, playheadSec);
  if (hi === 0 || index.prefixMaxEnds[hi - 1]! < playheadSec) {
    return null;
  }

  let bestId: string | null = null;
  let bestDist = Number.POSITIVE_INFINITY;
  let bestOrigIndex = Number.POSITIVE_INFINITY;

  for (let i = hi - 1; i >= 0; i -= 1) {
    if (index.prefixMaxEnds[i]! < playheadSec) {
      break;
    }
    const dist = playheadSec - index.starts[i]!;
    if (dist > bestDist) {
      break;
    }
    if (
      index.ends[i]! >= playheadSec &&
      (dist < bestDist || index.origIndex[i]! < bestOrigIndex)
    ) {
      bestDist = dist;
      bestOrigIndex = index.origIndex[i]!;
      bestId = index.ids[i]!;
    }
  }
  return bestId;
}
