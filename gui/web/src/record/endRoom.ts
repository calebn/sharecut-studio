import { guestFinishActionSentence } from "../system/roomPhase";
import { plural } from "../utils/format";
import {
  CREATE_HELD_LIVE,
  CREATE_HELD_OPEN_RECORD,
  CREATE_HELD_PRESENT,
  CREATE_HELD_UNCHECKED,
  createHeldSaving,
  END_ROOM_UNCHECKED_REASON,
  TAKE_CONTROL,
} from "./hostControls";
import { participantName } from "./participantName";
import { connectedPendingFinishNames } from "./participantPresence";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import { excludedIndices, inferredGuestSegments } from "./saveStatus";
import {
  discardedTakes,
  type RecordParticipant,
  type RecordSnapshot,
  type TakeState,
} from "./types";
import type { RecordUploadStatus } from "./upload/transport";

type Rows = RecordUploadStatus["segments"];
type Row = Rows[number];

/** The host keeper as ending sees it: nothing more can be written, and finalizing did not fail. */
export type EndRoomKeeper = {
  settled: boolean;
  error: string | null;
  /** This device's keeper recorded the current take, so its file is owed whether or not it has been reported yet. */
  ran?: boolean;
};

/** The server's own count of recordings not yet on the timeline, from a fresh state read. */
export type EndUnsaved = { takes: number; saving: number; stalled: number };

/** The counts of a state read; null for a socket frame, which carries none and is no evidence. */
export function unsavedOf(snapshot: RecordSnapshot): EndUnsaved | null {
  if (snapshot.unlanded_takes === undefined) return null;
  return {
    takes: snapshot.unlanded_takes,
    saving: snapshot.unlanded_saving ?? 0,
    stalled: snapshot.unlanded_stalled ?? 0,
  };
}

/** The result of a state read made for the end: its counts, or no way to know them. */
export type EndUnsavedRead =
  { kind: "counts"; unsaved: EndUnsaved } | { kind: "gone" };

export type EndRoomReadinessOptions = {
  /** A status poll that started after the stop was seen has answered. */
  fetchedAfterStop: boolean;
  hostKeeper: EndRoomKeeper;
  /** From a state read made after the stop; null until one has answered. */
  unsaved: EndUnsaved | null;
  /** People the host chose to end without; only their own recordings stop being required. */
  excuse?: readonly string[];
};

/** `asOfNs` is the server clock of the snapshot the question was asked from, so an older one can never undo the answer. */
export type Excused = {
  id: string;
  connectedAtMs: number | null;
  asOfNs?: number | null;
};

export function excuseOf(
  snapshot: RecordSnapshot,
  ids: readonly string[],
): Excused[] {
  return ids.map((id) => ({
    id,
    connectedAtMs:
      snapshot.participants.find((p) => p.participant_id === id)
        ?.connected_wall_ms ?? null,
    asOfNs: snapshot.server_time_ns ?? null,
  }));
}

export function pruneExcuse(
  snapshot: RecordSnapshot,
  excuse: readonly Excused[],
): Excused[] {
  return excuse.filter((entry) => {
    // A snapshot older than the question (out of order, or a late refetch) proves nothing about a rejoin.
    if (
      entry.asOfNs != null &&
      snapshot.server_time_ns != null &&
      snapshot.server_time_ns < entry.asOfNs
    ) {
      return true;
    }
    const person = snapshot.participants.find(
      (p) => p.participant_id === entry.id,
    );
    if (!person) return true;
    if (person.connected === true) return false;
    const now = person.connected_wall_ms ?? null;
    // Every reconnect stamps the person, so a stamp where there was none is a rejoin too. Only when
    // both are missing does the connected flag above stand alone.
    return now === null || now === entry.connectedAtMs;
  });
}

export type EndRoomOwed = { participant_id: string; name: string };

export type EndRoomFailureCode = "land_failed" | "keeper_error" | "stalled";

export type EndRoomReadiness =
  | { status: "ready" }
  /** Something will settle on its own: keep waiting. */
  | { status: "waiting"; reason: string }
  /** Nothing will fix this by waiting. */
  | { status: "failed"; code: EndRoomFailureCode; reason: string }
  /** Everyone still connected has landed; these left with a recording not landed and cannot land it now. */
  | { status: "lost"; reason: string; people: EndRoomOwed[] }
  /** No snapshot, or a room state this build does not know. */
  | { status: "unknown"; reason: string };

const landed = (row: Row) => row.landed === true && row.land_failed !== true;

export const isLive = (snapshot: RecordSnapshot) =>
  snapshot.state === "recording" || snapshot.state === "paused";

function takeIndexes(snapshot: RecordSnapshot): number[] {
  const dropped = discardedTakes(snapshot);
  const known = (snapshot.takes ?? []).map((take) => take.take_index);
  return Array.from(new Set([...known, snapshot.take_index]))
    .filter(
      (index) =>
        index >= 0 && index <= snapshot.take_index && !dropped.has(index),
    )
    .sort((a, b) => a - b);
}

/**
 * Who a take owes audio: its roster, anyone who reported segments, and anyone with a row in it (a
 * guest who declined mid-take still owes what they uploaded). Without a take list, the current
 * take's roster is whoever consented.
 */
function owedIn(snapshot: RecordSnapshot, rows: Rows, index: number): string[] {
  const take = snapshot.takes?.find((row) => row.take_index === index);
  const owners = rows
    .filter((row) => row.take_index === index)
    .map((row) => row.participant_id);
  const roster = take
    ? [
        ...take.consented_participant_ids,
        ...Object.keys(take.segment_reports ?? {}),
      ]
    : snapshot.participants
        .filter((person) => person.consented === true)
        .map((person) => person.participant_id);
  return Array.from(new Set([...roster, ...owners])).filter(
    (id) =>
      owners.includes(id) ||
      !snapshot.participants.some(
        (person) => person.participant_id === id && person.removed,
      ),
  );
}

/**
 * How many segments `person` owes for `take`, as the server counts them: a report is the count (and
 * can be 0), a guest with none owes one plus a real resume since consent, and the host with none is
 * not expected, though a row they have started is. Without a take list, everyone consented owes one.
 */
function segmentsOwed(
  take: TakeState | undefined,
  person: RecordParticipant | undefined,
  mine: Rows,
  hostRan: boolean,
): number {
  const have = Math.max(-1, ...mine.map((row) => row.segment_index));
  const reported = take?.segment_reports?.[person?.participant_id ?? ""];
  if (reported !== undefined) return Math.max(reported, have + 1);
  if (!take) return Math.max(1, have + 1);
  if (person?.role !== "guest") return Math.max(hostRan ? 1 : 0, have + 1);
  return Math.max(inferredGuestSegments(take, person), have + 1);
}

function shortfall(
  snapshot: RecordSnapshot,
  rows: Rows,
  index: number,
  id: string,
  hostRan = false,
): number {
  const take = snapshot.takes?.find((row) => row.take_index === index);
  const person = snapshot.participants.find((p) => p.participant_id === id);
  const mine = rows.filter(
    (row) => row.take_index === index && row.participant_id === id,
  );
  const settled = excludedIndices(take?.excluded_segments?.[id]);
  const owed = Math.max(
    segmentsOwed(
      take,
      person,
      mine,
      hostRan && id === HOST_PARTICIPANT_ID && index === snapshot.take_index,
    ),
    Math.max(-1, ...settled) + 1,
  );
  // An upload can be newer than the snapshot. Its own status wins.
  for (const row of mine) {
    if (landed(row)) settled.add(row.segment_index);
    else settled.delete(row.segment_index);
  }
  return Math.max(0, owed - settled.size);
}

/**
 * Whether the room can be revoked without stranding a take. It is built from who is owed audio in
 * every take, not from the rows that happen to exist (a person who has not uploaded has no row), and
 * it needs both a status poll and a state read that began after the stop. Call it with live values in
 * the moment of the check.
 */
/** A live comment still on its way to the timeline. The room keeps listing landed ones (#5637). */
function commentsInFlight(snapshot: RecordSnapshot): boolean {
  return (snapshot.comments ?? []).some((row) => row.landed !== true);
}

export function endRoomReadiness(
  snapshot: RecordSnapshot | null,
  rows: Rows | null,
  options: EndRoomReadinessOptions,
): EndRoomReadiness {
  if (!snapshot || !(snapshot.state in TAKE_CONTROL)) {
    return { status: "unknown", reason: END_ROOM_UNCHECKED_REASON };
  }
  // A discarded take's rows are gone on the server; one a stale poll still holds owes nothing.
  const dropped = discardedTakes(snapshot);
  const all = (rows ?? []).filter((row) => !dropped.has(row.take_index));
  if (all.some((row) => row.land_failed === true)) {
    return {
      status: "failed",
      code: "land_failed",
      reason: "A recording did not reach the timeline.",
    };
  }
  const take = snapshot.take_index;
  const waiting = (reason: string): EndRoomReadiness => ({
    status: "waiting",
    reason,
  });
  const connected = (id: string) =>
    snapshot.participants.find((p) => p.participant_id === id)?.connected ===
    true;
  // Choosing to end without someone holds only while they stay gone.
  const excused = new Set(
    (options.excuse ?? []).filter((id) => !connected(id)),
  );
  const hostRan = options.hostKeeper.ran === true;
  const hostRecorded =
    take >= 0 &&
    !dropped.has(take) &&
    owedIn(snapshot, all, take).includes(HOST_PARTICIPANT_ID);
  const hostLanded = all.some(
    (row) =>
      row.take_index === take &&
      row.participant_id === HOST_PARTICIPANT_ID &&
      landed(row),
  );
  if (hostRecorded && !hostLanded && options.hostKeeper.error !== null) {
    return {
      status: "failed",
      code: "keeper_error",
      reason: "Your own recording did not finish saving.",
    };
  }
  if (isLive(snapshot)) return waiting("Stop the take first.");
  if (take < 0) {
    return commentsInFlight(snapshot)
      ? waiting("Wait for the live comments to reach the timeline.")
      : { status: "ready" };
  }
  if (!options.fetchedAfterStop || options.unsaved === null) {
    return waiting("Checking what has saved.");
  }
  if (!options.hostKeeper.settled) {
    return waiting("Finishing your own recording.");
  }
  // The server skips a person it never expected, so when it counts nothing unsaved an earlier take's
  // missing rows are not owed. A discarded take is never owed (`takeIndexes` leaves it out, the
  // current take too), so it cannot make a person look short or inflate the excused counts below.
  const { saving, stalled, takes } = options.unsaved;
  const indexes = takeIndexes(snapshot).filter(
    (index) => index === take || saving + stalled + takes > 0,
  );
  const lacking = indexes.flatMap((index) =>
    owedIn(snapshot, all, index)
      .filter(
        (id) =>
          !excused.has(id) && shortfall(snapshot, all, index, id, hostRan) > 0,
      )
      .map((id) => ({ index, id })),
  );
  if (lacking.some((entry) => entry.id === HOST_PARTICIPANT_ID)) {
    return waiting("Saving your own recording.");
  }
  const waitingOnFinish = connectedPendingFinishNames(snapshot);
  if (waitingOnFinish.length > 0) {
    return waiting(`${guestFinishActionSentence(waitingOnFinish)}.`);
  }
  if (lacking.some((entry) => connected(entry.id))) {
    return waiting("Saving everyone's recordings.");
  }
  if (commentsInFlight(snapshot)) {
    return waiting("Wait for the live comments to reach the timeline.");
  }
  if (lacking.length > 0) {
    const people = Array.from(new Set(lacking.map((entry) => entry.id))).map(
      (id) => {
        const person = snapshot.participants.find(
          (p) => p.participant_id === id,
        );
        return {
          participant_id: id,
          name: (person && participantName(person)) || "a guest",
        };
      },
    );
    return {
      status: "lost",
      reason: `${people.map((p) => p.name).join(", ")} left before their recording saved.`,
      people,
    };
  }
  // The server's counts also cover what the client cannot see (a segment never reported). Each take
  // where an excused person is still short is expected in them, once; anything beyond that is
  // somebody else's and holds the end.
  const excusedTakes = indexes.filter((index) =>
    owedIn(snapshot, all, index).some(
      (id) =>
        excused.has(id) && shortfall(snapshot, all, index, id, hostRan) > 0,
    ),
  ).length;
  const excusedSegments = indexes.reduce(
    (sum, index) =>
      sum +
      owedIn(snapshot, all, index)
        .filter((id) => excused.has(id))
        .reduce(
          (own, id) => own + shortfall(snapshot, all, index, id, hostRan),
          0,
        ),
    0,
  );
  if (stalled > excusedSegments) {
    return {
      status: "failed",
      code: "stalled",
      reason: "A recording never finished uploading and cannot be saved.",
    };
  }
  if (saving > excusedTakes)
    return waiting("The server is still saving a take.");
  if (takes > excusedTakes)
    return waiting("A take is not on the timeline yet.");
  return { status: "ready" };
}

export type EndRoomAsk = {
  /** Connected guests; producers and the host are not guests. */
  guests: number;
  needsConfirm: boolean;
  title: string;
  message: string;
};

/** Everyone besides the host who is in the room now, whom ending sends out. */
export function presentIds(snapshot: RecordSnapshot): string[] {
  return snapshot.participants
    .filter(
      (person) =>
        person.participant_id !== HOST_PARTICIPANT_ID &&
        person.connected &&
        !person.removed,
    )
    .map((person) => person.participant_id);
}

/**
 * What End room asks before it acts, from the snapshot as it is at the click. A live or paused take
 * or anyone connected asks; an idle empty room ends on one tap.
 */
export function endRoomAsk(snapshot: RecordSnapshot): EndRoomAsk {
  const present = presentIds(snapshot);
  const guests = snapshot.participants.filter(
    (person) =>
      present.includes(person.participant_id) && person.role === "guest",
  ).length;
  const live = isLive(snapshot);
  const waitingOnFinish = live ? [] : connectedPendingFinishNames(snapshot);
  return {
    guests,
    needsConfirm: live || present.length > 0,
    title:
      guests > 0
        ? `End room for ${guests} ${plural(guests, "guest")}?`
        : "End room?",
    message: live
      ? "Recording stops and saves."
      : waitingOnFinish.length > 0
        ? `${guestFinishActionSentence(waitingOnFinish, { still: true })}. Everyone in it is sent out.`
        : present.length > 0
          ? "Everyone in it is sent out."
          : "The room's links stop working.",
  };
}

export type CreateRoomHold = { kind: "go" } | { kind: "hold"; reason: string };

export type LiveRoomHoldInput = {
  snapshot: RecordSnapshot;
  endedSessionId: string | null;
};

/**
 * Only a room this host has just ended is safe to create over. A cached room
 * list is never trusted here: it can lag a room made in another tab, the CLI
 * or an agent, so the server's own answer stands.
 */
function hasNothingToRevoke(input: LiveRoomHoldInput): boolean {
  return input.snapshot.session_id === input.endedSessionId;
}

export function liveRoomHold(input: LiveRoomHoldInput): string | null {
  const { snapshot } = input;
  if (hasNothingToRevoke(input)) return null;
  if (isLive(snapshot)) return CREATE_HELD_LIVE;
  if (presentIds(snapshot).length > 0) return CREATE_HELD_PRESENT;
  return null;
}

export type CreateRoomHoldInput = {
  snapshot: RecordSnapshot | null;
  lookup: string | null;
  endedSessionId: string | null;
  unsaved: EndUnsaved | null;
  rows: Rows | null;
  hostKeeper: EndRoomKeeper;
};

export function createRoomHold(input: CreateRoomHoldInput): CreateRoomHold {
  const { snapshot } = input;
  if (!snapshot) {
    return input.lookup === "none"
      ? { kind: "go" }
      : { kind: "hold", reason: CREATE_HELD_UNCHECKED };
  }
  const cheap = liveRoomHold({ ...input, snapshot });
  if (cheap !== null) return { kind: "hold", reason: cheap };
  if (hasNothingToRevoke({ ...input, snapshot })) return { kind: "go" };
  const now = endRoomReadiness(snapshot, input.rows, {
    fetchedAfterStop: input.rows !== null,
    hostKeeper: input.hostKeeper,
    unsaved: input.unsaved,
  });
  switch (now.status) {
    case "ready":
      return { kind: "go" };
    case "unknown":
      return { kind: "hold", reason: CREATE_HELD_UNCHECKED };
    case "waiting":
      return {
        kind: "hold",
        reason:
          input.rows === null || input.unsaved === null
            ? CREATE_HELD_OPEN_RECORD
            : createHeldSaving(now.reason),
      };
    default:
      return { kind: "hold", reason: createHeldSaving(now.reason) };
  }
}
