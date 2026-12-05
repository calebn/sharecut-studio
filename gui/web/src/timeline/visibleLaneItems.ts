import type { ClipRow } from "../types/project";
import {
  type LaneViewportWindow,
  VIRTUALIZE_MIN_CLIPS,
} from "./useLaneViewportWindow";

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

/**
 * Join pairs whose boundary falls inside the active viewport window or whose
 * clips/draft/roll state requires them to stay mounted.
 */
export function visibleJoinPairs<
  T extends { id: string; left: ClipRow; right: ClipRow },
>(opts: {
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
  if (!window || zoomPxPerSec <= 0) {
    return joins;
  }
  return joins.filter((j) => {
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
    return joinPx >= window.leftPx && joinPx <= window.rightPx;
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

/**
 * Original seam indices inside the active viewport window, plus any selected
 * or actively rolling seam.
 */
export function visibleSeamIndices(opts: {
  seams: readonly SeamItem[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  selectedSeamId?: string | null;
  rollPreview?: { leftClipId: string; rightClipId: string } | null;
}): number[] {
  const { seams, zoomPxPerSec, window, selectedSeamId, rollPreview } = opts;
  if (!window || zoomPxPerSec <= 0) {
    return seams.map((_, i) => i);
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
          rightId === rollPreview.rightClipId))
    ) {
      indices.push(i);
      continue;
    }
    const atSec = seam.atSec ?? seam.joinSec ?? 0;
    const xPx = atSec * zoomPxPerSec;
    if (xPx >= window.leftPx && xPx <= window.rightPx) {
      indices.push(i);
    }
  }
  return indices;
}
