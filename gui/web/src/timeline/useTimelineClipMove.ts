import { useCallback, useMemo, useRef, useState } from "react";
import { runPointerCommand } from "../commands/pointer";
import { timesHead } from "../document/timesHead";
import {
  allClipsFromTracks,
  type ClipMoveGesture,
  type ClipMoveItem,
  type ClipMovePointerInfo,
  computeClipMoves,
  heldAtStart,
  type LaneMovePreview,
  laneMovePreviewsByTrack,
  moveSnapTicks,
  movesDifferFromClips,
  snapMoveDeltaSec,
  trackIdFromPoint,
} from "../edit/clipMove";
import { cancelClipPlacement, useClipPlacement } from "../edit/clipPlacement";
import { useDawStore } from "../state/dawStore";
import { selectedClipIdsOf } from "../state/selection";
import type { ClipRow, TrackView } from "../types/project";
import { EMPTY_CLIPS, EMPTY_OBJ } from "../utils/empty";
import { snapActive } from "./snapOverlay";

type UseTimelineClipMoveInputs = {
  projectTracks: readonly TrackView[] | undefined;
  projectClipTracks: Record<string, ClipRow[]> | undefined;
  zoomPxPerSec: number;
};

/** Clip body drag ownership, live move previews, and commit/cancel handling. */
export function useTimelineClipMove({
  projectTracks,
  projectClipTracks,
  zoomPxPerSec,
}: UseTimelineClipMoveInputs) {
  const placement = useClipPlacement();
  const [dragMovePlacements, setMovePlacements] = useState<
    ClipMoveItem[] | null
  >(null);
  const movePlacements =
    dragMovePlacements ??
    (placement.kind !== "idle" ? placement.placements : null);
  const allClips = useMemo(
    () =>
      projectClipTracks ? allClipsFromTracks(projectClipTracks) : EMPTY_CLIPS,
    [projectClipTracks],
  );
  const hasMovePlacements = Boolean(movePlacements?.length);
  const movePreviewIndex = useMemo(
    () =>
      hasMovePlacements && projectTracks
        ? {
            clipById: new Map(allClips.map((c) => [c.id, c])),
            trackIndex: new Map(projectTracks.map((t, i) => [t.id, i])),
          }
        : null,
    [hasMovePlacements, allClips, projectTracks],
  );
  const lanePreviewsByTrack: Readonly<Record<string, LaneMovePreview>> =
    useMemo(
      () =>
        projectTracks
          ? laneMovePreviewsByTrack({
              allClips,
              tracks: projectTracks,
              placements: movePlacements,
              clipById: movePreviewIndex?.clipById,
              trackIndex: movePreviewIndex?.trackIndex,
            })
          : EMPTY_OBJ,
      [projectTracks, allClips, movePlacements, movePreviewIndex],
    );
  const trackIds = useMemo(
    () => projectTracks?.map((t) => t.id) ?? [],
    [projectTracks],
  );
  const bodyOwnerRef = useRef<string | null>(null);
  const moveGestureRef = useRef<ClipMoveGesture | null>(null);

  const resolveMove = (
    anchorId: string,
    info: ClipMovePointerInfo,
    phase: "preview" | "commit",
  ): ClipMoveItem[] => {
    if (!moveGestureRef.current) {
      const selectedNow = selectedClipIdsOf(useDawStore.getState().selection);
      const movingIds = selectedNow.includes(anchorId)
        ? [...selectedNow]
        : [anchorId];
      moveGestureRef.current = {
        anchorId,
        movingIds,
        clips: allClips,
        trackIds,
        headId: timesHead(),
        clipById: new Map(allClips.map((c) => [c.id, c])),
        clipByIdClips: allClips,
      };
    }
    const snap = moveGestureRef.current;
    if (snap.anchorId !== anchorId) return [];
    if (!snap.clipById || snap.clipByIdClips !== snap.clips) {
      snap.clipById = new Map(snap.clips.map((c) => [c.id, c]));
      snap.clipByIdClips = snap.clips;
    }
    const anchor = snap.clipById.get(anchorId);
    if (!anchor) return [];
    // Commit to the ghost's lane, not a fresh hit-test: an update landing
    // under a still pointer must not change where the clip drops.
    const destTrackId =
      (phase === "commit" ? snap.destTrackId : undefined) ??
      trackIdFromPoint(info.clientX, info.clientY) ??
      anchor.track_id;
    snap.destTrackId = destTrackId;
    const isSnapActive = snapActive(
      useDawStore.getState().snapEnabled,
      info.altKey,
    );
    let ticks: readonly number[] = [];
    if (isSnapActive) {
      if (
        !snap.snapTicks ||
        snap.snapTicksClips !== snap.clips ||
        snap.snapTicksMovingIds !== snap.movingIds
      ) {
        snap.snapTicks = moveSnapTicks({
          clips: snap.clips,
          movingIds: new Set(snap.movingIds),
        });
        snap.snapTicksClips = snap.clips;
        snap.snapTicksMovingIds = snap.movingIds;
      }
      ticks = snap.snapTicks;
    }
    const deltaSec = snapMoveDeltaSec({
      anchorStart: anchor.timeline_start,
      anchorEnd: anchor.timeline_end,
      deltaSec: info.deltaSec,
      ticks,
      zoomPxPerSec,
      playheadSec: isSnapActive
        ? useDawStore.getState().playheadSec
        : undefined,
      extraTicks: isSnapActive ? info.extraTicks : undefined,
    });
    return computeClipMoves({
      clips: snap.clips,
      trackIds: snap.trackIds,
      movingIds: snap.movingIds,
      anchorId,
      destTrackId,
      deltaSec,
      clipById: snap.clipById,
    });
  };

  const endMoveGesture = () => {
    moveGestureRef.current = null;
    setMovePlacements(null);
  };

  const isBodyFree = useCallback(() => bodyOwnerRef.current === null, []);

  const startBody = (clipId: string, rangeActive: boolean): boolean => {
    if (bodyOwnerRef.current !== null || rangeActive) return false;
    cancelClipPlacement();
    bodyOwnerRef.current = clipId;
    return true;
  };

  const endBody = (clipId: string) => {
    if (bodyOwnerRef.current === clipId) bodyOwnerRef.current = null;
  };

  const previewMove = (clipId: string, info: ClipMovePointerInfo): boolean => {
    if (bodyOwnerRef.current !== clipId) return false;
    const moves = resolveMove(clipId, info, "preview");
    setMovePlacements(moves);
    return heldAtStart(moveGestureRef.current, moves, info.deltaSec);
  };

  const commitMove = (clipId: string, info: ClipMovePointerInfo): void => {
    if (moveGestureRef.current && moveGestureRef.current.anchorId !== clipId)
      return;
    const moves = resolveMove(clipId, info, "commit");
    const seen = moveGestureRef.current;
    endMoveGesture();
    // Against the drag's own view: an edit that landed meanwhile is no drag.
    if (!seen || !movesDifferFromClips(seen.clips, moves, zoomPxPerSec)) {
      return;
    }
    runPointerCommand("edit.moveClips", {
      clips: moves,
      timesHeadId: seen.headId,
    });
  };

  const cancelMove = (clipId: string) => {
    if (moveGestureRef.current?.anchorId === clipId) endMoveGesture();
  };

  return {
    moving: movePlacements != null,
    lanePreviewsByTrack,
    isBodyFree,
    startBody,
    endBody,
    previewMove,
    commitMove,
    cancelMove,
  };
}
