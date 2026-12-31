import type { LaneMovePreview } from "../edit/clipMove";
import type { ClipRow, PendingEditView, Selection } from "../types/project";
import { clipIndex } from "../utils/clipIndex";
import { EMPTY_ARR } from "../utils/empty";

export type TrackSelectionSlice = {
  selection: Selection;
  selectedClipIds: readonly string[];
};

const NULL_SLICE: TrackSelectionSlice = {
  selection: null,
  selectedClipIds: EMPTY_ARR,
};

function trackSelectionEqual(
  a: TrackSelectionSlice,
  b: TrackSelectionSlice,
): boolean {
  if (a === b) return true;
  if (a.selection !== b.selection) return false;
  if (a.selectedClipIds === b.selectedClipIds) return true;
  if (a.selectedClipIds.length !== b.selectedClipIds.length) return false;
  for (let i = 0; i < a.selectedClipIds.length; i += 1) {
    if (a.selectedClipIds[i] !== b.selectedClipIds[i]) return false;
  }
  return true;
}

function trackHasClipId(
  byId: ReadonlyMap<string, ClipRow> | null,
  ghosts: readonly LaneMovePreview["ghosts"][number][] | undefined,
  id: string,
): boolean {
  if (byId?.has(id)) return true;
  if (!ghosts) return false;
  for (let i = 0; i < ghosts.length; i += 1) {
    if (ghosts[i]!.clip.id === id) return true;
  }
  return false;
}

/**
 * Scope timeline `selection` and `selectedClipIds` per track so selections on
 * Script words, markers, or a single track leave untouched `TrackLane` instances
 * with reference-stable props (`NULL_SLICE` or reused `TrackSelectionSlice`).
 */
export function sliceSelectionByTrack(
  trackIds: readonly string[],
  clipsByTrack: Readonly<Record<string, readonly ClipRow[]>>,
  selection: Selection,
  selectedClipIds: readonly string[],
  prev?: Readonly<Record<string, TrackSelectionSlice>>,
  lanePreviewsByTrack?: Readonly<Record<string, LaneMovePreview>>,
  pendingEditSlices?: Readonly<Record<string, readonly PendingEditView[]>>,
): Readonly<Record<string, TrackSelectionSlice>> {
  const out: Record<string, TrackSelectionSlice> = {};
  const reuse = (trackId: string, candidate: TrackSelectionSlice) => {
    const prior = prev?.[trackId];
    return prior && trackSelectionEqual(prior, candidate) ? prior : candidate;
  };

  if (selection == null) {
    for (const trackId of trackIds) {
      out[trackId] = NULL_SLICE;
    }
    return out;
  }

  switch (selection.kind) {
    case "pending": {
      const targetTrack = selection.trackId;
      for (const trackId of trackIds) {
        const matches = pendingEditSlices
          ? Boolean(
              pendingEditSlices[trackId]?.some((e) => e.id === selection.id),
            )
          : !targetTrack || targetTrack === trackId;
        const candidate = matches
          ? { selection, selectedClipIds: EMPTY_ARR }
          : NULL_SLICE;
        out[trackId] = reuse(trackId, candidate);
      }
      return out;
    }
    case "seam":
    case "appliedMute": {
      const targetTrack = selection.trackId;
      for (const trackId of trackIds) {
        const candidate =
          !targetTrack || targetTrack === trackId
            ? { selection, selectedClipIds: EMPTY_ARR }
            : NULL_SLICE;
        out[trackId] = reuse(trackId, candidate);
      }
      return out;
    }
    case "range": {
      const targeted = new Set(selection.target.track_ids);
      for (const trackId of trackIds) {
        const candidate = targeted.has(trackId)
          ? { selection, selectedClipIds: EMPTY_ARR }
          : NULL_SLICE;
        out[trackId] = reuse(trackId, candidate);
      }
      return out;
    }
    case "clip": {
      for (const trackId of trackIds) {
        const laneClips = clipsByTrack[trackId];
        const ghosts = lanePreviewsByTrack?.[trackId]?.ghosts;
        if (
          (!laneClips || laneClips.length === 0) &&
          (!ghosts || ghosts.length === 0)
        ) {
          out[trackId] = NULL_SLICE;
          continue;
        }
        const byId =
          laneClips && laneClips.length > 0 ? clipIndex(laneClips).byId : null;
        const matching: string[] = [];
        for (let i = 0; i < selectedClipIds.length; i += 1) {
          const id = selectedClipIds[i]!;
          if (trackHasClipId(byId, ghosts, id)) matching.push(id);
        }
        const hasPrimary = trackHasClipId(byId, ghosts, selection.id);
        if (!hasPrimary && matching.length === 0) {
          out[trackId] = NULL_SLICE;
          continue;
        }
        const candidate: TrackSelectionSlice = {
          selection: hasPrimary ? selection : null,
          selectedClipIds:
            matching.length === 0
              ? EMPTY_ARR
              : matching.length === selectedClipIds.length
                ? selectedClipIds
                : matching,
        };
        out[trackId] = reuse(trackId, candidate);
      }
      return out;
    }
    default: {
      for (const trackId of trackIds) {
        out[trackId] = NULL_SLICE;
      }
      return out;
    }
  }
}
