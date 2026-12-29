import type { Dispatch, SetStateAction } from "react";
import { refuseRemovedAudio, revokeRecordRecoveryLink } from "../../api";
import {
  type RecordSessionSummary,
  recoveryName,
  useRecordHostStore,
} from "../../record";
import { useDawStore } from "../../state/dawStore";
import { toastCopy } from "../../utils/toastCatalog";
import { useUnusedVideoActions } from "./useUnusedVideoActions";

type Args = {
  projectPath: string | null;
  /** The row an action is running for, as ``sessionId:participantId``. */
  busyKey: string | null;
  setBusyKey: (key: string | null) => void;
  setManualCopies: Dispatch<SetStateAction<Record<string, string>>>;
  refresh: () => void;
};

/** The actions on one person's row: its recovery link, late audio and unused camera video. */
export function useRecoveryRowActions({
  projectPath,
  busyKey,
  setBusyKey,
  setManualCopies,
  refresh,
}: Args) {
  const video = useUnusedVideoActions({
    projectPath,
    busyKey,
    setBusyKey,
    refresh,
  });
  const announceStatus = useDawStore((s) => s.announceStatus);
  const announceError = (message: string) =>
    announceStatus(message, { tone: "error" });

  const revokeRecoveryLink = async (
    session: RecordSessionSummary,
    participantId: string,
  ) => {
    const person = session.participants.find(
      (p) => p.participant_id === participantId,
    );
    const key = `${session.session_id}:${participantId}`;
    if (!person || !projectPath || busyKey === key) {
      return;
    }
    const name = recoveryName(person);
    setBusyKey(key);
    try {
      await revokeRecordRecoveryLink(
        projectPath,
        session.session_id,
        participantId,
      );
      setManualCopies((current) => {
        if (!(key in current)) return current;
        const next = { ...current };
        delete next[key];
        return next;
      });
      refresh();
      announceStatus(toastCopy("record.recoveryLinkRevoked", name));
    } catch (e) {
      announceError(
        toastCopy(
          "record.recoveryLinkRevokeFailed",
          name,
          e instanceof Error ? e.message : "try again",
        ),
      );
    } finally {
      setBusyKey(null);
    }
  };

  const stopAddingAudio = async (
    sessionId: string,
    participantId: string,
    name: string,
  ) => {
    const key = `${sessionId}:${participantId}`;
    if (!projectPath || busyKey === key) {
      return;
    }
    setBusyKey(key);
    // Before the request: a read that lands first must not drop the card.
    useRecordHostStore.getState().keepStoppedSession(sessionId);
    try {
      await refuseRemovedAudio(projectPath, sessionId, participantId);
      refresh();
      useRecordHostStore.getState().bumpRecoveryRefresh();
      // The row shows the sentence and takes focus, so no toast repeats it.
      announceStatus(toastCopy("record.stopAddingAudioDone", name), {
        toast: false,
      });
    } catch {
      announceError(toastCopy("record.stopAddingAudioFailed", name));
    } finally {
      setBusyKey(null);
    }
  };

  return {
    revokeRecoveryLink,
    stopAddingAudio,
    videoActions: {
      onAddVideo: video.addVideo,
      onDeleteVideo: video.deleteVideo,
      onShowVideo: video.showVideo,
    },
  };
}
