import { useEffect, useRef } from "react";
import type { RecordSessionSummary } from "../../record";
import type { ProjectView } from "../../types/project";
import { sessionClipSignature } from "./recordRemapModel";

/**
 * Any move of a shown session's clips (the card's own, Undo, Redo, another editor)
 * re-reads the cards; the first signature seen for a session set is only recorded.
 * The history head moves with every undo, redo and edit, so a rename that is
 * undone or redone (the name is not in the client project) re-reads the cards too.
 */
export function useRereadMovedSessions(
  sessions: readonly RecordSessionSummary[],
  clipTracks: NonNullable<ProjectView["clips"]>["tracks"] | undefined,
  historyHead: string | null,
  reread: () => void,
): void {
  const shownIds = sessions.map((s) => s.session_id).join(",");
  const signature = shownIds
    ? `${sessions.map((s) => `${s.session_id}:${sessionClipSignature(clipTracks, s.session_id)}`).join(",")}|${historyHead}`
    : null;
  const seen = useRef<{ ids: string; signature: string | null }>({
    ids: "",
    signature: null,
  });
  useEffect(() => {
    const prev = seen.current;
    seen.current = { ids: shownIds, signature };
    if (shownIds && prev.ids === shownIds && prev.signature !== signature) {
      reread();
    }
  }, [shownIds, signature, reread]);
}
