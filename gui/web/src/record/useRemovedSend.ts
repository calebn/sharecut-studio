import { useCallback, useEffect, useState } from "react";
import { isPermanentRejection } from "../utils/apiError";
import type { ByteSink } from "./keeper/store";
import type { RecordSnapshot } from "./types";
import { guestRecordUploadTransport } from "./upload/http";
import { sendRemovedAudio } from "./upload/removedSend";
import type { RemovedSeat } from "./useRecordSync";

const RETRY_MS = 4_000;
const CONFIRM_MS = 1_500;

export type RemovedSendPhase =
  /** Nothing to send, or not yet known: the ended page reads as before. */
  | { kind: "none" }
  | { kind: "sending"; percent: number }
  | { kind: "saved" }
  | { kind: "unsent" };

export type RemovedSend = {
  phase: RemovedSendPhase;
  /** Where this device's recordings are, which a reloaded page learns only here. */
  found: RecordedTakes | null;
  retry: () => void;
};

type RecordedTakes = { sessionId: string; lastTakeIndex: number };

/** The session and take of the last snapshot this page had. */
export function useLastSeenTake(
  snapshot: RecordSnapshot | null,
): RecordedTakes | null {
  const [seen, setSeen] = useState<RecordedTakes | null>(null);
  const sessionId = snapshot?.session_id;
  const takeIndex = snapshot?.take_index ?? -1;
  if (
    sessionId &&
    takeIndex >= 0 &&
    (seen?.sessionId !== sessionId || seen.lastTakeIndex !== takeIndex)
  ) {
    setSeen({ sessionId, lastTakeIndex: takeIndex });
  }
  return seen;
}

/**
 * Sends what a removed guest recorded before the removal, by itself, once
 * capture has settled. A failed pass is retried while the page stays open.
 */
export function useRemovedSend({
  token,
  seat,
  settled,
  sink,
}: {
  token: string;
  seat: RemovedSeat | null;
  settled: boolean;
  sink: ByteSink | null;
}): RemovedSend {
  const [phase, setPhase] = useState<RemovedSendPhase>({ kind: "none" });
  const [found, setFound] = useState<RemovedSend["found"]>(null);
  const [run, setRun] = useState(0);

  useEffect(() => {
    if (!seat || !settled || !sink) return;
    const abort = new AbortController();
    let timer: number | undefined;
    let running = false;
    const transport = guestRecordUploadTransport(
      token,
      seat.participantId,
      seat.lease,
    );
    const again = (ms: number) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void pass(), ms);
    };
    const pass = async () => {
      if (running || abort.signal.aborted) return;
      running = true;
      let first: number | null = null;
      try {
        const result = await sendRemovedAudio({
          sink,
          transport,
          participantId: seat.participantId,
          signal: abort.signal,
          watch: {
            onFiles: (next) => {
              setFound(next);
              setPhase((current) =>
                current.kind === "none"
                  ? { kind: "sending", percent: 0 }
                  : current,
              );
            },
            onProgress: (sent, total) => {
              first ??= sent;
              // A retry says it is sending only once something new gets through.
              const moved = sent > first;
              const percent = total > 0 ? Math.floor((sent * 100) / total) : 0;
              setPhase((current) =>
                current.kind === "unsent" && !moved
                  ? current
                  : { kind: "sending", percent },
              );
            },
          },
        });
        if (abort.signal.aborted) return;
        if (result === "pending") again(CONFIRM_MS);
        else setPhase({ kind: result });
      } catch (error) {
        if (abort.signal.aborted) return;
        if (isPermanentRejection(error)) {
          // The grant is over: End room, the link, or a day gone by.
          setPhase({ kind: "none" });
          return;
        }
        setPhase((current) =>
          current.kind === "none" ? current : { kind: "unsent" },
        );
        again(RETRY_MS);
      } finally {
        running = false;
      }
    };
    const online = () => again(0);
    window.addEventListener("online", online);
    void pass();
    return () => {
      abort.abort();
      window.clearTimeout(timer);
      window.removeEventListener("online", online);
    };
  }, [token, seat, settled, sink, run]);

  const retry = useCallback(() => {
    setPhase({ kind: "sending", percent: 0 });
    setRun((value) => value + 1);
  }, []);

  return { phase, found, retry };
}
