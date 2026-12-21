import type { Selection } from "../types/project";
import { firstReviewId } from "../utils/programReview";
import { selectionPatch } from "./selectionSlice";
import type { DawStore } from "./types";

type ShotFollowState = Pick<
  DawStore,
  | "selection"
  | "inspectorKey"
  | "pendingRefineGate"
  | "programSession"
  | "playheadSec"
>;

export function shotFollowPatch(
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
  const moved =
    reviewGone && next?.video
      ? firstReviewId(next.video, state.playheadSec)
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
          state.inspectorKey,
          state.pendingRefineGate,
          null,
        );
  if (reviewGone && state.programSession) {
    patch.programSession = { ...state.programSession, reviewShotId: moved };
  }
  return patch;
}
