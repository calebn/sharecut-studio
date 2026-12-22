import type { RoomRole } from "../system/roomViewModel";
import { nameKey, participantName } from "./participantName";
import type { RecordParticipant, RecordSnapshot } from "./types";

export function joinHere(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): {
  person: { name: string; colorIndex: number };
  given: string;
  role: RoomRole;
}[] {
  if (!snapshot) {
    return [];
  }
  return snapshot.participants.flatMap((participant, index) =>
    participant.removed ||
    !participant.connected ||
    participant.participant_id === me?.participant_id
      ? []
      : [
          {
            person: { name: participantName(participant), colorIndex: index },
            given: participant.display_name,
            role: participant.role,
          },
        ],
  );
}

const RESERVED_NAMES: ReadonlySet<string> = new Set(["host", "agent", "daw"]);

export function joinNameNote(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
  typed: string,
): string | null {
  const name = typed.trim();
  const key = nameKey(name);
  if (!snapshot || !key || RESERVED_NAMES.has(key)) {
    return null;
  }
  const others = snapshot.participants.filter(
    (participant) => participant.participant_id !== me?.participant_id,
  );
  const present = others.find(
    (participant) =>
      participant.connected &&
      !participant.removed &&
      nameKey(participant.display_name) === key,
  );
  if (!present) {
    return null;
  }
  let label = name;
  if (me && nameKey(me.display_name) === key) {
    label = participantName(me);
  } else {
    const taken = new Set(
      others.map((participant) => nameKey(participantName(participant))),
    );
    for (let number = 2; taken.has(nameKey(label)); number += 1) {
      label = `${name} (${number})`;
    }
  }
  return nameKey(label) === key
    ? null
    : `${present.display_name} is already here. You'll show as ${label}.`;
}

export function joinSheetRoom(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
  typed: string,
) {
  return {
    here: joinHere(snapshot, me),
    nameNote: joinNameNote(snapshot, me, typed),
  };
}
