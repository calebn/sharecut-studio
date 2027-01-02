import { useCallback, useEffect, useRef, useState } from "react";
import { readStatus } from "./outage";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";

export type HostUploadPoll = {
  segments: RecordUploadStatus["segments"];
  /** The number of the poll whose answer `segments` holds; 0 before any has answered. */
  answeredSeq: number;
  /** Starts a poll now and returns its number: once `answeredSeq` reaches it, the rows are no older than this call. Null when no poll can run. */
  refresh: () => number | null;
  /** Changes when the poll stops, starts or moves to another transport, so a wait can tell its poll is gone. */
  owner: object;
};

/** The host's status rows, polled every 2 s, with a way to ask for a poll that postdates an event. */
export function useHostUploadPoll(
  transport: RecordUploadTransport | null,
  enabled: boolean,
): HostUploadPoll {
  const [view, setView] = useState<{
    owner: { enabled: boolean; transport: RecordUploadTransport | null };
    segments: RecordUploadStatus["segments"];
    answeredSeq: number;
  }>(() => ({ owner: { enabled, transport }, segments: [], answeredSeq: 0 }));
  if (view.owner.enabled !== enabled || view.owner.transport !== transport) {
    setView({
      owner: { enabled, transport },
      segments: enabled && transport ? view.segments : [],
      answeredSeq: view.answeredSeq,
    });
  }
  const owner = view.owner;
  const issued = useRef(0);
  const pollNow = useRef<(() => number) | null>(null);
  useEffect(() => {
    if (!enabled || !transport) {
      pollNow.current = null;
      return;
    }
    let cancelled = false;
    let unanswered = 0;
    const abort = new AbortController();
    const tick = (): number => {
      const seq = ++issued.current;
      unanswered += 1;
      void (async () => {
        try {
          const remote = await readStatus(transport, abort.signal);
          if (!cancelled) {
            setView((current) =>
              current.owner === owner && seq > current.answeredSeq
                ? { owner, segments: remote.segments, answeredSeq: seq }
                : current,
            );
          }
        } catch {
          // A failed poll keeps the last good snapshot; the next tick retries.
        } finally {
          unanswered -= 1;
        }
      })();
      return seq;
    };
    pollNow.current = tick;
    tick();
    const timer = window.setInterval(() => {
      if (unanswered === 0) tick();
    }, 2000);
    return () => {
      cancelled = true;
      abort.abort();
      pollNow.current = null;
      window.clearInterval(timer);
    };
  }, [enabled, transport, owner]);
  const refresh = useCallback(() => pollNow.current?.() ?? null, []);
  return {
    segments: view.segments,
    answeredSeq: view.answeredSeq,
    refresh,
    owner,
  };
}
