import { useDawStore } from "../state/dawStore";
import { ROOM_TONE_ASKED_TOAST } from "./roomToneAsk";

export function announceRoomToneAsks(asks: readonly unknown[] | undefined) {
  if (asks && asks.length > 0) {
    useDawStore.getState().announceStatus(ROOM_TONE_ASKED_TOAST);
  }
}
