import { participantName } from "./participantName";
import type { RecordParticipant, RecordSnapshot } from "./types";

export const HOST_PARTICIPANT_ID = "p_host";

export type ParticipantPresence =
  "cantRecord" | "declined" | "left" | "joining" | "notInTake" | "live";

export function presenceOf(
  person: RecordParticipant,
  you: boolean,
  takeOpen = false,
): ParticipantPresence {
  if (you) {
    return "live";
  }
  if (
    person.connected &&
    person.role !== "producer" &&
    person.consented !== true &&
    person.storage_blocked === true
  ) {
    return "cantRecord";
  }
  if (person.consented === false) {
    return "declined";
  }
  if (!person.connected) {
    return "left";
  }
  if (person.consented === null && person.role !== "producer") {
    return takeOpen ? "notInTake" : "joining";
  }
  return "live";
}

export function connectedPendingFinishNames(
  snapshot: RecordSnapshot,
): string[] {
  return snapshot.participants
    .filter(
      (person) =>
        !person.removed &&
        person.role === "guest" &&
        person.connected &&
        person.recovery_pending === true,
    )
    .map((person) => participantName(person));
}
