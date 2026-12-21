/**
 * A key more than one row binds with compatible modifiers. The listener runs
 * the matches in `order` and stops at the first whose when-clause passes, so
 * the order is the rule, declared here and locked by `sharedKeys.test.ts`: a
 * new row on one of these keys, or a new shared key, fails that test until it
 * is placed.
 */
export type SharedKeyOrder = {
  /** The key as the rows write it, with `Mod+` or `Alt+` when they need one. */
  key: string;
  /** Command ids, first to try first. */
  order: readonly string[];
  /** Why this order, in one sentence. */
  why: string;
};

export const SHARED_KEY_ORDER: readonly SharedKeyOrder[] = [
  {
    key: "Escape",
    order: [
      "history.returnToNow",
      "video.endLivePin",
      "video.endReview",
      "edit.clearSelection",
      "presence.unfollow",
      "feedback.dismiss",
    ],
    why: "the innermost thing ends first (design-system element 14): viewing an earlier point returns to now, then a live camera switch ends, then camera review ends, then the Inspector, then the selection, then Follow, then the newest message; each row's when-clause fails when its thing is not there, so Esc moves on to the next",
  },
  {
    key: "ArrowLeft",
    order: [
      "edit.setClipFade",
      "edit.trimClipEdge",
      "video.reviewPrev",
      "navigation.nudgePlayheadBack",
    ],
    why: "a focused clip handle takes the arrow before camera review does, and review before the playhead nudge",
  },
  {
    key: "ArrowRight",
    order: [
      "edit.setClipFade",
      "edit.trimClipEdge",
      "video.reviewNext",
      "navigation.nudgePlayheadForward",
    ],
    why: "a focused clip handle takes the arrow before camera review does, and review before the playhead nudge",
  },
  {
    key: "ArrowUp",
    order: ["timeline.focusLaneAbove", "track.moveUp"],
    why: "a focused clip or suggestion moves to the lane above before an Inspector track is moved up",
  },
  {
    key: "ArrowDown",
    order: ["timeline.focusLaneBelow", "track.moveDown"],
    why: "a focused clip or suggestion moves to the lane below before an Inspector track is moved down",
  },
  {
    key: "Backspace",
    order: ["track.remove", "edit.delete"],
    why: "the inspector track is removed before a clip is deleted",
  },
  {
    key: "Delete",
    order: ["track.remove", "edit.delete"],
    why: "the inspector track is removed before a clip is deleted",
  },
  {
    key: "M",
    order: ["room.mute", "edit.mute"],
    why: "while a room is open M mutes your mic; its when-clause fails otherwise and M mutes on the timeline",
  },
  {
    key: "R",
    order: ["room.take", "room.stop"],
    why: "with no take open R starts one; with a take open the first row's when-clause fails and holding R stops it",
  },
  {
    key: "A",
    order: ["edit.hearBefore", "transport.hearOriginal"],
    why: "with a suggestion selected A hears it as it is now; with none the first row's when-clause fails and holding A plays the original",
  },
  {
    key: "C",
    order: ["record.marker", "comment.draftAt"],
    why: "while the Record stage is active C drops a marker; its when-clause fails otherwise and C comments",
  },
];
