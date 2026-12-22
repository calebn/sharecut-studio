import { isGone, isRecorded } from "../system/roomGone";
import type { RoomPhase } from "../system/roomPhase";
import { participantName } from "./participantName";
import { HOST_PARTICIPANT_ID, presenceOf } from "./participantPresence";
import type { RecordSnapshot } from "./types";

/**
 * How long a declined/left inline notice stays up while the host is viewing
 * the Record stage and the notice is neither hovered nor focused.
 */
export const GONE_GUEST_SEEN_MS = 8_000;

export type GoneGuestReason = "declined" | "left";

export type GoneGuestNotice = {
  /** Stable identifier for this gone episode: `${participantId}:${reason}`. */
  key: string;
  participantId: string;
  name: string;
  reason: GoneGuestReason;
  text: string;
};

export type GoneGuestState = {
  room: string | null;
  active: readonly GoneGuestNotice[];
  /** Keys dismissed, seen, or superseded by a fresh-tab rejoin until that participant_id returns to active. */
  cleared: ReadonlySet<string>;
  /**
   * Recorded guest ids that were actively present (`!declined && !left`) on the previous
   * snapshot, mapped to their normalized display name so a fresh-tab rejoin that starts as
   * placeholder `"Guest"` and then sends `UpdateName` still matches once it names itself.
   */
  activeNamesById: ReadonlyMap<string, string>;
  /**
   * `"<name> left"` lines already owned by a visible gone-guest notice in this room
   * (until that participant_id rejoins, is superseded by a fresh-tab rejoin, or leaves
   * the snapshot), so `srNotes` does not double-announce them or re-announce them when
   * the notice is dismissed or a take starts.
   */
  ownedLeftByParticipant: ReadonlyMap<string, string>;
};

export const EMPTY_GONE_GUESTS: GoneGuestState = {
  room: null,
  active: [],
  cleared: new Set(),
  activeNamesById: new Map(),
  ownedLeftByParticipant: new Map(),
};

const PLACEHOLDER_GUEST_NAME = "guest";

const normalizeName = (name: string): string => name.trim().toLowerCase();

export const goneGuestKey = (
  participantId: string,
  reason: GoneGuestReason,
): string => `${participantId}:${reason}`;

const goneText = (name: string, reason: GoneGuestReason): string =>
  reason === "declined" ? `${name} declined` : `${name} left`;

/** Matches `hostRoomPhase` + `isGone`: pre-take snapshots turn `left` into an Invite slot. */
function snapshotGonePhase(snapshot: RecordSnapshot): RoomPhase {
  if (
    snapshot.state === "lobby" ||
    (snapshot.state === "stopped" &&
      (snapshot.take_index < 0 || !snapshot.takes?.length))
  ) {
    return { kind: "waiting" };
  }
  return {
    kind: "live",
    take: Math.max(1, snapshot.take_index + 1),
    clockSec: 0,
  };
}

/**
 * Pure transition for host-side declined/left guest notices whose tiles became Invite slots.
 * Runs inside `useRecordHostStore.setSnapshot` so stage switches (`Record` ↔ `Edit`) never miss
 * a departure or rejoin, and never re-show an already-dismissed notice.
 */
export function reconcileGoneGuests(
  prev: GoneGuestState,
  snapshot: RecordSnapshot | null,
): GoneGuestState {
  if (!snapshot) return EMPTY_GONE_GUESTS;
  const sameRoom = prev.room === snapshot.session_id;
  const base = sameRoom
    ? prev
    : { ...EMPTY_GONE_GUESTS, room: snapshot.session_id };
  const phase = snapshotGonePhase(snapshot);

  const guests = (snapshot.participants ?? [])
    .filter(
      (participant) =>
        !participant.removed &&
        participant.participant_id !== HOST_PARTICIPANT_ID &&
        isRecorded(participant),
    )
    .map((participant) => ({
      id: participant.participant_id,
      role: participant.role,
      name: participant.display_name,
      label: participantName(participant),
      presence: presenceOf(participant, false),
    }));

  const allGuestIds = new Set<string>();
  const activeNamesById = new Map<string, string>();
  const newlyPresentNames = new Set<string>();

  for (const guest of guests) {
    allGuestIds.add(guest.id);
    const present = guest.presence !== "declined" && guest.presence !== "left";
    if (present) {
      const norm = normalizeName(guest.name);
      activeNamesById.set(guest.id, norm);
      const prevNorm = sameRoom
        ? base.activeNamesById.get(guest.id)
        : undefined;
      if (
        sameRoom &&
        norm &&
        norm !== PLACEHOLDER_GUEST_NAME &&
        prevNorm !== norm
      ) {
        newlyPresentNames.add(norm);
      }
    }
  }

  const cleared = new Set<string>();
  for (const key of base.cleared) {
    const sep = key.lastIndexOf(":");
    const id = sep >= 0 ? key.slice(0, sep) : key;
    if (allGuestIds.has(id) && !activeNamesById.has(id)) {
      cleared.add(key);
    }
  }

  const ownedLeftByParticipant = new Map<string, string>();
  for (const [id, line] of base.ownedLeftByParticipant) {
    if (allGuestIds.has(id) && !activeNamesById.has(id)) {
      ownedLeftByParticipant.set(id, line);
    }
  }

  const active: GoneGuestNotice[] = [];
  for (const guest of guests) {
    if (!isGone(guest, phase)) continue;
    const reason: GoneGuestReason =
      guest.presence === "declined" ? "declined" : "left";
    const key = goneGuestKey(guest.id, reason);
    const name = guest.name.trim() || "Guest";
    const norm = normalizeName(name);
    if (norm && newlyPresentNames.has(norm)) {
      cleared.add(key);
      ownedLeftByParticipant.delete(guest.id);
      continue;
    }
    if (cleared.has(key)) continue;
    const label = guest.label.trim() || name;
    const text = goneText(label, reason);
    active.push({ key, participantId: guest.id, name: label, reason, text });
    if (reason === "left") {
      ownedLeftByParticipant.set(guest.id, text);
    }
  }

  return {
    room: snapshot.session_id,
    active,
    cleared,
    activeNamesById,
    ownedLeftByParticipant,
  };
}

export function dismissGoneGuestKey(
  prev: GoneGuestState,
  key: string,
): GoneGuestState {
  if (prev.cleared.has(key) && !prev.active.some((item) => item.key === key)) {
    return prev;
  }
  const cleared = new Set(prev.cleared);
  cleared.add(key);
  return {
    ...prev,
    active: prev.active.filter((item) => item.key !== key),
    cleared,
  };
}

const ROSTER_BOUNDARY = /(?<=\b(?:joined|left))\. /;

/**
 * Strips `"<name> left"` phrases already spoken by a visible gone-guest notice in
 * `.stage-host-record-notices` so screen readers never hear the same leave twice
 * or hear it re-spoken when the host dismisses the notice or starts a take.
 */
export function filterRosterAnnouncement(
  text: string,
  ownedLeftTexts: ReadonlySet<string>,
): string {
  if (!text || ownedLeftTexts.size === 0) return text;
  return text
    .split(ROSTER_BOUNDARY)
    .filter((segment) => !ownedLeftTexts.has(segment))
    .join(". ");
}
