import type { ClipRow } from "../types/project";
import { markerVariant, pendingKind } from "../utils/editMarkerRegistry";
import { originTrackId } from "../utils/timebase";
import type { LaneEntry } from "./laneEntries";
import { pendingOverlayWidthPx } from "./pendingOverlayWidth";
import { LANE_JUMP } from "./timelineFocusOrder";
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

/** Minimum suggestion width (px) required to mount a full interactive `<PendingEditOverlay>` on dense lanes. */
export const MIN_PENDING_DOM_PX = MIN_CLIP_DOM_PX;

/** Maximum gap (px) between adjacent narrow non-retained suggestions of the same kind coalesced into one LOD bar. */
export const MAX_PENDING_COALESCE_GAP_PX = 6;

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

export type CoalescedPendingRun = {
  key: string;
  startSec: number;
  endSec: number;
  count: number;
  variant: string;
};

export type LodPendingPlan = {
  entries: readonly LaneEntry[];
  coalescedRuns: CoalescedPendingRun[];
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

/**
 * Partition drawn lane entries into interactive entries and lightweight
 * coalesced bars for narrow non-retained pending suggestions on dense lanes
 * (`pendingCount > VIRTUALIZE_MIN_CLIPS`). Endpoints, retained/focused items
 * (plus `±LANE_JUMP` keyboard neighbors), and suggestions at least
 * `MIN_PENDING_DOM_PX` wide stay full interactive `<PendingEditOverlay>`s.
 */
export function lodPendingPlan(opts: {
  entries: readonly LaneEntry[];
  pendingCount: number;
  zoomPxPerSec: number;
  retainEditIds: ReadonlySet<string>;
  focusedId: string | null;
}): LodPendingPlan {
  const { entries, pendingCount, zoomPxPerSec, retainEditIds, focusedId } =
    opts;
  if (
    pendingCount <= VIRTUALIZE_MIN_CLIPS ||
    zoomPxPerSec <= 0 ||
    entries.length === 0
  ) {
    return { entries, coalescedRuns: [] };
  }

  let firstPendingAt = -1;
  let lastPendingAt = -1;
  let focusedAt = -1;
  for (let at = 0; at < entries.length; at += 1) {
    const entry = entries[at]!;
    if (entry.kind === "pending") {
      if (firstPendingAt === -1) firstPendingAt = at;
      lastPendingAt = at;
      if (focusedId !== null && entry.edits[0]?.id === focusedId) {
        focusedAt = at;
      }
    } else if (focusedId !== null && entry.id === focusedId) {
      focusedAt = at;
    }
  }
  if (firstPendingAt === -1) {
    return { entries, coalescedRuns: [] };
  }

  const keptEntries: LaneEntry[] = [];
  const coalescedRuns: CoalescedPendingRun[] = [];
  const activeRuns = new Map<string, CoalescedPendingRun>();

  const flushVariant = (variant: string) => {
    const active = activeRuns.get(variant);
    if (active) {
      coalescedRuns.push(active);
      activeRuns.delete(variant);
    }
  };

  for (let at = 0; at < entries.length; at += 1) {
    const entry = entries[at]!;
    if (entry.kind === "clip") {
      keptEntries.push(entry);
      continue;
    }
    const edit = entry.edits[0];
    const span = edit?.timeline_spans[entry.span];
    if (!edit || !span) {
      keptEntries.push(entry);
      continue;
    }
    const variant = markerVariant(pendingKind(edit.type));
    const widthPx = pendingOverlayWidthPx(
      edit.type,
      (span.end - span.start) * zoomPxPerSec,
    );
    const keep =
      at === firstPendingAt ||
      at === lastPendingAt ||
      retainEditIds.has(edit.id) ||
      (focusedAt >= 0 && Math.abs(at - focusedAt) <= LANE_JUMP) ||
      widthPx >= MIN_PENDING_DOM_PX;
    if (keep) {
      flushVariant(variant);
      keptEntries.push(entry);
      continue;
    }
    const active = activeRuns.get(variant);
    if (
      active &&
      (span.start - active.endSec) * zoomPxPerSec <= MAX_PENDING_COALESCE_GAP_PX
    ) {
      active.endSec = Math.max(active.endSec, span.end);
      active.count += 1;
    } else {
      if (active) coalescedRuns.push(active);
      activeRuns.set(variant, {
        key: `lod-p-${entry.id}`,
        startSec: span.start,
        endSec: span.end,
        count: 1,
        variant,
      });
    }
  }

  for (const active of activeRuns.values()) {
    coalescedRuns.push(active);
  }

  if (coalescedRuns.length === 0) {
    return { entries, coalescedRuns: [] };
  }
  return { entries: keptEntries, coalescedRuns };
}
