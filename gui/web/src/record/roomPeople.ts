import type { RoomSaving } from "../system/roomTileModel";
import type { RoomPerson } from "../system/roomViewModel";
import type { RecordParticipant, RecordSnapshot } from "./types";

export const HOST_PARTICIPANT_ID = "p_host";

type RoomPeopleOptions = {
  /** The viewer's own participant id; null when the viewer is nobody in the room yet. */
  youId: string | null;
  youLevel?: number;
  youSpeaking?: boolean;
  dropped?: boolean;
  clipped?: number;
  saving?: Record<string, RoomSaving | null | undefined>;
  /** Other people's levels, 0 to 1, from the mix-minus analysers. */
  peerLevels?: Record<string, number>;
  /** Other people's clip counts in the take, from their uploaded segments. */
  peerClipped?: Record<string, number>;
  seesHeadphones?: boolean;
};

const SPEAKING_FRACTION = 0.2;

function presenceOf(person: RecordParticipant, you: boolean) {
  if (you) {
    return "live" as const;
  }
  if (
    person.connected &&
    person.role !== "producer" &&
    person.consented !== true &&
    person.storage_blocked === true
  ) {
    return "cantRecord" as const;
  }
  if (person.consented === false) {
    return "declined" as const;
  }
  if (!person.connected) {
    return "left" as const;
  }
  if (person.consented === null && person.role !== "producer") {
    return "joining" as const;
  }
  return "live" as const;
}

export function roomPeople(
  snapshot: RecordSnapshot | null,
  options: RoomPeopleOptions,
): RoomPerson[] {
  if (!snapshot) {
    return [];
  }
  const { youId } = options;
  const people: RoomPerson[] = [];
  snapshot.participants.forEach((participant, index) => {
    if (participant.removed) {
      return;
    }
    const you = participant.participant_id === youId;
    const entry: RoomPerson = {
      id: participant.participant_id,
      role: participant.role,
      person: { name: participant.display_name, colorIndex: index },
      presence: presenceOf(participant, you),
      muted: participant.muted,
      saving: options.saving?.[participant.participant_id] ?? null,
    };
    if (
      entry.presence === "live" &&
      (you || options.seesHeadphones) &&
      participant.role === "guest" &&
      participant.consented === true &&
      !participant.headphones_ack
    ) {
      entry.notWearingHeadphones = true;
    }
    if (you) {
      entry.you = true;
      entry.level = options.youLevel;
      entry.speaking = options.youSpeaking;
      entry.connection = options.dropped ? "lost" : "good";
      entry.clipped = options.clipped;
    } else {
      const level = options.peerLevels?.[participant.participant_id];
      if (level !== undefined && entry.presence === "live") {
        entry.level = level;
        entry.speaking = level > SPEAKING_FRACTION && !participant.muted;
      }
      if (
        entry.presence === "live" &&
        participant.reconnecting_since_wall_ms != null
      ) {
        entry.connection = "lost";
      }
      const clipped = options.peerClipped?.[participant.participant_id];
      if (clipped) {
        entry.clipped = clipped;
      }
    }
    people.push(entry);
  });
  return people;
}
