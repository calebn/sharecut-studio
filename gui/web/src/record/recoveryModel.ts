import {
  asksAttention,
  cannotTell,
  countsForBadge,
  inboxTakes,
  liveItems,
  sessionInboxItems,
} from "./inboxItems";
import { participantName } from "./participantName";
import { removedName, sessionOwesVideo } from "./sessionVideo";
import { takeNames } from "./takeNames";
import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
  RecoveryStatus,
} from "./types";
import { sessionLostVideo } from "./videoLoss";

/** How often a session list that still owes audio is read again; nothing polls once every person is received. */
export const RECOVERY_POLL_MS = 5000;
export const LIVE_POLL_MS = 10_000;

/** What the pill reads: the server's status, corrected by what is in temporary storage. */
export type ShownStatus =
  RecoveryStatus | "takes_received" | "not_confirmed" | "room_tone_waiting";

/** What each status reads as, beside a person's name. */
export const RECOVERY_LABEL: Readonly<Record<ShownStatus, string>> = {
  incomplete: "Incomplete",
  sending: "Sending",
  received: "Received",
  needs_attention: "Needs attention",
  not_recorded: "Not recorded",
  undone: "Not in the episode",
  takes_received: "Takes received",
  not_confirmed: "Not confirmed",
  room_tone_waiting: "Room tone waiting",
};

const CONFLICT_CAUSE: Readonly<Record<string, string>> = {
  partial_already_placed:
    "Part of this recording is already on the timeline, so the full audio was not placed.",
  suggestion_closed:
    "This session's pickup was already accepted or skipped, so the full audio was not placed.",
};

const UNPLACED_CAUSE =
  "The recording arrived but could not be placed on the timeline.";

/** Plain post-edit placement guidance shown inside the Review disclosure before placing late audio. */
export const LATE_PLACEMENT_NOTE =
  "Late audio lands at this session's original timeline position. If you have moved clips since recording, check its alignment after placing.";

/** The name a person goes by on a card and in a message. */
export function recoveryName(person: RecordSessionParticipant): string {
  return participantName(person).trim() || "Guest";
}

function statusOf(person: RecordSessionParticipant): RecoveryStatus {
  return person.recovery_status ?? "received";
}

/** Their room tone is stored and neither on the track nor kept aside by the host. */
function roomToneOut(person: RecordSessionParticipant): boolean {
  const state = person.room_tone?.state;
  return state !== undefined && state !== "saved" && state !== "kept";
}

/**
 * The status the host reads. Actions, link rules and polling use the server's
 * ``recovery_status``; only what is said may differ, and never towards Received.
 */
export function shownStatus(
  person: RecordSessionParticipant,
  now: number,
): ShownStatus {
  const status = statusOf(person);
  if (status !== "received" && status !== "not_recorded") {
    return status;
  }
  const items = liveItems(person.inbox, now);
  const takes = items.filter((item) => item.kind !== "room_tone");
  if (takes.some((item) => asksAttention(item, person))) {
    return "needs_attention";
  }
  if (takes.some((item) => item.state === "waiting")) {
    return "incomplete";
  }
  // "Not confirmed" would hide that a take reported as not recorded is still owed.
  if (status === "received" && takes.some((item) => cannotTell(item, person))) {
    return "not_confirmed";
  }
  // Only room tone can be left: in temporary storage, or stored and not on the track.
  if (status !== "received" || (items.length === 0 && !roomToneOut(person))) {
    return status;
  }
  // Saved room tone that cannot be opened is not waiting on anyone.
  if (!roomToneOut(person) && items.every((item) => cannotTell(item, person))) {
    return "not_confirmed";
  }
  if ((person.landed_takes?.length ?? 0) > 0) {
    return "takes_received";
  }
  if (items.some((item) => asksAttention(item, person))) {
    return "needs_attention";
  }
  return items.some((item) => cannotTell(item, person))
    ? "not_confirmed"
    : "room_tone_waiting";
}

/** Whether the person has takes to account for; a producer or a lone listener has none. */
export function hasRecoveryTakes(person: RecordSessionParticipant): boolean {
  return (
    (person.missing_takes?.length ?? 0) +
      (person.landed_takes?.length ?? 0) +
      (person.land_failed_takes?.length ?? 0) +
      (person.not_recorded_takes?.length ?? 0) +
      (person.undone_takes?.length ?? 0) >
    0
  );
}

/** Whether a participant row displays a recovery status badge. */
export function showsRecoveryStatus(
  person: RecordSessionParticipant,
  now: number,
): boolean {
  return shownStatus(person, now) !== "received" || hasRecoveryTakes(person);
}

/**
 * Whether the person's audio is not yet received and still needs tracking. A
 * take reported as holding no audio is waited on only while a recovery link is
 * out, since the browser that recorded may still send it through that link.
 */
export function owesAudio(person: RecordSessionParticipant): boolean {
  const status = statusOf(person);
  if (status === "undone" || status === "not_recorded") {
    return reportedNoAudio(person) && person.recovery_link != null;
  }
  return status !== "received";
}

/** Whether their device reported no audio for a take, also when a take they undid outranks that. */
function reportedNoAudio(person: RecordSessionParticipant): boolean {
  return (
    person.recovery_status === "not_recorded" ||
    (person.not_recorded_takes?.length ?? 0) > 0
  );
}

/** Whether a take of theirs left the episode by Undo or an older version. */
export function canAddBack(person: RecordSessionParticipant): boolean {
  return (person.undone_takes?.length ?? 0) > 0;
}

/**
 * A guest whose recovery link can be copied: audio not yet received, and
 * incomplete or sending, or reported as not recorded, since that report may
 * come from a browser other than the one that recorded. A take held from the
 * guest inbox, or in temporary storage and still missing, keeps the link too
 * when another take needs attention, since sending the same audio again releases it.
 */
export function canOfferLink(
  person: RecordSessionParticipant,
  now: number,
): boolean {
  return (
    person.role === "guest" &&
    (person.recovery_status === "incomplete" ||
      person.recovery_status === "sending" ||
      person.recovery_status === "not_recorded" ||
      (person.recovery_status === "undone" && reportedNoAudio(person)) ||
      (person.recovery_status === "needs_attention" &&
        ((person.held_takes?.length ?? 0) > 0 ||
          liveItems(person.inbox, now).some(
            (item) =>
              item.take_index !== null &&
              person.missing_takes?.includes(item.take_index),
          ))))
  );
}

export function asksHost(person: RecordSessionParticipant): boolean {
  return person.room_tone?.state === "ask" && person.room_tone.track_id != null;
}

/** An ended session whose participants are not all received. */
export function sessionOwesAudio(session: RecordSessionSummary): boolean {
  return (
    session.state === "ended" &&
    session.participants.some((person) => owesAudio(person) || asksHost(person))
  );
}

export function liveRoomToneAsks(
  sessions: readonly RecordSessionSummary[],
): { session: RecordSessionSummary; person: RecordSessionParticipant }[] {
  return sessions
    .filter((session) => session.state === "open")
    .flatMap((session) =>
      session.participants
        .filter(asksHost)
        .map((person) => ({ session, person })),
    );
}

/** Every ended session still owing audio, oldest first, even when a newer session has opened or ended. */
export function sessionsOwingAudio(
  sessions: readonly RecordSessionSummary[],
): RecordSessionSummary[] {
  return sessions.filter(sessionOwesAudio);
}

/** The newest ended session worth a card: it has takes or landed. */
export function newestEnded(
  sessions: readonly RecordSessionSummary[],
): RecordSessionSummary | null {
  return (
    sessions
      .filter((s) => s.state === "ended" && (s.takes.length > 0 || s.landed))
      .at(-1) ?? null
  );
}

/**
 * Ended sessions that belong on the Record stage:
 * - While a newer room is open: only ended sessions still owing audio or camera video,
 *   or with a recording in temporary storage, those missing video (``lost``),
 *   plus those in ``kept``.
 * - When no room is open: every such session, those with a take that left the
 *   episode, and the newest ended session worth summarising, deduplicated.
 */
export function endedSessionsToDisplay(
  sessions: readonly RecordSessionSummary[],
  roomOpen: boolean,
  now: number,
  kept: ReadonlySet<string> = new Set(),
  lost: (session: RecordSessionSummary) => boolean = sessionLostVideo,
): RecordSessionSummary[] {
  const owing = sessions.filter(
    (session) =>
      kept.has(session.session_id) ||
      sessionOwesAudio(session) ||
      sessionOwesVideo(session) ||
      lost(session) ||
      (session.state === "ended" &&
        liveItems(sessionInboxItems(session), now).length > 0) ||
      (!roomOpen &&
        session.state === "ended" &&
        session.participants.some(canAddBack)),
  );
  if (roomOpen) {
    return owing;
  }
  const latest = newestEnded(sessions);
  if (!latest || owing.some((s) => s.session_id === latest.session_id)) {
    return owing;
  }
  return [...owing, latest];
}

function takeCountCopy(count: number): string {
  return count === 1 ? "1 take" : `${count} takes`;
}

function heldCopy(what: string, many: boolean): string {
  return `${what} arrived but ShareCut hasn't finished adding ${many ? "them" : "it"} to the timeline.`;
}

/**
 * What the lines about temporary storage leave unsaid: held takes, and takes
 * of which nothing, or only part, has arrived. Null when that is nothing.
 */
function outstandingDetail(
  person: RecordSessionParticipant,
  now: number,
): string | null {
  const stored = inboxTakes(person, now);
  const held = (person.held_takes ?? []).filter((take) => !stored.has(take));
  const absent = person.absent_takes ?? [];
  const partly = person.partly_absent_takes ?? [];
  const whole = held.filter((take) => !partly.includes(take)).length;
  const part = held.filter((take) => partly.includes(take));
  const lines = [
    whole > 0 ? heldCopy(takeCountCopy(whole), whole > 1) : null,
    part.length > 0
      ? heldCopy(`Part of ${takeNames(part)}`, part.length > 1)
      : null,
    absent.length > 0
      ? `${takeCountCopy(absent.length)} not received yet.`
      : null,
    partly.length > 0 ? `Part of ${takeNames(partly)} not received yet.` : null,
    undoneDetail(person),
  ].filter((line) => line !== null);
  return lines.length > 0 ? lines.join(" ") : null;
}

/** One plain line under the status: what is missing, or why the audio was not placed; null when nothing needs saying. */
export function recoveryDetail(
  person: RecordSessionParticipant,
  now: number,
): string | null {
  switch (statusOf(person)) {
    case "incomplete": {
      const said = outstandingDetail(person, now);
      // Nothing is named: a line about temporary storage says it, or nothing is known.
      return said === null &&
        (person.missing_takes?.length ?? 0) === 0 &&
        inboxTakes(person, now).size === 0
        ? "Not received yet."
        : said;
    }
    case "sending":
      return andOutstanding(
        "Sending now. Their page has to stay open until it finishes.",
        person,
        now,
      );
    case "needs_attention":
      return andOutstanding(conflictCause(person), person, now);
    case "not_recorded":
      return notRecordedDetail(person, now);
    case "undone":
      return [undoneDetail(person), notRecordedDetail(person, now)]
        .filter((line) => line !== null)
        .join(" ");
    case "received":
      return null;
  }
}

function notRecordedDetail(
  person: RecordSessionParticipant,
  now: number,
): string | null {
  const stored = inboxTakes(person, now);
  const takes = (person.not_recorded_takes ?? []).filter(
    (take) => !stored.has(take),
  );
  const [only] = takes;
  if (only === undefined) return null;
  const which =
    takes.length === 1 ? `take ${only + 1}` : takeCountCopy(takes.length);
  // A report of no audio comes from the browser that last opened the link,
  // which may not be the one that recorded, so the link stays on offer.
  return person.role === "guest"
    ? `Their browser reported no audio for ${which}. If they recorded in another browser, send them a recovery link.`
    : `This device reported no audio for ${which}.`;
}

function undoneDetail(person: RecordSessionParticipant): string | null {
  const takes = person.undone_takes ?? [];
  if (takes.length === 0) return null;
  const said = takeNames(takes);
  return `${said.charAt(0).toUpperCase()}${said.slice(1)} ${
    takes.length > 1 ? "are" : "is"
  } saved but not in this version of the episode.`;
}

function andOutstanding(
  cause: string,
  person: RecordSessionParticipant,
  now: number,
): string {
  const said = outstandingDetail(person, now);
  return said === null ? cause : `${cause} ${said}`;
}

/** Why a received recording was not placed, in the words the Review panel opens with. */
export function conflictCause(person: RecordSessionParticipant): string {
  return (
    (person.conflict_reason && CONFLICT_CAUSE[person.conflict_reason]) ||
    UNPLACED_CAUSE
  );
}

/** Whether Review offers Add alongside and Replace: the audio is held back by something already on the timeline. */
export function isPlacementConflict(person: RecordSessionParticipant): boolean {
  return (
    statusOf(person) === "needs_attention" && person.conflict_reason != null
  );
}

/** The ready-to-send message a host copies for a guest with their recovery link. */
export function recoveryInstructions(
  person: RecordSessionParticipant,
  url: string,
  now: number,
): string {
  const arrived =
    (person.held_takes?.length ?? 0) > 0 ||
    liveItems(person.inbox, now).some((item) => !cannotTell(item, person));
  return [
    `Hi ${recoveryName(person)}, your recording ${
      arrived ? "isn't saved in my project yet" : "hasn't finished sending"
    }.`,
    "",
    "Open this link in the same browser and on the same device you recorded on, and keep the page open while it sends:",
    url,
  ].join("\n");
}

export type RecoveryEvent =
  | {
      kind: "received";
      sessionId: string;
      participantId: string;
      name: string;
      /** Their takes are in; room tone of theirs is still in temporary storage. */
      takesOnly: boolean;
    }
  | {
      kind: "needs_attention";
      sessionId: string | null;
      participantId: string | null;
      /** Null when nothing says whose recording it is. */
      name: string | null;
    }
  /** Camera video newly refused in an open room, one name a person. */
  | { kind: "video_refused"; names: string[] };

/**
 * The refusals an open room shows, keyed by person and reason, with the
 * person's name. A limit that clears between takes is not one to speak of.
 */
export function openRefusals(
  sessions: readonly RecordSessionSummary[],
): Map<string, { person: string; name: string }> {
  const out = new Map<string, { person: string; name: string }>();
  for (const session of sessions) {
    if (session.state !== "open") continue;
    const people = [
      ...session.participants.map((p) => [p, recoveryName(p)] as const),
      ...(session.removed_people ?? []).map(
        (p) => [p, removedName(p)] as const,
      ),
    ];
    for (const [{ participant_id, video }, name] of people) {
      for (const { reason } of video?.refused ?? []) {
        if (reason === "pending_full") continue;
        const person = `${session.session_id}:${participant_id}`;
        out.set(`${person}:${reason}`, { person, name });
      }
    }
  }
  return out;
}

export function videoRefusedCopy(
  names: readonly string[],
  onRecord: boolean,
): string {
  const said =
    names.length === 1
      ? `Some of ${names[0]}'s camera video isn't arriving.`
      : `Some camera video from ${names.length} people isn't arriving.`;
  return onRecord
    ? `${said} See Camera video under the room.`
    : `${said} Open Record to see why.`;
}

function endedStatusByKey(
  sessions: readonly RecordSessionSummary[],
): Map<string, RecoveryStatus> {
  const map = new Map<string, RecoveryStatus>();
  for (const session of sessions) {
    if (session.state !== "ended") continue;
    for (const person of session.participants) {
      map.set(
        `${session.session_id}:${person.participant_id}`,
        statusOf(person),
      );
    }
  }
  return map;
}

type Attention = Extract<RecoveryEvent, { kind: "needs_attention" }>;

/** Every item that lights the badge, with whose it is where known. */
function attentionItems(
  sessions: readonly RecordSessionSummary[],
  inboxOther: readonly InboxItem[],
  now: number,
): Map<string, Omit<Attention, "kind">> {
  const map = new Map<string, Omit<Attention, "kind">>();
  const add = (
    items: readonly InboxItem[] | undefined,
    who: Omit<Attention, "kind">,
    person: RecordSessionParticipant | null,
  ) => {
    for (const item of liveItems(items, now)) {
      if (!countsForBadge(item, person)) continue;
      map.set(item.envelope_id, who);
    }
  };
  for (const session of sessions) {
    for (const person of session.participants) {
      add(
        person.inbox,
        {
          sessionId: session.session_id,
          participantId: person.participant_id,
          name: recoveryName(person),
        },
        person,
      );
    }
    for (const gone of session.removed_people ?? []) {
      add(
        gone.inbox,
        {
          sessionId: session.session_id,
          participantId: gone.participant_id,
          name: removedName(gone),
        },
        null,
      );
    }
  }
  add(inboxOther, { sessionId: null, participantId: null, name: null }, null);
  return map;
}

/** At most one event for the items that are new since the last read. */
function newItemEvent(
  before: Map<string, unknown>,
  after: Map<string, Omit<Attention, "kind">>,
): Attention | null {
  const fresh = [...after]
    .filter(([envelope]) => !before.has(envelope))
    .map(([, who]) => who);
  const [first] = fresh;
  if (!first) return null;
  const onePerson = fresh.every(
    (who) =>
      who.participantId === first.participantId &&
      who.sessionId === first.sessionId,
  );
  return onePerson
    ? { kind: "needs_attention", ...first }
    : {
        kind: "needs_attention",
        sessionId: null,
        participantId: null,
        name: null,
      };
}

/**
 * What changed between two reads: an ended session's audio that was incomplete
 * or sending has arrived, a recording now needs attention, or a new one in
 * temporary storage does. Callers establish a baseline on the first read so
 * loading a page never speaks.
 */
export function recoveryEvents(
  before: readonly RecordSessionSummary[],
  after: readonly RecordSessionSummary[],
  beforeOther: readonly InboxItem[],
  afterOther: readonly InboxItem[],
  now: number,
  /** The keys of ``openRefusals`` already seen in this tab. */
  seenRefusals: ReadonlySet<string> = new Set(),
): RecoveryEvent[] {
  const was = endedStatusByKey(before);
  const events: RecoveryEvent[] = [];
  const refused = new Map(
    [...openRefusals(after)]
      .filter(([key]) => !seenRefusals.has(key))
      .map(([, { person, name }]) => [person, name]),
  );
  if (refused.size > 0) {
    events.push({ kind: "video_refused", names: [...refused.values()] });
  }
  for (const session of after) {
    if (session.state !== "ended") continue;
    for (const person of session.participants) {
      const prior = was.get(`${session.session_id}:${person.participant_id}`);
      const base = {
        sessionId: session.session_id,
        participantId: person.participant_id,
        name: recoveryName(person),
      };
      if (
        person.recovery_status === "received" &&
        prior !== undefined &&
        prior !== "received" &&
        prior !== "needs_attention" &&
        prior !== "undone"
      ) {
        const shown = shownStatus(person, now);
        if (shown === "received" || shown === "takes_received") {
          events.push({
            kind: "received",
            ...base,
            takesOnly: shown === "takes_received",
          });
        }
      } else if (
        person.recovery_status === "needs_attention" &&
        prior !== "needs_attention"
      ) {
        events.push({ kind: "needs_attention", ...base });
      }
    }
  }
  const item = newItemEvent(
    attentionItems(before, beforeOther, now),
    attentionItems(after, afterOther, now),
  );
  const told = events.some(
    (event) =>
      event.kind === "needs_attention" &&
      event.sessionId === item?.sessionId &&
      event.participantId === item?.participantId,
  );
  if (item && !told) {
    events.push(item);
  }
  return events;
}

export function receivedCopy(name: string, takesOnly = false): string {
  return takesOnly
    ? `Takes received from ${name}.`
    : `Recording received from ${name}.`;
}

export function attentionCopy(name: string | null, onRecord = false): string {
  const said =
    name === null
      ? "A recording needs attention."
      : `Recording from ${name} needs attention.`;
  if (onRecord) return said;
  return name === null
    ? `${said} Open Record to see it.`
    : `${said} Open Record to review it.`;
}

/** Whether anything about a recording needs the host: an ended session's person or a stored item. */
export function anyNeedsAttention(
  sessions: readonly RecordSessionSummary[],
  inboxOther: readonly InboxItem[],
  now: number,
): boolean {
  return (
    attentionItems(sessions, inboxOther, now).size > 0 ||
    sessions.some(
      (s) =>
        s.state === "ended" &&
        s.participants.some((p) => p.recovery_status === "needs_attention"),
    )
  );
}
