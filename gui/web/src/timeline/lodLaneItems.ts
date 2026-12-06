import type { ClipRow } from "../types/project";
import { originTrackId } from "../utils/timebase";
import {
  type LaneViewportWindow,
  VIRTUALIZE_MIN_CLIPS,
} from "./useLaneViewportWindow";
import { visibleClipIndices } from "./visibleLaneItems";

export {
  MIN_SEAM_SPACING_PX,
  type SeamItem,
  visibleClipIndices,
  visibleJoinPairs,
  visibleSeamIndices,
} from "./visibleLaneItems";

/** Minimum clip width (px) required to mount a full interactive `<ClipBlock>` on dense lanes. */
export const MIN_CLIP_DOM_PX = 4;

/** Maximum gap (px) between adjacent narrow non-retained clips coalesced into one LOD bar. */
export const MAX_COALESCE_GAP_PX = 1.5;

export type CoalescedClipRun = {
  key: string;
  startSec: number;
  endSec: number;
  count: number;
  originTrackId: string;
};

export type LodClipPlan = {
  clipIndices: number[];
  coalescedRuns: CoalescedClipRun[];
};

/**
 * Partition visible lane clips into full `<ClipBlock>` indices and lightweight
 * coalesced runs for narrow non-retained clips on dense lanes
 * (`clips.length > VIRTUALIZE_MIN_CLIPS`). Endpoints, retained clips, and clips
 * at least `MIN_CLIP_DOM_PX` wide always stay full `<ClipBlock>`s.
 */
export function lodClipPlan(opts: {
  clips: readonly ClipRow[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  retainIds: ReadonlySet<string>;
}): LodClipPlan {
  const { clips, zoomPxPerSec, window, retainIds } = opts;
  const indices = visibleClipIndices({
    clips,
    zoomPxPerSec,
    window,
    retainIds,
  });
  if (clips.length <= VIRTUALIZE_MIN_CLIPS || zoomPxPerSec <= 0) {
    return { clipIndices: indices, coalescedRuns: [] };
  }

  const clipIndices: number[] = [];
  const coalescedRuns: CoalescedClipRun[] = [];
  let run: CoalescedClipRun | null = null;

  for (const i of indices) {
    const clip = clips[i]!;
    const widthPx = (clip.timeline_end - clip.timeline_start) * zoomPxPerSec;
    if (
      i === 0 ||
      i === clips.length - 1 ||
      retainIds.has(clip.id) ||
      widthPx >= MIN_CLIP_DOM_PX
    ) {
      if (run !== null) {
        coalescedRuns.push(run);
        run = null;
      }
      clipIndices.push(i);
      continue;
    }

    if (
      run !== null &&
      (clip.timeline_start - run.endSec) * zoomPxPerSec <= MAX_COALESCE_GAP_PX
    ) {
      run.endSec = Math.max(run.endSec, clip.timeline_end);
      run.count += 1;
    } else {
      if (run !== null) {
        coalescedRuns.push(run);
      }
      run = {
        key: `lod-${clip.id}`,
        startSec: clip.timeline_start,
        endSec: clip.timeline_end,
        count: 1,
        originTrackId: originTrackId(clip),
      };
    }
  }

  if (run !== null) {
    coalescedRuns.push(run);
  }

  return { clipIndices, coalescedRuns };
}
