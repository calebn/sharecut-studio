import { isShareProjectKey, type rangeEditMode } from "../../../shareMode";
import { isSharingPausedKey } from "../../../utils/pausedShares";

export type ScriptGuest =
  "viewer" | "commenter" | "suggester" | "publishedCommenter";

export const GUEST_SCRIPT_LABEL: Record<ScriptGuest, string> = {
  viewer: "Read only",
  commenter: "Read only · you can comment",
  suggester: "You can comment and suggest edits",
  publishedCommenter: "Published copy · you can comment",
};

export function isScriptReadOnlyGuest(guest: ScriptGuest | undefined): boolean {
  return guest === "viewer";
}

/**
 * The header label for a guest's Script, from what the link may do. One
 * helper for the Edit stage and the Review stage, so both say the same.
 * An editor link gets no label: its cuts apply, so neither "read only" nor
 * "suggest" would be true. A Commenter on a published copy is told so.
 */
export function scriptGuestOf(
  projectPath: string,
  guestMode: string | null,
  mode: ReturnType<typeof rangeEditMode>,
  frozenReview: boolean,
): ScriptGuest | undefined {
  if (!isShareProjectKey(projectPath) && guestMode === null) return undefined;
  if (guestMode === "view") return "viewer";
  if (mode === "edit") return undefined;
  if (mode === "suggest") return "suggester";
  if (frozenReview) return "publishedCommenter";
  // An Editor's link may still comment while the host has paused updates.
  const heldEditor = guestMode === "edit" && isSharingPausedKey(projectPath);
  return guestMode === "comment" || heldEditor ? "commenter" : "viewer";
}
