import { isShareProjectKey, type rangeEditMode } from "../../../shareMode";
import type { ScriptGuest } from "../../../system/ScriptPane";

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
  return guestMode === "comment" ? "commenter" : "viewer";
}
