// The lines the host reads about each recording in temporary storage.

import { clockText } from "../system/roomPhase";
import { asksAttention, cannotTell, liveItems } from "./inboxItems";
import { canOfferLink, recoveryName } from "./recoveryModel";
import { removedName, removedPersonLabel } from "./sessionVideo";
import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
} from "./types";

export { countsForBadge } from "./inboxItems";

export type InboxLine = {
  key: string;
  attention: boolean;
  /** The sentences before the date. */
  text: string;
  next: string | null;
  /** The next step is the row's Copy recovery link. */
  usesLink: boolean;
  deleteBy: string;
  /** Several temporary copies are told as one line. */
  plural: boolean;
};

/** The removed person a row is about, when the host can refuse their audio or has. */
export type RefusableRow = {
  sessionId: string;
  participantId: string;
  name: string;
  audio: "can_refuse" | "refused";
};

export type GroupRow = {
  key: string;
  title: string;
  lines: InboxLine[];
  removed?: RefusableRow;
};

export const GROUP_HEADING = "Recordings in temporary storage";
/** The group when nothing is stored: only people the host accepts no more from. */
export const REMOVED_GUESTS_HEADING = "Removed guests";

/** "Sat 9 Jan, 14:05" in the host's time zone. */
export function inboxDate(iso: string, timeZone?: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone,
  }).format(new Date(iso));
}

/** The words before a line's deletion date. */
export function deletedByLead(line: InboxLine): string {
  return line.plural
    ? "Temporary copies deleted by"
    : "Temporary copy deleted by";
}

type Removed = NonNullable<RecordSessionSummary["removed_people"]>[number];

type Who = {
  /** Null when nothing says whose the recording is. */
  name: string | null;
  isHost: boolean;
  linkOffered: boolean;
  person: RecordSessionParticipant | null;
  removed: boolean;
};

const UNKNOWN: Who = {
  name: null,
  isHost: false,
  linkOffered: false,
  person: null,
  removed: false,
};

function whoIs(person: RecordSessionParticipant, linkOffered: boolean): Who {
  return {
    name: recoveryName(person),
    isHost: person.role !== "guest",
    linkOffered,
    person,
    removed: false,
  };
}

/** Reasons whose sentence says "A recording", so two of them never share a line. */
const UNJOINED = new Set<InboxItem["reason"]>([
  "unknown_session",
  "unverified",
  "unmatched",
  "unchecked",
]);

const LINK_REASONS = new Set<InboxItem["reason"]>([
  "land_failed",
  "no_key",
  "record_damaged",
  "upload_refused",
  "recovered",
  "other",
]);

const COPY_REASONS = new Set<InboxItem["reason"]>([
  "landed_different",
  "unknown_session",
  "unverified",
  "unmatched",
  "past_removal",
]);

function listed(numbers: readonly number[]): string {
  const head = numbers.slice(0, -1).join(", ");
  return head ? `${head} and ${numbers.at(-1)}` : String(numbers[0]);
}

/** The distinct takes the items are of, in order. */
function takesOf(items: readonly InboxItem[]): number[] {
  return [...new Set(items.flatMap((item) => item.take_index ?? []))].sort(
    (a, b) => a - b,
  );
}

function sentence(items: readonly InboxItem[], who: Who): string {
  const [{ reason, kind }] = items as [InboxItem];
  const takes = takesOf(items);
  const many = takes.length > 1;
  const what =
    kind === "room_tone"
      ? "Room tone"
      : takes.length > 0
        ? `${many ? "Takes" : "Take"} ${listed(takes.map((take) => take + 1))}`
        : "A recording";
  const is = many ? "are" : "is";
  const it = many ? "they" : "it";
  const It = many ? "They" : "It";
  const stored = `${what} ${is} in temporary storage`;
  const wasnt = many ? "weren't" : "wasn't";
  if (cannotTell(items[0] as InboxItem, who.person)) {
    return `${kind === "room_tone" ? "Room tone" : "A recording"} is in temporary storage, but this computer can't open it, so ShareCut can't tell if it's already in this episode.`;
  }
  switch (reason) {
    case "queued":
      return `${stored}, waiting to be added.`;
    case "take_open":
      return `${stored}. ${It} ${wasnt} added because a take was recording at the last check.`;
    case "unchecked":
      return "A recording is in temporary storage. ShareCut couldn't check it because a take was recording.";
    case "first_take":
      // A removed person may have no take that will ever be added.
      return who.removed
        ? `Room tone is in temporary storage. It's added only if a take of ${who.name}'s is added.`
        : "Room tone is in temporary storage. It can be added once a take from this session has arrived.";
    case "room_tone_exists":
      return "Room tone is in temporary storage. It wasn't added because this track already has room tone.";
    case "refetch":
      return `${stored}. ${It} didn't download correctly, so ${it} ${many ? "haven't" : "hasn't"} been added.`;
    case "disk_full":
      return `${stored}. This computer doesn't have enough free space for ${many ? "them" : "it"}.`;
    case "land_failed":
      return `${what} arrived but couldn't be placed on the timeline.`;
    case "landed_different":
      return kind === "room_tone"
        ? `${stored}. It wasn't added because this episode has different room tone for ${who.name ?? "this person"}.`
        : `${stored}. ${It} ${wasnt} added because this episode has different audio for the same ${many ? "takes" : "take"}.`;
    case "past_removal":
      return `${stored}. ${It} ${wasnt} added because with ${many ? "them the takes" : "it the take"} would run past what ${who.name ?? "this person"} had recorded when you removed them.`;
    case "no_key":
    case "record_damaged":
      return `${stored}, but this computer can't open ${many ? "them" : "it"}.`;
    case "upload_refused":
      return `${stored}, but ${it} couldn't be saved to this episode.`;
    case "unknown_session":
      return "A recording is in temporary storage, but its take isn't in this session.";
    case "recovered":
      return `${stored}. ShareCut can't confirm ${who.name ?? "the sender"} agreed to ${many ? "these recordings" : "this recording"}, so ${it} ${wasnt} added.`;
    case "unverified":
      return "A recording is in temporary storage. ShareCut can't confirm who sent it, so it wasn't added.";
    case "unmatched":
      return "A recording is in temporary storage, but ShareCut can't tell whose it is. It may belong to another episode.";
    case "other":
      return `${stored}, but ${it} couldn't be added.`;
  }
}

function nextStep(
  items: readonly InboxItem[],
  who: Who,
): { next: string | null; usesLink: boolean } {
  const [{ reason, kind }] = items as [InboxItem];
  if (reason === "disk_full") {
    const them = takesOf(items).length > 1 ? "they" : "it";
    return {
      next: `Free up some space so ${them} can be added.`,
      usesLink: false,
    };
  }
  if (who.isHost || !(LINK_REASONS.has(reason) || COPY_REASONS.has(reason))) {
    return { next: null, usesLink: false };
  }
  // Complete takes say nothing about room tone, so there is nothing to check first.
  if (kind !== "room_tone" && cannotTell(items[0] as InboxItem, who.person)) {
    return {
      next: `Check that ${who.name}'s takes are complete. If audio is missing, ask ${who.name} to keep their copy and send it to you.`,
      usesLink: false,
    };
  }
  if (who.name === null) {
    return {
      next: "Ask your guests who sent it, and to keep their copy.",
      usesLink: false,
    };
  }
  if (LINK_REASONS.has(reason) && who.linkOffered && kind !== "room_tone") {
    return {
      next: `Copy the recovery link and ask ${who.name} to open it while ShareCut is open.`,
      usesLink: true,
    };
  }
  return {
    next: `Ask ${who.name} to keep their copy and send it to you.`,
    usesLink: false,
  };
}

/** Attention first, then the soonest deletion. */
function byUrgency(a: InboxLine, b: InboxLine): number {
  return (
    Number(b.attention) - Number(a.attention) ||
    Date.parse(a.deleteBy) - Date.parse(b.deleteBy)
  );
}

/** One line per reason, kind and shown date; items past their date are dropped. */
function linesFor(
  items: readonly InboxItem[] | undefined,
  who: Who,
  now: number,
): InboxLine[] {
  const joined = new Map<string, InboxItem[]>();
  for (const item of liveItems(items, now)) {
    const joinable =
      who.name !== null &&
      item.kind !== null &&
      !UNJOINED.has(item.reason) &&
      !cannotTell(item, who.person);
    const key = joinable
      ? `${item.reason}:${item.kind}:${inboxDate(item.delete_by)}`
      : item.envelope_id;
    joined.set(key, [...(joined.get(key) ?? []), item]);
  }
  return [...joined.values()]
    .map((group) => {
      const soonest = group.reduce((a, b) =>
        Date.parse(a.delete_by) <= Date.parse(b.delete_by) ? a : b,
      );
      return {
        key: group.map((item) => item.envelope_id).join(" "),
        attention: group.some((item) => asksAttention(item, who.person)),
        text: sentence(group, who),
        ...nextStep(group, who),
        deleteBy: soonest.delete_by,
        plural: group.length > 1,
      };
    })
    .sort(byUrgency);
}

/** The lines on a person's card. */
export function inboxLines(
  person: RecordSessionParticipant,
  now: number,
): InboxLine[] {
  return linesFor(person.inbox, whoIs(person, canOfferLink(person, now)), now);
}

/** The lines on the row of someone the host removed, who gets no recovery link. */
export function removedInboxLines(gone: Removed, now: number): InboxLine[] {
  return linesFor(
    gone.inbox,
    { ...UNKNOWN, name: removedName(gone), removed: true },
    now,
  );
}

function sessionTitle(session: RecordSessionSummary): string {
  return session.name || `Session ${session.number ?? session.planned_number}`;
}

/** What has no ended card: people of open rooms, then what no listed person matches. */
export function groupRows(
  sessions: readonly RecordSessionSummary[],
  inboxOther: readonly InboxItem[],
  now: number,
): GroupRow[] {
  const rows: GroupRow[] = sessions
    .filter((session) => session.state === "open")
    .flatMap((session) => [
      ...session.participants.map((person) => ({
        key: `${session.session_id}:${person.participant_id}`,
        title: `${recoveryName(person)}, ${sessionTitle(session)}`,
        lines: linesFor(person.inbox, whoIs(person, false), now),
      })),
      ...(session.removed_people ?? []).map((gone) => ({
        key: `${session.session_id}:${gone.participant_id}`,
        title: `${removedPersonLabel(gone)}, ${sessionTitle(session)}`,
        lines: removedInboxLines(gone, now),
        removed: gone.audio
          ? {
              sessionId: session.session_id,
              participantId: gone.participant_id,
              name: removedName(gone),
              audio: gone.audio,
            }
          : undefined,
      })),
    ]);
  const byId = new Map(sessions.map((s) => [s.session_id, s]));
  // Nothing names these, so each is told apart by when it was sent and how long it is.
  for (const item of liveItems(inboxOther, now)) {
    const session = byId.get(item.session_id ?? "");
    const title = [
      ...(session ? [sessionTitle(session)] : []),
      `Sent ${inboxDate(item.sent_at)}`,
      `${clockText(Math.round(item.duration_ms / 1000))} long`,
    ].join(" · ");
    rows.push({
      key: item.envelope_id,
      title,
      lines: linesFor([item], UNKNOWN, now),
    });
  }
  const refused = (row: GroupRow) => row.removed?.audio === "refused";
  // A refused person's row has no line left; it stays to say so, after the rest.
  return rows
    .filter((row) => row.lines.length > 0 || refused(row))
    .sort((a, b) => {
      const [first, second] = [a.lines[0], b.lines[0]];
      return first && second
        ? byUrgency(first, second)
        : Number(!first) - Number(!second);
    });
}

/** "Last checked Thu 24 Dec, 14:05." */
export function lastCheckedLine(iso: string): string {
  return `Last checked ${inboxDate(iso)}.`;
}
