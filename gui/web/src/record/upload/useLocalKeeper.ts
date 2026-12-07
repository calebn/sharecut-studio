import { useRef, useState } from "react";
import { useTriggerEffect } from "../../hooks/useTriggerEffect";
import type { ByteSink } from "../keeper/store";
import { type LocalTake, scanLocalTakes } from "./recovery";

/**
 * `unknown` while the device has not been read, `unreadable` once the read and
 * its retry both threw. `read` lists each take that holds audio; a take with
 * none is absent, and `found` is true while any WAV is still on the device.
 * A take with no audio is absent only for a read that began once capture had
 * settled: the keeper may not have written it before.
 */
export type LocalKeeper =
  | { kind: "unknown" }
  | { kind: "unreadable" }
  | {
      kind: "read";
      found: boolean;
      /** Capture had settled when this read began, so a take absent here recorded nothing. */
      settled: boolean;
      takes: ReadonlyMap<number, LocalTake>;
    };

const UNKNOWN: LocalKeeper = { kind: "unknown" };
const UNREADABLE: LocalKeeper = { kind: "unreadable" };

/** Segments with audio across every take, or null until the device has been read. */
export function localSegmentTotal(local: LocalKeeper): number | null {
  if (local.kind !== "read") return null;
  let total = 0;
  for (const take of local.takes.values()) total += take.segments;
  return total;
}

/**
 * What can change the device scan after an upload pass: a segment's
 * acknowledgement, and its landing, which is when the WAV is reclaimed and the
 * device stops holding unsent audio.
 */
export function acksRecheckKey(
  takes: ReadonlyMap<
    number,
    { segments: number; acked: boolean; landed: boolean }
  >,
): string {
  return [...takes]
    .map(([take, ack]) => `${take}.${ack.segments}.${ack.acked}.${ack.landed}`)
    .join(",");
}

const RETRY_AFTER_MS = 2000;

export const SCAN_TIMEOUT_MS = 5000;

function scanWithin(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  takeIndex: number,
) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const result = new Promise<ReadonlyMap<number, LocalTake> | null>(
    (resolve) => {
      timer = setTimeout(() => resolve(null), SCAN_TIMEOUT_MS);
      scanLocalTakes(sink, sessionId, participantId, takeIndex).then(
        resolve,
        () => resolve(null),
      );
    },
  );
  return { result, cancel: () => clearTimeout(timer) };
}

/**
 * What this participant's device holds per take, read from the sink (so it
 * survives a reload). `unknown` while the check is pending or fails, and for a
 * different session or participant than the last answer. A new take or a change
 * of capture settling drops the answer, so a read from before it never speaks
 * for the take that follows. `recheck` changes when the answer may have
 * changed (a run finished). A failed scan is tried once more after a short
 * delay for each `recheck` value.
 */
export function useLocalKeeper(args: {
  sink: ByteSink | null;
  sessionId: string | null;
  participantId: string | null;
  takeIndex: number | null;
  settled: boolean;
  recheck: unknown;
}): LocalKeeper {
  const { sink, sessionId, participantId, takeIndex, settled, recheck } = args;
  const [answer, setAnswer] = useState<{
    sink: ByteSink;
    sessionId: string;
    participantId: string;
    keeper: LocalKeeper;
  } | null>(null);

  const [asked, setAsked] = useState({ takeIndex, settled });
  if (asked.takeIndex !== takeIndex || asked.settled !== settled) {
    setAsked({ takeIndex, settled });
    setAnswer(null);
  }

  const [retry, setRetry] = useState(0);
  const retriedFor = useRef<unknown>(null);
  const unreadableFor = useRef<{
    sink: ByteSink;
    sessionId: string;
    participantId: string;
    takeIndex: number;
  } | null>(null);

  useTriggerEffect(() => {
    if (!sink || !sessionId || !participantId || takeIndex === null) {
      return;
    }
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const scan = scanWithin(sink, sessionId, participantId, takeIndex);
    void scan.result.then((takes) => {
      scan.cancel();
      if (!live) return;
      const retried = retriedFor.current === recheck;
      const stillUnreadable =
        unreadableFor.current?.sink === sink &&
        unreadableFor.current.sessionId === sessionId &&
        unreadableFor.current.participantId === participantId &&
        unreadableFor.current.takeIndex === takeIndex;
      const unreadable = takes === null && (retried || stillUnreadable);
      unreadableFor.current = unreadable
        ? { sink, sessionId, participantId, takeIndex }
        : null;
      setAnswer({
        sink,
        sessionId,
        participantId,
        keeper: takes
          ? {
              kind: "read",
              settled,
              found: [...takes.values()].some((take) => take.unsent),
              takes,
            }
          : unreadable
            ? UNREADABLE
            : UNKNOWN,
      });
      if (takes === null && !retried) {
        retriedFor.current = recheck;
        timer = setTimeout(
          () => setRetry((count) => count + 1),
          RETRY_AFTER_MS,
        );
      }
    });
    return () => {
      live = false;
      clearTimeout(timer);
      scan.cancel();
    };
  }, [sink, sessionId, participantId, takeIndex, settled, recheck, retry]);

  return answer !== null &&
    answer.sink === sink &&
    answer.sessionId === sessionId &&
    answer.participantId === participantId
    ? answer.keeper
    : UNKNOWN;
}
