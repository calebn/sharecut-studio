import { useEffect, useRef } from "react";
import type { RecordSnapshot } from "./types";

type RoomToneControls = {
  captureReady: boolean;
  record: (countdownLeftMs?: number) => void;
};

/**
 * Start only a fresh round that names this device. The first snapshot of
 * each room seeds the observer without starting a capture.
 */
export function useRoomToneRound({
  snapshot,
  participantId,
  consented,
  roomTone,
}: {
  snapshot: RecordSnapshot | null;
  participantId: string | null;
  consented: boolean | null;
  roomTone: RoomToneControls;
}): void {
  const handled = useRef<{ sessionId: string; round: number } | null>(null);
  const sessionId = snapshot?.session_id;
  const round = snapshot?.room_tone?.round ?? 0;
  const named =
    participantId !== null &&
    (snapshot?.room_tone?.participant_ids.includes(participantId) ?? false);
  const countdownLeftMs = snapshot?.countdown_left_ms;
  const { captureReady, record } = roomTone;

  useEffect(() => {
    if (!sessionId) return;
    if (handled.current?.sessionId !== sessionId) {
      handled.current = { sessionId, round };
      return;
    }
    if (round <= handled.current.round) return;
    handled.current = { sessionId, round };
    if (countdownLeftMs !== 0 && named && consented === true && captureReady) {
      record(countdownLeftMs);
    }
  }, [
    sessionId,
    round,
    countdownLeftMs,
    named,
    consented,
    captureReady,
    record,
  ]);
}
