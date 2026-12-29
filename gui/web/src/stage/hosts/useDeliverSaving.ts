import { useOfflineAttention } from "../../services/offlineQueue/offlineAttention";
import { useDeliverDraft } from "./deliverDraft";

const DELIVER_COMMANDS = new Set([
  "AddChapter",
  "UpdateChapter",
  "DeleteChapter",
  "UpdateSocialClip",
  "UpdateSocialClipDetails",
  "DeleteSocialClip",
]);

/** What Deliver's chapter and clip edits still have to reach the project. */
export function useDeliverSaving(projectPath: string | null) {
  const offline = useOfflineAttention(projectPath);
  const draft = useDeliverDraft(projectPath);
  const unsaved =
    draft.unsaved ||
    offline.conflicts.some(
      (c) =>
        c.kind === "refused" &&
        !c.dismissed &&
        DELIVER_COMMANDS.has(c.command.type) &&
        c.command.created_at >= draft.since &&
        c.command.created_at > draft.ackedAt,
    );
  return {
    draft,
    unsaved,
    /** Edits waiting for a connection. They are kept on this device. */
    waiting: offline.pending,
    /** The page may be ahead of the project, so it must not be read again yet. */
    settling:
      draft.pending > 0 ||
      unsaved ||
      (!offline.loaded && offline.status !== "unreadable") ||
      offline.pending > 0 ||
      offline.settling,
  };
}
