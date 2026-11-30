import { plural } from "../utils/format";
import { TAKE_REASON } from "./deviceSheet";
import { someoneAccepted } from "./hostRecording";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import {
  findCurrentTake,
  LOCAL_KEEPER_PENDING_COPY,
  type RecordRoomState,
  type RecordSnapshot,
} from "./types";
import type { RecordUploadStatus } from "./upload/transport";

/** The one take control each room state offers. */
export const TAKE_CONTROL = {
  lobby: { commandId: "record.start", label: "Start" },
  stopped: { commandId: "record.start", label: "Start" },
  recording: { commandId: "record.pause", label: "Pause" },
  paused: { commandId: "record.resume", label: "Resume" },
} as const satisfies Record<
  RecordRoomState,
  { commandId: string; label: string }
>;

/** A host Start blocker with its words. */
export type StartBlockerItem = {
  key: string;
  text: string;
};

export type LocalStartReadiness = {
  /** The host's local recording storage passed its preflight. */
  storageReady: boolean;
  /** Why the storage preflight failed, if it did. */
  storageError: string | null;
  capturingRoomTone: boolean;
  /** The host's own mic is off: this device has no storage or room tone to wait for. Absent counts as on. */
  hostMicOff?: boolean;
};

/**
 * Everything that keeps Start disabled, worded for the host. Server blockers
 * come first (who the room is waiting for), then this device's own readiness.
 */
export function startBlockerItems(
  snapshot: RecordSnapshot,
  local: LocalStartReadiness,
): StartBlockerItem[] {
  const items: StartBlockerItem[] = (snapshot.start_blockers ?? []).map(
    (blocker) =>
      blocker.code === "no_recorder"
        ? { key: "no_recorder", text: "Joining the room." }
        : {
            key: `consent:${blocker.participant_id}`,
            text: `Waiting for ${blocker.display_name || "a guest"} to accept recording.`,
          },
  );
  if (local.hostMicOff) {
    if (items.length === 0 && !someoneAccepted(snapshot)) {
      items.push({
        key: "nobody_recording",
        text: "Your mic is off. Start is available when a guest has accepted.",
      });
    }
    return items;
  }
  if (local.storageError) {
    items.push({ key: "storage", text: local.storageError });
  } else if (!local.storageReady) {
    items.push({ key: "storage", text: LOCAL_KEEPER_PENDING_COPY });
  }
  if (local.capturingRoomTone) {
    items.push({
      key: "room_tone",
      text: "Recording room tone. Start is available when it finishes.",
    });
  }
  return items;
}

/** Whether `record.land` can run now; when it cannot, the reason. */
export type LandGate = { enabled: true } | { enabled: false; reason: string };

/** Room state only: the server reports an empty land and lands each segment on its file ACK. */
export function landGate(snapshot: RecordSnapshot): LandGate {
  if (snapshot.take_index < 0) {
    return { enabled: false, reason: "Record a take first." };
  }
  if (snapshot.state === "recording" || snapshot.state === "paused") {
    return {
      enabled: false,
      reason: "Stop the take to land it on the timeline.",
    };
  }
  return { enabled: true };
}

export type EndGate = { enabled: true } | { enabled: false; reason: string };

type EndNoun = "room" | "session";

/**
 * Ending revokes the guests' links for good, so unsaved recordings and takes
 * not yet on the timeline would be stranded: End waits until each is landed.
 */
export function endGate(
  snapshot: RecordSnapshot,
  segments: RecordUploadStatus["segments"] | null,
  noun: EndNoun = "session",
): EndGate {
  if (snapshot.state === "recording" || snapshot.state === "paused") {
    return { enabled: false, reason: "Stop the take first." };
  }
  if (snapshot.take_index < 0) {
    return { enabled: true };
  }
  if (
    segments === null ||
    segments.length === 0 ||
    segments.some((row) => !row.landed)
  ) {
    return {
      enabled: false,
      reason: `Wait for every take to reach the timeline before ending the ${noun}.`,
    };
  }
  if ((snapshot.comments?.length ?? 0) > 0) {
    return {
      enabled: false,
      reason: `Wait for the live comments to reach the timeline before ending the ${noun}.`,
    };
  }
  return { enabled: true };
}

/** The host keeper as ending sees it: nothing more can be written, and finalizing did not fail. */
export type EndRoomKeeper = { settled: boolean; error: string | null };

export type EndRoomReadinessOptions = {
  /** A status poll that started after the stop was seen has answered. Without one the rows may predate the stop. */
  fetchedAfterStop: boolean;
  hostKeeper: EndRoomKeeper;
  /** Owed people the host chose to end without; their rows are no longer required. */
  excuse?: readonly string[];
};

export type EndRoomOwed = { participant_id: string; name: string };

export type EndRoomReadiness =
  | { status: "ready" }
  /** Something will settle on its own: keep waiting. `saved` of `owed` recordings are on the timeline. */
  | { status: "waiting"; reason: string; saved: number; owed: number }
  /** Nothing will fix this by waiting: a recording failed to land or never finished uploading. */
  | {
      status: "failed";
      code: "land_failed" | "keeper_error" | "stalled";
      reason: string;
    }
  /** Every owed person still connected has landed; these left with nothing landed and cannot land it now. */
  | {
      status: "lost";
      reason: string;
      people: EndRoomOwed[];
      saved: number;
      owed: number;
    }
  /** No snapshot, or a room state this build does not know: nothing is known about the room. */
  | { status: "unknown"; reason: string };

function landedRow(row: { landed?: boolean; land_failed?: boolean }): boolean {
  return row.landed === true && row.land_failed !== true;
}

/**
 * Whether the room can be revoked without stranding a take. Unlike `endGate`, it is built from who is
 * owed audio, not from the rows that happen to exist: a person who has not uploaded yet has no row, so
 * "every row landed" passes too early. A pass needs, for the current take, a landed row from every
 * consented participant; every row of an earlier take landed; the host's keeper settled with no error;
 * a status poll that began after the stop; no live comment waiting; and the server's own unlanded
 * counts, where the snapshot carries them, at zero. Call it with live values at the moment of the check.
 */
export function endRoomReadiness(
  snapshot: RecordSnapshot | null,
  rows: RecordUploadStatus["segments"] | null,
  options: EndRoomReadinessOptions,
): EndRoomReadiness {
  if (!snapshot || !(snapshot.state in TAKE_CONTROL)) {
    return { status: "unknown", reason: END_ROOM_UNCHECKED_REASON };
  }
  const all = rows ?? [];
  const failedRow = all.some((row) => row.land_failed === true);
  if (failedRow) {
    return {
      status: "failed",
      code: "land_failed",
      reason: "A recording did not reach the timeline.",
    };
  }
  const take = snapshot.take_index;
  const current = take >= 0 ? findCurrentTake(snapshot) : undefined;
  const excused = new Set(options.excuse ?? []);
  const hostOwed =
    take >= 0 &&
    (current
      ? current.consented_participant_ids.includes(HOST_PARTICIPANT_ID)
      : snapshot.participants.some(
          (person) =>
            person.participant_id === HOST_PARTICIPANT_ID &&
            person.consented === true,
        ));
  if (hostOwed && options.hostKeeper.error !== null) {
    return {
      status: "failed",
      code: "keeper_error",
      reason: "Your own recording did not finish saving.",
    };
  }
  const owedIds =
    take < 0
      ? []
      : Array.from(
          new Set(
            current
              ? [
                  ...current.consented_participant_ids,
                  ...Object.keys(current.segment_reports ?? {}),
                ]
              : snapshot.participants
                  .filter(
                    (person) => person.consented === true && !person.removed,
                  )
                  .map((person) => person.participant_id),
          ),
        ).filter(
          (id) =>
            !excused.has(id) &&
            !snapshot.participants.some(
              (person) => person.participant_id === id && person.removed,
            ),
        );
  const rowsOf = (id: string) =>
    all.filter((row) => row.take_index === take && row.participant_id === id);
  const reported = current?.segment_reports ?? {};
  const settled = (id: string) => {
    const mine = rowsOf(id);
    return (
      mine.length > 0 &&
      mine.length >= (reported[id] ?? 0) &&
      mine.every(landedRow)
    );
  };
  const owed = owedIds.length;
  const saved = owedIds.filter(settled).length;
  const waiting = (reason: string): EndRoomReadiness => ({
    status: "waiting",
    reason,
    saved,
    owed,
  });
  if (snapshot.state === "recording" || snapshot.state === "paused") {
    return waiting("Stop the take first.");
  }
  if (take >= 0 && !options.fetchedAfterStop) {
    return waiting("Checking what has saved.");
  }
  if (options.hostKeeper.settled === false) {
    return waiting("Finishing your own recording.");
  }
  const behind = all.filter((row) => row.take_index < take && !landedRow(row));
  if (behind.length > 0) {
    return waiting("An earlier take is still saving.");
  }
  const lacking = owedIds.filter((id) => !settled(id));
  const host = lacking.filter((id) => id === HOST_PARTICIPANT_ID);
  if (host.length > 0) {
    return waiting("Saving your own recording.");
  }
  const present = lacking.filter((id) => {
    const person = snapshot.participants.find((p) => p.participant_id === id);
    return person?.connected === true;
  });
  if (present.length > 0) {
    return waiting("Saving everyone's recordings.");
  }
  if (snapshot.unlanded_saving && snapshot.unlanded_saving > 0) {
    return waiting("The server is still saving a take.");
  }
  if ((snapshot.comments?.length ?? 0) > 0) {
    return waiting("Wait for the live comments to reach the timeline.");
  }
  if (lacking.length > 0) {
    const people = lacking.map((id) => ({
      participant_id: id,
      name:
        snapshot.participants.find((p) => p.participant_id === id)
          ?.display_name || "a guest",
    }));
    return {
      status: "lost",
      reason: `${people.map((p) => p.name).join(", ")} left before their recording saved.`,
      people,
      saved,
      owed,
    };
  }
  // A person who left with nothing saved also reads as stalled; once the host has chosen to end without them it says nothing more.
  if ((snapshot.unlanded_stalled ?? 0) > 0 && excused.size === 0) {
    return {
      status: "failed",
      code: "stalled",
      reason: "A recording never finished uploading and cannot be saved.",
    };
  }
  if (snapshot.unlanded_take === true && excused.size === 0) {
    return waiting("A take is not on the timeline yet.");
  }
  return { status: "ready" };
}

export type EndRoomAsk = {
  /** A take is recording or paused: ending stops and saves it. */
  live: boolean;
  /** Connected guests; producers and the host are not guests. */
  guests: number;
  /** Anyone connected who is not the host: they are sent out. */
  sentOut: number;
  needsConfirm: boolean;
  title: string;
  message: string;
};

/**
 * What End room asks before it acts, from the snapshot as it is at the click. A live or paused take
 * or anyone connected asks; an idle empty room ends on one tap.
 */
export function endRoomAsk(snapshot: RecordSnapshot): EndRoomAsk {
  const present = snapshot.participants.filter(
    (person) =>
      person.participant_id !== HOST_PARTICIPANT_ID &&
      person.connected &&
      !person.removed,
  );
  const guests = present.filter((person) => person.role === "guest").length;
  const live = snapshot.state === "recording" || snapshot.state === "paused";
  const title =
    guests > 0
      ? `End room for ${guests} ${plural(guests, "guest")}?`
      : "End room?";
  const message = live
    ? "Recording stops and saves."
    : present.length > 0
      ? "Everyone in it is sent out."
      : "The room's links stop working.";
  return {
    live,
    guests,
    sentOut: present.length,
    needsConfirm: live || present.length > 0,
    title,
    message,
  };
}

export const END_ROOM_UNCHECKED_REASON =
  "Open Record to check this room before ending it.";

type EndRoomCheck =
  | { kind: "blocked"; reason: string }
  | { kind: "ask"; names: string[] }
  | { kind: "now" };

/**
 * Invite's End room reads the host's snapshot. Without one, or with a state it
 * does not know, nothing is known about any room, so none can be ended. The
 * stage's own room follows the same gate as End session; another room has no
 * snapshot here and, like an idle one, ends at once with Undo.
 */
export function endRoomCheck(
  snapshot: RecordSnapshot | null,
  segments: RecordUploadStatus["segments"] | null,
  sessionId: string,
): EndRoomCheck {
  if (!snapshot || !(snapshot.state in TAKE_CONTROL)) {
    return { kind: "blocked", reason: END_ROOM_UNCHECKED_REASON };
  }
  if (snapshot.session_id !== sessionId) {
    return { kind: "now" };
  }
  const gate = endGate(snapshot, segments, "room");
  if (!gate.enabled) {
    return { kind: "blocked", reason: gate.reason };
  }
  const names = snapshot.participants
    .filter(
      (person) =>
        person.participant_id !== HOST_PARTICIPANT_ID &&
        person.connected &&
        !person.removed,
    )
    .map((person) => person.display_name);
  return names.length > 0 ? { kind: "ask", names } : { kind: "now" };
}

export function endRoomPrompt(names: readonly string[]): string {
  const named = names.filter((name) => name.trim() !== "");
  const shown = named.slice(0, 2);
  if (shown.length === 0) {
    return "End the room? Everyone in it is sent out.";
  }
  const list =
    named.length > shown.length
      ? `${shown.join(", ")} and others`
      : shown.join(" and ");
  const verb = named.length === 1 ? "is" : "are";
  return `End the room? ${list} ${verb} sent out.`;
}

type MoreRoomToneState = {
  state: RecordRoomState;
  noRecorder: boolean;
  noAcceptedGuest: boolean;
  roundLeftMs: number;
  hostCapturing: boolean;
};

/** Why the More sheet's Room tone cannot run now. A second round would restart every guest's capture. */
export function moreRoomToneReason(
  input: MoreRoomToneState,
): string | undefined {
  if (input.state === "recording" || input.state === "paused") {
    return TAKE_REASON;
  }
  if (input.noRecorder) {
    return "Room tone starts once someone has joined the room.";
  }
  if (input.noAcceptedGuest) {
    return "Room tone starts once a guest has accepted recording.";
  }
  if (input.roundLeftMs > 0) {
    return "Room tone is already recording.";
  }
  if (input.hostCapturing) {
    return "Your own room tone is recording.";
  }
  return undefined;
}

/** What is left of the guests' room-tone round. */
export function roomToneRoundLeftMs(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs: number,
): number {
  if (!snapshot.room_tone) {
    return 0;
  }
  return Math.max(
    0,
    (snapshot.countdown_left_ms ?? 0) - Math.max(0, elapsedSinceSnapshotMs),
  );
}
