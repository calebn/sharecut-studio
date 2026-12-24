import type { RoomSaving } from "../system/roomTileModel";
import type { RoomPerson } from "../system/roomViewModel";
import { participantName, participantNumber } from "./participantName";
import { HOST_PARTICIPANT_ID, presenceOf } from "./participantPresence";
import { tookPartInAnyTake } from "./takePart";
import type { RecordSnapshot } from "./types";

export { HOST_PARTICIPANT_ID };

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
  /** The host only: guests whose link is out of date (its keys are for another copy of the room), so they can't hear it. */
  peerStaleLinks?: readonly string[];
  seesHeadphones?: boolean;
};

const SPEAKING_FRACTION = 0.2;

/** Who of `ids` is in the room, by name, whether or not their tile is live. */
export function staleLinkNames(
  people: readonly RoomPerson[],
  ids: readonly string[],
): string[] {
  return people
    .filter(
      (person) =>
        !person.you && person.id !== undefined && ids.includes(person.id),
    )
    .map((person) => person.person.name);
}

export function roomPeople(
  snapshot: RecordSnapshot | null,
  options: RoomPeopleOptions,
): RoomPerson[] {
  if (!snapshot) {
    return [];
  }
  const { youId } = options;
  const takeOpen =
    snapshot.state === "recording" || snapshot.state === "paused";
  const people: RoomPerson[] = [];
  snapshot.participants.forEach((participant, index) => {
    if (participant.removed) {
      return;
    }
    const you = participant.participant_id === youId;
    const entry: RoomPerson = {
      id: participant.participant_id,
      role: participant.role,
      person: {
        name: participantName(participant),
        number: participantNumber(participant),
        colorIndex: index,
      },
      presence: presenceOf(participant, you, takeOpen),
      leavesNoTile:
        !you &&
        participant.role === "guest" &&
        !participant.connected &&
        !tookPartInAnyTake(snapshot, participant.participant_id),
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
      if (
        entry.presence === "live" &&
        options.peerStaleLinks?.includes(participant.participant_id)
      ) {
        entry.staleLink = true;
      }
    }
    people.push(entry);
  });
  return people;
}
