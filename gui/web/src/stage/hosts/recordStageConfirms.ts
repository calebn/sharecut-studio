import { askConfirm } from "../../feedback/ask";
import { sendRecordHostCommand } from "../../record";
import { STOP_DETAIL, STOP_TITLE } from "../../system/RecordButton";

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
  void askConfirm({
    title: `Remove ${name} from the room?`,
    message:
      "They leave the room and can't rejoin with their link. Audio they recorded before this can still reach the project if they keep their page open. Nothing they record after this will.",
    keepLabel: "Keep in room",
    actionLabel: "Remove",
    danger: true,
  }).then((remove) => {
    if (remove) {
      void sendRecordHostCommand("RemoveParticipant", { participant_id: id });
    }
  });
}
