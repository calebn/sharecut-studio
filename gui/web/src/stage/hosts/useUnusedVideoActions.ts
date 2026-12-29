import {
  addRecordVideo,
  deleteRecordVideo,
  revealRecordVideo,
  type VideoSegmentRef,
} from "../../api";
import { useDawStore } from "../../state/dawStore";
import { toastCopy } from "../../utils/toastCatalog";

type Args = {
  projectPath: string | null;
  /** The row an action is running for, as ``sessionId:participantId``. */
  busyKey: string | null;
  setBusyKey: (key: string | null) => void;
  refresh: () => void;
};

/** One person's camera video that the project does not use, as the card names it. */
export type HeldVideoTarget = {
  sessionId: string;
  participantId: string;
  name: string;
  segments: readonly VideoSegmentRef[];
};

/** The toast for an add that left video out, by the first reason that says what to do. */
function addFailedKey(reasons: readonly (string | null)[]) {
  if (reasons.includes("waiting_audio")) return "record.videoAddNeedsAudio";
  if (reasons.includes("segment_overlap")) return "record.videoAddOverlaps";
  return "record.videoAddIncomplete";
}

const why = (e: unknown) => (e instanceof Error ? e.message : "try again");

/** Add, delete and show for camera video the host holds. */
export function useUnusedVideoActions({
  projectPath,
  busyKey,
  setBusyKey,
  refresh,
}: Args) {
  const announceStatus = useDawStore((s) => s.announceStatus);
  const announceError = (message: string) =>
    announceStatus(message, { tone: "error" });

  const run = async (
    { sessionId, participantId }: HeldVideoTarget,
    action: (path: string) => Promise<void>,
  ) => {
    const key = `${sessionId}:${participantId}`;
    if (!projectPath || busyKey === key) {
      return;
    }
    setBusyKey(key);
    try {
      await action(projectPath);
    } finally {
      // Refresh after a failure too, since the list may have changed.
      refresh();
      setBusyKey(null);
    }
  };

  const addVideo = (target: HeldVideoTarget) =>
    run(target, async (path) => {
      const { sessionId, participantId, name, segments } = target;
      try {
        const done = await addRecordVideo(
          path,
          sessionId,
          participantId,
          segments,
        );
        const has = (result: string) =>
          done.segments.some((segment) => segment.result === result);
        const failed = done.segments.filter(
          (segment) => segment.result === "failed",
        );
        if (failed.length > 0) {
          const key = addFailedKey(failed.map((segment) => segment.reason));
          announceError(toastCopy(key, name));
        } else {
          announceStatus(
            toastCopy(
              has("waiting") ? "record.videoAddWaiting" : "record.videoAdded",
              name,
            ),
          );
        }
      } catch (e) {
        announceError(toastCopy("record.videoAddFailed", name, why(e)));
      }
    });

  const deleteVideo = (target: HeldVideoTarget) =>
    run(target, async (path) => {
      const { sessionId, participantId, name, segments } = target;
      try {
        const done = await deleteRecordVideo(
          path,
          sessionId,
          participantId,
          segments,
        );
        if (done.segments.every((segment) => segment.deleted)) {
          announceStatus(toastCopy("record.videoDeleted", name));
        } else {
          announceError(toastCopy("record.videoDeleteIncomplete", name));
        }
      } catch (e) {
        announceError(toastCopy("record.videoDeleteFailed", name, why(e)));
      }
    });

  const showVideo = async ({
    sessionId,
    participantId,
    name,
    segments,
  }: HeldVideoTarget) => {
    const [first] = segments;
    if (!projectPath || !first) {
      return;
    }
    try {
      await revealRecordVideo(projectPath, sessionId, participantId, first);
    } catch (e) {
      announceError(toastCopy("record.videoShowFailed", name, why(e)));
    }
  };

  return { addVideo, deleteVideo, showVideo };
}
