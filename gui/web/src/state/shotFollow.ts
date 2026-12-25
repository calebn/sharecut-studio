import type { Selection } from "../types/project";
import { firstReviewId } from "../utils/programReview";
import { inspectKeyOf } from "./selection";
import { selectionPatch } from "./selectionSlice";
import type { DawStore } from "./types";

type ShotFollowState = Pick<
  DawStore,
  | "project"
  | "selection"
  | "inspectorKey"
  | "pendingRefineGate"
  | "programSession"
  | "playheadSec"
>;

/**
 * The shot now in the place of *id*, by the middle of its old span. None after
 * an edit that changed the episode's length: the same time may be another moment.
 */
function replacementOf(
  id: string,
  before: DawStore["project"],
  next: DawStore["project"],
): string | null {
  const old = before?.video?.shots.find((shot) => shot.id === id);
  if (!old || before?.timeline_duration_sec !== next?.timeline_duration_sec) {
    return null;
  }
  const middle = (old.start + old.end) / 2;
  return (
    next?.video?.shots.find((shot) => shot.start <= middle && middle < shot.end)
      ?.id ?? null
  );
}

/** The patch that keeps the selected shot or overlay, and the review, on what *next* holds. */
export function shotFollowPatch(
  state: ShotFollowState,
  next: DawStore["project"],
): Partial<DawStore> {
  const { selection: held } = state;
  if (
    held?.kind === "overlay" &&
    !next?.video?.overlays.some(({ id }) => id === held.id)
  ) {
    return {
      ...reviewFollowPatch(state, next),
      ...selectionPatch(
        held,
        null,
        state.inspectorKey,
        state.pendingRefineGate,
        null,
      ),
    };
  }
  return reviewFollowPatch(state, next);
}

function reviewFollowPatch(
  state: ShotFollowState,
  next: DawStore["project"],
): Partial<DawStore> {
  const shots = next?.video?.shots ?? [];
  const exists = (id: string) => shots.some((shot) => shot.id === id);
  const review = state.programSession?.reviewShotId ?? null;
  const reviewGone = review !== null && !exists(review);
  const { selection } = state;
  const selectionGone = selection?.kind === "shot" && !exists(selection.id);
  if (!reviewGone && !selectionGone) return {};
  const inspecting =
    selection?.kind === "shot" &&
    state.inspectorKey === inspectKeyOf(selection);
  const moved =
    reviewGone && next?.video
      ? firstReviewId(next.video, state.playheadSec)
      : selectionGone && inspecting
        ? replacementOf(selection.id, state.project, next)
        : null;
  const followed: Selection =
    moved === null
      ? selectionGone
        ? null
        : selection
      : { kind: "shot", id: moved };
  const patch: Partial<DawStore> =
    followed === selection
      ? {}
      : selectionPatch(
          selection,
          followed,
          inspecting ? inspectKeyOf(followed) : state.inspectorKey,
          state.pendingRefineGate,
          null,
        );
  if (reviewGone && state.programSession) {
    patch.programSession = { ...state.programSession, reviewShotId: moved };
  } else if (
    selectionGone &&
    state.programSession?.timelineShotId === selection.id
  ) {
    patch.programSession = { ...state.programSession, timelineShotId: moved };
  }
  return patch;
}
