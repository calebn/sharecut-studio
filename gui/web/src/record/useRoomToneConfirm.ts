import { useEffect, useRef } from "react";
import { type RoomToneSent, roomToneSentOf } from "./roomTone";
import type { RecordUploadTransport } from "./upload/transport";

export type RoomToneConfirmOutcome =
  | { kind: "saved" }
  | { kind: "failed" }
  | { kind: "sent"; sent: RoomToneSent };

const FAST_POLLS = 5;
const FAST_MS = 3000;
const SLOW_MS = 15_000;

/**
 * Asks the host's upload status whether the bed this device sent has landed,
 * only while the send reply left that undecided. Rows are matched by participant
 * and by the sent bytes' sha256, so an earlier bed never answers for this one.
 * A failed read never changes what is shown.
 */
export function useRoomToneConfirm(args: {
  sha256: string | null;
  transport: RecordUploadTransport | null;
  participantId: string | null;
  onOutcome: (outcome: RoomToneConfirmOutcome) => void;
}): void {
  const { sha256, transport, participantId } = args;
  const onOutcome = useRef(args.onOutcome);
  onOutcome.current = args.onOutcome;

  useEffect(() => {
    if (!sha256 || !transport || !participantId) {
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let busy = false;
    let polls = 0;

    const schedule = () => {
      clearTimeout(timer);
      if (controller.signal.aborted) {
        return;
      }
      const delay = polls < FAST_POLLS ? FAST_MS : SLOW_MS;
      polls += 1;
      timer = setTimeout(() => void poll(), delay);
    };

    const poll = async () => {
      if (busy || controller.signal.aborted) {
        return;
      }
      clearTimeout(timer);
      busy = true;
      let done = false;
      try {
        const remote = await transport.status(controller.signal);
        if (controller.signal.aborted) {
          return;
        }
        const row = remote.room_tone_status?.find(
          (candidate) =>
            candidate.participant_id === participantId &&
            candidate.file_sha256 === sha256,
        );
        const sent = roomToneSentOf(row?.land_conflict_reason);
        if (row?.landed && !row.land_failed) {
          done = true;
          onOutcome.current({ kind: "saved" });
        } else if (row?.land_failed && sent === "waiting") {
          done = true;
          onOutcome.current({ kind: "failed" });
        } else if (row && sent !== "waiting") {
          done = sent === "kept";
          onOutcome.current({ kind: "sent", sent });
        }
      } catch {
        // A read that fails leaves what the guest sees as it is.
      } finally {
        busy = false;
      }
      if (done) {
        controller.abort();
        return;
      }
      schedule();
    };

    const wake = () => {
      if (document.visibilityState === "hidden") {
        return;
      }
      void poll();
    };
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("online", wake);
    schedule();
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("online", wake);
    };
  }, [sha256, transport, participantId]);
}
