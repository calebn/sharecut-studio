import { useState } from "react";
import { PRE_ROLL_ANNOUNCEMENT } from "./preRollClock";
import type { RoomToneStatus } from "./roomTone";
import { ROOM_TONE_TOO_LOUD_COPY, ROOM_TONE_TOO_SHORT_COPY } from "./types";

export const ROOM_TONE_START_ANNOUNCEMENT =
  "Recording room tone, one minute, stay quiet";

const END_ANNOUNCEMENT: Partial<Record<RoomToneStatus, string>> = {
  recorded: "Room tone recorded",
  idle: "Room tone cancelled",
  skipped: "Room tone cancelled",
  too_short: ROOM_TONE_TOO_SHORT_COPY,
  too_loud: ROOM_TONE_TOO_LOUD_COPY,
  error: "Room tone failed",
};

/**
 * The one polite line when a room-tone take starts and the one when it ends,
 * is cancelled or comes out too short. The ticking countdown is never live.
 */
export function useRoomToneAnnouncement(
  status: RoomToneStatus,
): { text: string; seq: number } | null {
  const [observation, setObservation] = useState<{
    status: RoomToneStatus;
    line: { text: string; seq: number } | null;
  }>(() => ({ status, line: null }));
  if (observation.status !== status) {
    const text =
      status === "capturing"
        ? ROOM_TONE_START_ANNOUNCEMENT
        : observation.status === "capturing"
          ? END_ANNOUNCEMENT[status]
          : undefined;
    setObservation({
      status,
      line: text
        ? { text, seq: (observation.line?.seq ?? 0) + 1 }
        : observation.line,
    });
  }
  return observation.line;
}

/**
 * The one polite line when a "Quiet please" countdown opens, for a guest or a
 * producer (the host's tab speaks it from the command). Keyed on the round; a
 * round already in the first snapshot this page sees is not spoken, because
 * joining mid-count is not an event. The numerals are never live. Once the round
 * closes (the take started or the count was cancelled) the line leaves the page,
 * so it is not read again mid-take (#6510 REC-04).
 */
export function usePreRollAnnouncement(
  round: number | null,
  known: boolean,
): { text: string; seq: number } | null {
  const [observation, setObservation] = useState<{
    known: boolean;
    round: number | null;
    line: { text: string; seq: number } | null;
  }>(() => ({ known, round, line: null }));
  if (observation.known !== known || observation.round !== round) {
    const opened = observation.known && known && round !== null;
    setObservation({
      known,
      round,
      line: opened
        ? {
            text: PRE_ROLL_ANNOUNCEMENT,
            seq: (observation.line?.seq ?? 0) + 1,
          }
        : round === null
          ? null
          : observation.line,
    });
  }
  return observation.line;
}
