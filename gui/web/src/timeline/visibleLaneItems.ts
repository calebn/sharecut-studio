import type { ClipRow } from "../types/project";
import {
  type LaneViewportWindow,
  VIRTUALIZE_MIN_CLIPS,
} from "./useLaneViewportWindow";

/** Minimum pixel spacing between adjacent unretained seam/join marks before dense culling skips them. */
export const MIN_SEAM_SPACING_PX = 12;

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
 * Join pairs whose boundary falls inside the active viewport window (and is not
 * occluded by a closer neighbor when dense) or whose clips/draft/roll state
 * requires them to stay mounted.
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
  const dense = joins.length > VIRTUALIZE_MIN_CLIPS;
  if (zoomPxPerSec <= 0 || (!window && !dense)) {
    return joins;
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
      const prevPx =
        i > 0 ? joins[i - 1]!.right.timeline_start * zoomPxPerSec : null;
      const nextPx =
        i + 1 < joins.length
          ? joins[i + 1]!.right.timeline_start * zoomPxPerSec
          : null;
      if (
        (prevPx !== null && Math.abs(joinPx - prevPx) < MIN_SEAM_SPACING_PX) ||
        (nextPx !== null && Math.abs(nextPx - joinPx) < MIN_SEAM_SPACING_PX)
      ) {
        return false;
      }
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

function seamXPx(seam: SeamItem, zoomPxPerSec: number): number {
  return (seam.atSec ?? seam.joinSec ?? 0) * zoomPxPerSec;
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
      const prevPx = i > 0 ? seamXPx(seams[i - 1]!, zoomPxPerSec) : null;
      const nextPx =
        i + 1 < seams.length ? seamXPx(seams[i + 1]!, zoomPxPerSec) : null;
      if (
        (prevPx !== null && Math.abs(xPx - prevPx) < MIN_SEAM_SPACING_PX) ||
        (nextPx !== null && Math.abs(nextPx - xPx) < MIN_SEAM_SPACING_PX)
      ) {
        continue;
      }
    }
    indices.push(i);
  }
  return indices;
}
