import { useState } from "react";
import {
  hostReconnectPauseCopyFromSnapshot,
  type RecordRoomState,
  type RecordSnapshot,
} from "./types";

export const TAKE_STARTED = "Recording started";
export const TAKE_PAUSED = "Recording paused";
export const TAKE_RESUMED = "Recording resumed";
export const TAKE_STOPPED = "Recording stopped";

/** Who the page speaks to; null for someone who isn't in the room, who hears nothing of the take. */
export type TakeListener = "host" | "guest" | "producer" | null;

type Observation = {
  room: string | null;
  state: RecordRoomState | null;
  take: number | null;
  recordingHere: boolean;
  line: { text: string; seq: number } | null;
  spoken: number;
  /** "Recording resumed" stands in for the device line, which would say the same a moment later. */
  resumeSaid: boolean;
};

function lineFor(
  before: Observation,
  snapshot: RecordSnapshot,
  listener: TakeListener,
  recordsHere: boolean,
): string | null {
  if (listener === null) return null;
  switch (snapshot.state) {
    case "recording":
      if (before.state === "paused" && before.take === snapshot.take_index) {
        return TAKE_RESUMED;
      }
      // Who records here hears the device line start.
      return recordsHere ? null : TAKE_STARTED;
    case "paused":
      // The host's page already says why it paused.
      return listener === "host" && hostReconnectPauseCopyFromSnapshot(snapshot)
        ? null
        : TAKE_PAUSED;
    case "stopped":
      return before.state === "lobby" ? null : TAKE_STOPPED;
    case "lobby":
      return null;
  }
}

function observe(
  before: Observation,
  snapshot: RecordSnapshot | null,
  listener: TakeListener,
  recordingHere: boolean,
  recordsHere: boolean,
): Observation {
  const went = before.recordingHere && !recordingHere;
  if (
    !snapshot ||
    (snapshot.session_id === before.room && snapshot.state === before.state)
  ) {
    return {
      ...before,
      take: snapshot?.take_index ?? before.take,
      recordingHere,
      resumeSaid: before.resumeSaid && !went,
    };
  }
  const seen = {
    room: snapshot.session_id,
    state: snapshot.state,
    take: snapshot.take_index,
    recordingHere,
    spoken: before.spoken,
  };
  if (snapshot.session_id !== before.room) {
    return { ...seen, line: null, resumeSaid: false };
  }
  const text = lineFor(before, snapshot, listener, recordsHere);
  return {
    ...seen,
    // A line that the room has moved on from is not left to be read.
    line: text ? { text, seq: before.spoken + 1 } : null,
    spoken: before.spoken + (text ? 1 : 0),
    resumeSaid:
      snapshot.state === "recording"
        ? text === TAKE_RESUMED
        : before.resumeSaid && recordingHere,
  };
}

/**
 * The one polite line when the take starts, pauses, resumes or stops. The state
 * the page first finds, or finds again after a reconnect, is not an event.
 * `recordsHere` is whether this page records a microphone in a take, `recordingHere` whether it
 * does now. `deviceLine` is whether `LOCAL_KEEPER_COPY` may stand beside the line.
 */
export function useTakeAnnouncement(
  snapshot: RecordSnapshot | null,
  listener: TakeListener,
  recordingHere: boolean,
  recordsHere: boolean,
): { line: { text: string; seq: number } | null; deviceLine: boolean } {
  const [seen, setSeen] = useState<Observation>({
    room: null,
    state: null,
    take: null,
    recordingHere: false,
    line: null,
    spoken: 0,
    resumeSaid: false,
  });
  if (
    seen.recordingHere !== recordingHere ||
    (snapshot &&
      (seen.room !== snapshot.session_id ||
        seen.state !== snapshot.state ||
        seen.take !== snapshot.take_index))
  ) {
    setSeen(observe(seen, snapshot, listener, recordingHere, recordsHere));
  }
  return {
    line: seen.line,
    deviceLine: recordingHere && seen.state === "recording" && !seen.resumeSaid,
  };
}
