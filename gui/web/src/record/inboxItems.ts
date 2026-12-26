import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
} from "./types";

/** The items whose temporary copy is not yet due for deletion. */
export function liveItems(
  items: readonly InboxItem[] | undefined,
  now: number,
): InboxItem[] {
  return (items ?? []).filter((item) => Date.parse(item.delete_by) > now);
}

/** Every item on a session's people, the ones the host removed included. */
export function sessionInboxItems(session: RecordSessionSummary): InboxItem[] {
  return [...session.participants, ...(session.removed_people ?? [])].flatMap(
    (person) => person.inbox ?? [],
  );
}

/**
 * A recording this computer cannot open, from a person who owes nothing it
 * could be (a missing or not-recorded take): ShareCut cannot tell whether that audio is already in the episode.
 * Room tone is no take, so it is quiet only once theirs is saved.
 * ``person`` is null when nothing says whose it is.
 */
export function cannotTell(
  item: InboxItem,
  person: RecordSessionParticipant | null,
): boolean {
  if (
    person === null ||
    (item.reason !== "no_key" && item.reason !== "record_damaged")
  ) {
    return false;
  }
  if (item.kind === "room_tone") {
    return person.room_tone?.state === "saved";
  }
  const owed = [
    ...(person.missing_takes ?? []),
    ...(person.not_recorded_takes ?? []),
  ];
  const owes =
    item.take_index !== null
      ? owed.includes(item.take_index)
      : item.kind === null && owed.length > 0;
  return !owes;
}

/** The host has something to do about the item. */
export function asksAttention(
  item: InboxItem,
  person: RecordSessionParticipant | null,
): boolean {
  return item.state === "needs_attention" && !cannotTell(item, person);
}

/**
 * An item that lights the badge. Unmatched ones, and unreadable records that
 * name no session, can show in every episode, so they never do.
 */
export function countsForBadge(
  item: InboxItem,
  person: RecordSessionParticipant | null,
): boolean {
  const anywhere =
    item.reason === "unmatched" ||
    (item.reason === "record_damaged" && item.session_id === null);
  return asksAttention(item, person) && !anywhere;
}

/** The takes of this person that have a line about temporary storage. */
export function inboxTakes(
  person: RecordSessionParticipant,
  now: number,
): Set<number> {
  return new Set(
    liveItems(person.inbox, now).flatMap((item) =>
      item.take_index === null ? [] : [item.take_index],
    ),
  );
}
