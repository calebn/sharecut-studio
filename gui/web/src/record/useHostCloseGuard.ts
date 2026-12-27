import { useDesktopCloseGuard } from "../desktop/useDesktopCloseGuard";
import { recordRoomStatus, useRecordHostStore } from "./hostStore";
import type { RecordSnapshot } from "./types";
import { useAskBeforeUnload } from "./useAskBeforeUnload";

/**
 * Asks before the page or the app closes on a take, or on camera video that only
 * this page's memory has, also after Stop and once the room has ended (#6042).
 */
export function useHostCloseGuard({
  recordingLocally,
  finalizing,
  snapshot,
}: {
  readonly recordingLocally: boolean;
  readonly finalizing: boolean;
  readonly snapshot: RecordSnapshot | null;
}): void {
  const startPending = useRecordHostStore((s) => s.startPending);
  const unsavedVideo = useRecordHostStore((s) => s.unsavedHostVideo.size > 0);
  const roomGone = useRecordHostStore(
    (s) => recordRoomStatus(s) === "none" || s.endedSessionId !== null,
  );
  useAskBeforeUnload(unsavedVideo);
  useDesktopCloseGuard(
    startPending ||
      recordingLocally ||
      finalizing ||
      unsavedVideo ||
      snapshot?.state === "recording" ||
      snapshot?.state === "paused",
    "host",
    // No room to see may be one that still loads.
    snapshot !== null || roomGone,
  );
}
