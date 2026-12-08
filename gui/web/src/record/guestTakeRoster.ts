import type { RecordParticipant, RecordSnapshot } from "./types";

/** Whether this guest is on the current take's roster, as far as it is known. */
export function tookPart(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): boolean {
  if (!snapshot || me?.consented !== true) {
    return false;
  }
  const roster =
    snapshot.takes?.find((take) => take.take_index === snapshot.take_index)
      ?.consented_participant_ids ?? [];
  return roster.length === 0 || roster.includes(me.participant_id);
}

/** Whether the server's roster puts this guest in any take so far, so it survives a reload. */
export function onTakeRoster(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): boolean {
  if (!snapshot || !me) {
    return false;
  }
  return (snapshot.takes ?? []).some(
    (take) =>
      take.take_index <= snapshot.take_index &&
      take.consented_participant_ids.includes(me.participant_id),
  );
}

export function tookAnyTake(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): boolean {
  return me?.consented === true && onTakeRoster(snapshot, me);
}
