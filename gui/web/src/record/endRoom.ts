import { plural } from "../utils/format";
import { END_ROOM_UNCHECKED_REASON, TAKE_CONTROL } from "./hostControls";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import type { RecordParticipant, RecordSnapshot, TakeState } from "./types";
import type { RecordUploadStatus } from "./upload/transport";

type Rows = RecordUploadStatus["segments"];
type Row = Rows[number];

/** The host keeper as ending sees it: nothing more can be written, and finalizing did not fail. */
export type EndRoomKeeper = { settled: boolean; error: string | null };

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

export type EndRoomReadinessOptions = {
  /** A status poll that started after the stop was seen has answered. */
  fetchedAfterStop: boolean;
  hostKeeper: EndRoomKeeper;
  /** From a state read made after the stop; null until one has answered. */
  unsaved: EndUnsaved | null;
  /** People the host chose to end without; only their own recordings stop being required. */
  excuse?: readonly string[];
};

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
  const known = (snapshot.takes ?? []).map((take) => take.take_index);
  return Array.from(new Set([...known, snapshot.take_index]))
    .filter((index) => index >= 0 && index <= snapshot.take_index)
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

/** How many segments `person` uploads for `take`: the server's rule, with a resume counted for a guest who reported nothing. */
function segmentsOwed(
  take: TakeState | undefined,
  person: RecordParticipant | undefined,
  mine: Rows,
): number {
  const reported = take?.segment_reports?.[person?.participant_id ?? ""];
  if (reported !== undefined) {
    const have = Math.max(-1, ...mine.map((row) => row.segment_index));
    return Math.max(reported, have + 1, 1);
  }
  if (person?.role !== "guest" || !take) return 1;
  const since = person.joined_wall_ms ?? 0;
  const resumes = take.pauses.filter(
    (entry) =>
      entry.resume_wall_ms != null &&
      entry.resume_wall_ms !== take.stopped_wall_ms &&
      entry.resume_wall_ms >= since,
  ).length;
  return 1 + resumes;
}

function shortfall(
  snapshot: RecordSnapshot,
  rows: Rows,
  index: number,
  id: string,
): number {
  const take = snapshot.takes?.find((row) => row.take_index === index);
  const person = snapshot.participants.find((p) => p.participant_id === id);
  const mine = rows.filter(
    (row) => row.take_index === index && row.participant_id === id,
  );
  return Math.max(
    0,
    segmentsOwed(take, person, mine) - mine.filter(landed).length,
  );
}

/**
 * Whether the room can be revoked without stranding a take. It is built from who is owed audio in
 * every take, not from the rows that happen to exist (a person who has not uploaded has no row), and
 * it needs both a status poll and a state read that began after the stop. Call it with live values in
 * the moment of the check.
 */
export function endRoomReadiness(
  snapshot: RecordSnapshot | null,
  rows: Rows | null,
  options: EndRoomReadinessOptions,
): EndRoomReadiness {
  if (!snapshot || !(snapshot.state in TAKE_CONTROL)) {
    return { status: "unknown", reason: END_ROOM_UNCHECKED_REASON };
  }
  const all = rows ?? [];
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
  const excused = new Set(options.excuse ?? []);
  const indexes = takeIndexes(snapshot);
  const hostOwed =
    take >= 0 && owedIn(snapshot, all, take).includes(HOST_PARTICIPANT_ID);
  if (hostOwed && options.hostKeeper.error !== null) {
    return {
      status: "failed",
      code: "keeper_error",
      reason: "Your own recording did not finish saving.",
    };
  }
  if (isLive(snapshot)) return waiting("Stop the take first.");
  if (take < 0) {
    return (snapshot.comments?.length ?? 0) > 0
      ? waiting("Wait for the live comments to reach the timeline.")
      : { status: "ready" };
  }
  if (!options.fetchedAfterStop || options.unsaved === null) {
    return waiting("Checking what has saved.");
  }
  if (!options.hostKeeper.settled) {
    return waiting("Finishing your own recording.");
  }
  const lacking = indexes.flatMap((index) =>
    owedIn(snapshot, all, index)
      .filter(
        (id) => !excused.has(id) && shortfall(snapshot, all, index, id) > 0,
      )
      .map((id) => ({ index, id })),
  );
  if (lacking.some((entry) => entry.id === HOST_PARTICIPANT_ID)) {
    return waiting("Saving your own recording.");
  }
  const connected = (id: string) =>
    snapshot.participants.find((p) => p.participant_id === id)?.connected ===
    true;
  if (lacking.some((entry) => connected(entry.id))) {
    return waiting("Saving everyone's recordings.");
  }
  if ((snapshot.comments?.length ?? 0) > 0) {
    return waiting("Wait for the live comments to reach the timeline.");
  }
  if (lacking.length > 0) {
    const people = Array.from(new Set(lacking.map((entry) => entry.id))).map(
      (id) => ({
        participant_id: id,
        name:
          snapshot.participants.find((p) => p.participant_id === id)
            ?.display_name || "a guest",
      }),
    );
    return {
      status: "lost",
      reason: `${people.map((p) => p.name).join(", ")} left before their recording saved.`,
      people,
    };
  }
  // The server's counts also cover what the client cannot see (a discarded take, a segment never reported).
  // What the excused people still owe is expected in them, so only the rest holds the end.
  const owedByExcused = indexes.flatMap((index) =>
    owedIn(snapshot, all, index)
      .filter((id) => excused.has(id))
      .map((id) => shortfall(snapshot, all, index, id)),
  );
  const { saving, stalled, takes } = options.unsaved;
  if (stalled > owedByExcused.reduce((sum, n) => sum + n, 0)) {
    return {
      status: "failed",
      code: "stalled",
      reason: "A recording never finished uploading and cannot be saved.",
    };
  }
  if (saving > 0) return waiting("The server is still saving a take.");
  if (takes > owedByExcused.filter((n) => n > 0).length) {
    return waiting("A take is not on the timeline yet.");
  }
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
  return {
    guests,
    needsConfirm: live || present.length > 0,
    title:
      guests > 0
        ? `End room for ${guests} ${plural(guests, "guest")}?`
        : "End room?",
    message: live
      ? "Recording stops and saves."
      : present.length > 0
        ? "Everyone in it is sent out."
        : "The room's links stop working.",
  };
}
