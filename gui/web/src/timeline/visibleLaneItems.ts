import type { ClipRow } from "../types/project";
import { lowerBound, upperBound } from "../utils/math";
import {
  type LaneViewportWindow,
  VIRTUALIZE_MIN_CLIPS,
} from "./useLaneViewportWindow";

/** Minimum pixel spacing between adjacent unretained seam/join marks before dense culling skips them. */
export const MIN_SEAM_SPACING_PX = 12;

type IdIndexMap = Map<string, number | number[]>;

function addToIdMap(map: IdIndexMap, id: string, index: number): void {
  const existing = map.get(id);
  if (existing === undefined) {
    map.set(id, index);
  } else if (Array.isArray(existing)) {
    existing.push(index);
  } else {
    map.set(id, [existing, index]);
  }
}

function pushFromIdMap(
  out: number[],
  map: IdIndexMap,
  id: string | null | undefined,
): void {
  if (id == null) return;
  const hit = map.get(id);
  if (hit === undefined) return;
  if (Array.isArray(hit)) {
    for (let i = 0; i < hit.length; i += 1) {
      out.push(hit[i]!);
    }
  } else {
    out.push(hit);
  }
}

function windowBounds(
  starts: readonly number[],
  leftFilterValues: readonly number[],
  window: LaneViewportWindow,
  zoomPxPerSec: number,
): { lo: number; hi: number } {
  const leftSec = window.leftPx / zoomPxPerSec;
  const rightSec = window.rightPx / zoomPxPerSec;
  const leftEps = Math.max(1e-9, Math.abs(leftSec) * 1e-12);
  const rightEps = Math.max(1e-9, Math.abs(rightSec) * 1e-12);
  return {
    lo: lowerBound(leftFilterValues, leftSec - leftEps),
    hi: upperBound(starts, rightSec + rightEps),
  };
}

function isFiniteWindow(
  window: LaneViewportWindow | null,
  zoomPxPerSec: number,
): window is LaneViewportWindow {
  return (
    window !== null &&
    Number.isFinite(zoomPxPerSec) &&
    Number.isFinite(window.leftPx) &&
    Number.isFinite(window.rightPx)
  );
}

function mergeWindowedIndices<T>(
  extra: number[],
  lo: number,
  hi: number,
  shouldInclude: (i: number) => boolean,
  emit: (i: number) => T,
): T[] {
  extra.sort((a, b) => a - b);
  const out: T[] = [];
  let e = 0;
  const nExtra = extra.length;
  let lastPushed = -1;

  while (e < nExtra && extra[e]! < lo) {
    const idx = extra[e]!;
    if (idx !== lastPushed) {
      out.push(emit(idx));
      lastPushed = idx;
    }
    e += 1;
  }

  for (let i = lo; i < hi; i += 1) {
    while (e < nExtra && extra[e]! < i) {
      const idx = extra[e]!;
      if (idx !== lastPushed) {
        out.push(emit(idx));
        lastPushed = idx;
      }
      e += 1;
    }
    if (e < nExtra && extra[e] === i) {
      if (i !== lastPushed) {
        out.push(emit(i));
        lastPushed = i;
      }
      while (e < nExtra && extra[e] === i) {
        e += 1;
      }
      continue;
    }
    if (shouldInclude(i)) {
      out.push(emit(i));
      lastPushed = i;
    }
  }

  while (e < nExtra) {
    const idx = extra[e]!;
    if (idx !== lastPushed) {
      out.push(emit(idx));
      lastPushed = idx;
    }
    e += 1;
  }

  return out;
}

function isOccludedByNeighbor(
  xPx: number,
  prevSec: number | null,
  nextSec: number | null,
  zoomPxPerSec: number,
): boolean {
  const prevPx = prevSec !== null ? prevSec * zoomPxPerSec : null;
  const nextPx = nextSec !== null ? nextSec * zoomPxPerSec : null;
  return (
    (prevPx !== null && Math.abs(xPx - prevPx) < MIN_SEAM_SPACING_PX) ||
    (nextPx !== null && Math.abs(nextPx - xPx) < MIN_SEAM_SPACING_PX)
  );
}

type ClipWindowIndex = {
  sorted: boolean;
  starts: number[];
  prefixMaxEnds: number[];
  byId: IdIndexMap;
};

const clipIndexCache = new WeakMap<readonly ClipRow[], ClipWindowIndex>();

function getClipWindowIndex(clips: readonly ClipRow[]): ClipWindowIndex {
  const cached = clipIndexCache.get(clips);
  if (cached) return cached;

  const n = clips.length;
  const starts = new Array<number>(n);
  const prefixMaxEnds = new Array<number>(n);
  const byId: IdIndexMap = new Map();
  let sorted = true;
  let prevStart = Number.NEGATIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;

  for (let i = 0; i < n; i += 1) {
    const clip = clips[i]!;
    const start = clip.timeline_start;
    const end = clip.timeline_end;
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < prevStart) {
      sorted = false;
    }
    prevStart = start;
    if (end > maxEnd) {
      maxEnd = end;
    }
    starts[i] = start;
    prefixMaxEnds[i] = maxEnd;
    addToIdMap(byId, clip.id, i);
  }

  const built: ClipWindowIndex = { sorted, starts, prefixMaxEnds, byId };
  clipIndexCache.set(clips, built);
  return built;
}

/**
 * Original clip indices to keep mounted in a lane for the active viewport
 * window. Always retains the first and last clips plus any clip in `retainIds`
 * (selected, moving, rolling, inspected, focused, or actively ripple-trimmed).
 */
export function visibleClipIndices(opts: {
  clips: readonly ClipRow[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  retainIds: ReadonlySet<string>;
}): number[] {
  const { clips, zoomPxPerSec, window, retainIds } = opts;
  if (!window || clips.length <= VIRTUALIZE_MIN_CLIPS || zoomPxPerSec <= 0) {
    return clips.map((_, i) => i);
  }
  const index = getClipWindowIndex(clips);
  if (index.sorted && isFiniteWindow(window, zoomPxPerSec)) {
    const { lo, hi } = windowBounds(
      index.starts,
      index.prefixMaxEnds,
      window,
      zoomPxPerSec,
    );
    const extra: number[] = [0, clips.length - 1];
    for (const id of retainIds) {
      pushFromIdMap(extra, index.byId, id);
    }
    return mergeWindowedIndices(
      extra,
      lo,
      hi,
      (i) => {
        const clip = clips[i]!;
        const startPx = clip.timeline_start * zoomPxPerSec;
        const endPx = clip.timeline_end * zoomPxPerSec;
        return endPx >= window.leftPx && startPx <= window.rightPx;
      },
      (i) => i,
    );
  }
  const indices: number[] = [];
  for (let i = 0; i < clips.length; i += 1) {
    const clip = clips[i]!;
    if (i === 0 || i === clips.length - 1 || retainIds.has(clip.id)) {
      indices.push(i);
      continue;
    }
    const startPx = clip.timeline_start * zoomPxPerSec;
    const endPx = clip.timeline_end * zoomPxPerSec;
    if (endPx >= window.leftPx && startPx <= window.rightPx) {
      indices.push(i);
    }
  }
  return indices;
}

type JoinLike = { id: string; left: ClipRow; right: ClipRow };

type JoinWindowIndex = {
  sorted: boolean;
  starts: number[];
  byLeftClipId: IdIndexMap;
  byRightClipId: IdIndexMap;
};

const joinIndexCache = new WeakMap<readonly JoinLike[], JoinWindowIndex>();

function getJoinWindowIndex(joins: readonly JoinLike[]): JoinWindowIndex {
  const cached = joinIndexCache.get(joins);
  if (cached) return cached;

  const n = joins.length;
  const starts = new Array<number>(n);
  const byLeftClipId: IdIndexMap = new Map();
  const byRightClipId: IdIndexMap = new Map();
  let sorted = true;
  let prevStart = Number.NEGATIVE_INFINITY;

  for (let i = 0; i < n; i += 1) {
    const join = joins[i]!;
    const start = join.right.timeline_start;
    if (!Number.isFinite(start) || start < prevStart) {
      sorted = false;
    }
    prevStart = start;
    starts[i] = start;
    addToIdMap(byLeftClipId, join.left.id, i);
    addToIdMap(byRightClipId, join.right.id, i);
  }

  const built: JoinWindowIndex = {
    sorted,
    starts,
    byLeftClipId,
    byRightClipId,
  };
  joinIndexCache.set(joins, built);
  return built;
}

/**
 * Join pairs whose boundary falls inside the active viewport window (and is not
 * occluded by a closer neighbor when dense) or whose clips/draft/roll state
 * requires them to stay mounted.
 */
export function visibleJoinPairs<T extends JoinLike>(opts: {
  joins: readonly T[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  retainClipIds: ReadonlySet<string>;
  activeJoinRightClipId?: string | null;
  rollPreview?: { leftClipId: string; rightClipId: string } | null;
}): readonly T[] {
  const {
    joins,
    zoomPxPerSec,
    window,
    retainClipIds,
    activeJoinRightClipId,
    rollPreview,
  } = opts;
  const dense = joins.length > VIRTUALIZE_MIN_CLIPS;
  if (zoomPxPerSec <= 0 || (!window && !dense)) {
    return joins;
  }
  if (isFiniteWindow(window, zoomPxPerSec)) {
    const index = getJoinWindowIndex(joins);
    if (index.sorted) {
      const { lo, hi } = windowBounds(
        index.starts,
        index.starts,
        window,
        zoomPxPerSec,
      );
      const extra: number[] = [];
      for (const id of retainClipIds) {
        pushFromIdMap(extra, index.byLeftClipId, id);
        pushFromIdMap(extra, index.byRightClipId, id);
      }
      pushFromIdMap(extra, index.byRightClipId, activeJoinRightClipId);
      if (rollPreview != null) {
        pushFromIdMap(extra, index.byLeftClipId, rollPreview.leftClipId);
        pushFromIdMap(extra, index.byRightClipId, rollPreview.rightClipId);
      }
      return mergeWindowedIndices(
        extra,
        lo,
        hi,
        (i) => {
          const joinPx = index.starts[i]! * zoomPxPerSec;
          if (joinPx < window.leftPx || joinPx > window.rightPx) {
            return false;
          }
          if (!dense) return true;
          return !isOccludedByNeighbor(
            joinPx,
            i > 0 ? index.starts[i - 1]! : null,
            i + 1 < joins.length ? index.starts[i + 1]! : null,
            zoomPxPerSec,
          );
        },
        (i) => joins[i]!,
      );
    }
  }
  return joins.filter((j, i) => {
    if (
      retainClipIds.has(j.left.id) ||
      retainClipIds.has(j.right.id) ||
      j.right.id === activeJoinRightClipId ||
      (rollPreview != null &&
        (rollPreview.leftClipId === j.left.id ||
          rollPreview.rightClipId === j.right.id))
    ) {
      return true;
    }
    const joinPx = j.right.timeline_start * zoomPxPerSec;
    if (window && (joinPx < window.leftPx || joinPx > window.rightPx)) {
      return false;
    }
    if (dense) {
      return !isOccludedByNeighbor(
        joinPx,
        i > 0 ? joins[i - 1]!.right.timeline_start : null,
        i + 1 < joins.length ? joins[i + 1]!.right.timeline_start : null,
        zoomPxPerSec,
      );
    }
    return true;
  });
}

export type SeamItem = {
  id: string;
  atSec?: number;
  joinSec?: number;
  leftClipId?: string;
  rightClipId?: string;
  left?: { id: string };
  right?: { id: string };
};

function seamSec(seam: SeamItem): number {
  return seam.atSec ?? seam.joinSec ?? 0;
}

function seamXPx(seam: SeamItem, zoomPxPerSec: number): number {
  return seamSec(seam) * zoomPxPerSec;
}

type SeamWindowIndex = {
  sorted: boolean;
  xs: number[];
  byId: IdIndexMap;
  byLeftClipId: IdIndexMap;
  byRightClipId: IdIndexMap;
};

const seamIndexCache = new WeakMap<readonly SeamItem[], SeamWindowIndex>();

function getSeamWindowIndex(seams: readonly SeamItem[]): SeamWindowIndex {
  const cached = seamIndexCache.get(seams);
  if (cached) return cached;

  const n = seams.length;
  const xs = new Array<number>(n);
  const byId: IdIndexMap = new Map();
  const byLeftClipId: IdIndexMap = new Map();
  const byRightClipId: IdIndexMap = new Map();
  let sorted = true;
  let prevX = Number.NEGATIVE_INFINITY;

  for (let i = 0; i < n; i += 1) {
    const seam = seams[i]!;
    const x = seamSec(seam);
    if (!Number.isFinite(x) || x < prevX) {
      sorted = false;
    }
    prevX = x;
    xs[i] = x;
    addToIdMap(byId, seam.id, i);
    const leftId = seam.leftClipId ?? seam.left?.id;
    const rightId = seam.rightClipId ?? seam.right?.id;
    if (leftId != null) addToIdMap(byLeftClipId, leftId, i);
    if (rightId != null) addToIdMap(byRightClipId, rightId, i);
  }

  const built: SeamWindowIndex = {
    sorted,
    xs,
    byId,
    byLeftClipId,
    byRightClipId,
  };
  seamIndexCache.set(seams, built);
  return built;
}

/**
 * Original seam indices inside the active viewport window (excluding dense
 * occluded seams when `seams.length > VIRTUALIZE_MIN_CLIPS`), plus any
 * selected, rolling, or clip-retained seam.
 */
export function visibleSeamIndices(opts: {
  seams: readonly SeamItem[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  selectedSeamId?: string | null;
  rollPreview?: { leftClipId: string; rightClipId: string } | null;
  retainClipIds?: ReadonlySet<string>;
}): number[] {
  const {
    seams,
    zoomPxPerSec,
    window,
    selectedSeamId,
    rollPreview,
    retainClipIds,
  } = opts;
  const dense = seams.length > VIRTUALIZE_MIN_CLIPS;
  if (zoomPxPerSec <= 0 || (!window && !dense)) {
    return seams.map((_, i) => i);
  }
  if (isFiniteWindow(window, zoomPxPerSec)) {
    const index = getSeamWindowIndex(seams);
    if (index.sorted) {
      const { lo, hi } = windowBounds(index.xs, index.xs, window, zoomPxPerSec);
      const extra: number[] = [];
      pushFromIdMap(extra, index.byId, selectedSeamId);
      if (rollPreview != null) {
        pushFromIdMap(extra, index.byLeftClipId, rollPreview.leftClipId);
        pushFromIdMap(extra, index.byRightClipId, rollPreview.rightClipId);
      }
      if (retainClipIds != null) {
        for (const id of retainClipIds) {
          pushFromIdMap(extra, index.byLeftClipId, id);
          pushFromIdMap(extra, index.byRightClipId, id);
        }
      }
      return mergeWindowedIndices(
        extra,
        lo,
        hi,
        (i) => {
          const xPx = index.xs[i]! * zoomPxPerSec;
          if (xPx < window.leftPx || xPx > window.rightPx) {
            return false;
          }
          if (!dense) return true;
          return !isOccludedByNeighbor(
            xPx,
            i > 0 ? index.xs[i - 1]! : null,
            i + 1 < seams.length ? index.xs[i + 1]! : null,
            zoomPxPerSec,
          );
        },
        (i) => i,
      );
    }
  }
  const indices: number[] = [];
  for (let i = 0; i < seams.length; i += 1) {
    const seam = seams[i]!;
    const leftId = seam.leftClipId ?? seam.left?.id;
    const rightId = seam.rightClipId ?? seam.right?.id;
    if (
      seam.id === selectedSeamId ||
      (rollPreview != null &&
        (leftId === rollPreview.leftClipId ||
          rightId === rollPreview.rightClipId)) ||
      (retainClipIds != null &&
        ((leftId != null && retainClipIds.has(leftId)) ||
          (rightId != null && retainClipIds.has(rightId))))
    ) {
      indices.push(i);
      continue;
    }
    const xPx = seamXPx(seam, zoomPxPerSec);
    if (window && (xPx < window.leftPx || xPx > window.rightPx)) {
      continue;
    }
    if (dense) {
      if (
        isOccludedByNeighbor(
          xPx,
          i > 0 ? seamSec(seams[i - 1]!) : null,
          i + 1 < seams.length ? seamSec(seams[i + 1]!) : null,
          zoomPxPerSec,
        )
      ) {
        continue;
      }
    }
    indices.push(i);
  }
  return indices;
}
