import { participantName } from "./participantName";
import { sessionOwesVideo } from "./sessionVideo";
import type {
  RecordSessionParticipant,
  RecordSessionSummary,
  RecoveryStatus,
} from "./types";

/** How often a session list that still owes audio is read again; nothing polls once every person is received. */
export const RECOVERY_POLL_MS = 5000;
export const LIVE_POLL_MS = 10_000;

/** What each status reads as, beside a person's name. */
export const RECOVERY_LABEL: Readonly<Record<RecoveryStatus, string>> = {
  incomplete: "Incomplete",
  sending: "Sending",
  received: "Received",
  needs_attention: "Needs attention",
  not_recorded: "Not recorded",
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

/** Whether the person has takes to account for; a producer or a lone listener has none. */
export function hasRecoveryTakes(person: RecordSessionParticipant): boolean {
  return (
    (person.missing_takes?.length ?? 0) +
      (person.landed_takes?.length ?? 0) +
      (person.land_failed_takes?.length ?? 0) +
      (person.not_recorded_takes?.length ?? 0) >
    0
  );
}

/** Whether a participant row displays a recovery status badge. */
export function showsRecoveryStatus(person: RecordSessionParticipant): boolean {
  return statusOf(person) !== "received" || hasRecoveryTakes(person);
}

/**
 * Whether the person's audio is not yet received and still needs tracking. A
 * take reported as holding no audio is waited on only while a recovery link is
 * out, since the browser that recorded may still send it through that link.
 */
export function owesAudio(person: RecordSessionParticipant): boolean {
  const status = statusOf(person);
  if (status === "not_recorded") {
    return person.recovery_link != null;
  }
  return status !== "received";
}

/**
 * A guest whose recovery link can be copied: audio not yet received, and
 * incomplete or sending, or reported as not recorded, since that report may
 * come from a browser other than the one that recorded.
 */
export function canOfferLink(person: RecordSessionParticipant): boolean {
  return (
    person.role === "guest" &&
    (person.recovery_status === "incomplete" ||
      person.recovery_status === "sending" ||
      person.recovery_status === "not_recorded")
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
 * - While a newer room is open: only ended sessions still owing audio or camera video.
 * - When no room is open: every ended session still owing either plus the newest
 *   ended session worth summarising, deduplicated.
 */
export function endedSessionsToDisplay(
  sessions: readonly RecordSessionSummary[],
  roomOpen: boolean,
): RecordSessionSummary[] {
  const owing = sessions.filter(
    (session) => sessionOwesAudio(session) || sessionOwesVideo(session),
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

/** One plain line under the status: what is missing, or why the audio was not placed; null when nothing needs saying. */
export function recoveryDetail(
  person: RecordSessionParticipant,
): string | null {
  switch (statusOf(person)) {
    case "incomplete": {
      const missing = person.missing_takes?.length ?? 0;
      return missing > 0
        ? `${takeCountCopy(missing)} not received yet.`
        : "Not received yet.";
    }
    case "sending":
      return "Sending now. Their page has to stay open until it finishes.";
    case "needs_attention":
      return conflictCause(person);
    case "not_recorded": {
      const takes = person.not_recorded_takes ?? [];
      const [only] = takes;
      const which =
        takes.length === 1 && only !== undefined
          ? `take ${only + 1}`
          : takeCountCopy(takes.length);
      // A report of no audio comes from the browser that last opened the link,
      // which may not be the one that recorded, so the link stays on offer.
      return person.role === "guest"
        ? `Their browser reported no audio for ${which}. If they recorded in another browser, send them a recovery link.`
        : `This device reported no audio for ${which}.`;
    }
    case "received":
      return null;
  }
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
export function recoveryInstructions(name: string, url: string): string {
  return [
    `Hi ${name}, your recording hasn't finished sending.`,
    "",
    "Open this link in the same browser and on the same device you recorded on, and keep the page open while it sends:",
    url,
  ].join("\n");
}

export type RecoveryEvent = {
  kind: "received" | "needs_attention";
  sessionId: string;
  participantId: string;
  name: string;
};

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

/**
 * What changed for a person of an ended session between two reads: audio that
 * was incomplete or sending has now arrived, or a recording now needs attention.
 * Callers establish a baseline on the first read so loading a page never speaks.
 */
export function recoveryEvents(
  before: readonly RecordSessionSummary[],
  after: readonly RecordSessionSummary[],
): RecoveryEvent[] {
  const was = endedStatusByKey(before);
  const events: RecoveryEvent[] = [];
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
        prior !== "needs_attention"
      ) {
        events.push({ kind: "received", ...base });
      } else if (
        person.recovery_status === "needs_attention" &&
        prior !== "needs_attention"
      ) {
        events.push({ kind: "needs_attention", ...base });
      }
    }
  }
  return events;
}

export function receivedCopy(name: string): string {
  return `Recording received from ${name}.`;
}

export function attentionCopy(name: string, onRecord = false): string {
  return onRecord
    ? `Recording from ${name} needs attention.`
    : `Recording from ${name} needs attention. Open Record to review it.`;
}

/** Whether any ended session has someone whose recording needs the host. */
export function anyNeedsAttention(
  sessions: readonly RecordSessionSummary[],
): boolean {
  return sessions.some(
    (s) =>
      s.state === "ended" &&
      s.participants.some((p) => p.recovery_status === "needs_attention"),
  );
}
