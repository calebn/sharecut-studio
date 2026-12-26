import { postHostRecordCommand, refuseRemovedAudio } from "../../api";
import { askConfirm, askConfirmWithOption } from "../../feedback/ask";
import { sendRecordHostCommand, useRecordHostStore } from "../../record";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { STOP_DETAIL, STOP_TITLE } from "../../system/RecordButton";
import { toastCopy } from "../../utils/toastCatalog";

export function confirmStopTake(onStop: () => void): void {
  void askConfirm({
    title: STOP_TITLE,
    message: STOP_DETAIL,
    keepLabel: "Keep recording",
    actionLabel: "Stop take",
    danger: true,
  }).then((stop) => {
    if (stop) {
      onStop();
    }
  });
}

export function confirmRemovePerson(id: string, name: string): void {
  const open = useDawStore.getState().projectPath;
  // Refusing audio is host-only, so a share page offers no checkbox.
  const path = open && !isShareProjectKey(open) ? open : null;
  void askConfirmWithOption({
    title: `Remove ${name} from the room?`,
    message: `They leave the room and can't rejoin with their link. What they recorded before this can still reach the project if they keep their page open${path ? "; ticking the box below stops their audio that this computer hasn't received yet" : ""}. Nothing they record after this will.`,
    keepLabel: "Keep in room",
    actionLabel: "Remove",
    danger: true,
    ...(path
      ? {
          option: {
            label: "Also stop adding recordings they already made",
            hint: "Audio still uploading or in temporary storage won't be added. Anything already in the episode, or already received from their page, stays. You can't undo this.",
          },
        }
      : {}),
  }).then((answer) => {
    if (!answer) {
      return;
    }
    if (answer.ticked && path) {
      void removeAndStopAdding(path, id, name);
    } else {
      void sendRecordHostCommand("RemoveParticipant", { participant_id: id });
    }
  });
}

/** Refuses only once the server says the removal happened. */
async function removeAndStopAdding(
  path: string,
  id: string,
  name: string,
): Promise<void> {
  const { announceStatus } = useDawStore.getState();
  let room: Awaited<ReturnType<typeof postHostRecordCommand>>;
  try {
    room = await postHostRecordCommand(path, "RemoveParticipant", {
      participant_id: id,
    });
  } catch {
    announceStatus(toastCopy("record.removeUnconfirmed", name), {
      tone: "error",
    });
    return;
  }
  if (useDawStore.getState().projectPath === path) {
    useRecordHostStore.getState().setSnapshot(room);
  }
  try {
    await refuseRemovedAudio(path, room.session_id, id);
  } catch {
    announceStatus(toastCopy("record.removedStillAdding", name), {
      tone: "error",
    });
    return;
  }
  useRecordHostStore.getState().bumpRecoveryRefresh();
  announceStatus(toastCopy("record.stopAddingAudioDone", name));
}
