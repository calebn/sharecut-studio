import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { askConfirm } from "../feedback/ask";
import type { EndResult } from "../stage/hosts/shareFlowContext";
import {
  type EndRoomKeeper,
  type EndRoomOwed,
  type EndRoomReadiness,
  endRoomAsk,
  endRoomReadiness,
} from "./hostControls";
import { useRecordHostStore } from "./hostStore";
import type { RecordUploadStatus } from "./upload/transport";
import type { HostCommandOutcome } from "./useHostRoom";

export type EndRoomPhase =
  | "idle"
  | "confirming"
  | "stopping"
  | "saving"
  | "revoking"
  | "ended"
  | "failed";

/** Why the last attempt stopped: the recovery the person needs differs. */
export type EndRoomFailure =
  | "stop"
  | "unsaved"
  | "revoke"
  | "unknown"
  | "changed";

/** The live values the wait reads; the caller passes the room's current ones on every render. */
export type EndRoomLive = {
  segments: RecordUploadStatus["segments"] | null;
  /** The number of the status poll behind `segments`. */
  segmentsSeq: number;
  keeper: EndRoomKeeper;
};

export type EndRoomOptions = {
  live: EndRoomLive;
  /** Stops the take and says how it went. Calls the command, not the Stop button's own confirm. */
  stop: () => Promise<HostCommandOutcome>;
  /** Starts a status poll and returns its number; rows from it or a later poll postdate this call. */
  refreshSegments: () => number;
  /** The restorable revoke with its Undo toast. */
  endRoom: (sessionId: string) => Promise<EndResult>;
  /** The app's confirm dialog. */
  ask?: typeof askConfirm;
};

export const END_ROOM_COPY = {
  keep: "Keep room",
  action: "End room",
  stopFailed: "Couldn't stop the take. The room is still open.",
  unsaved: "A recording didn't save. Fix it in Record, then end the room.",
  revokeFailed: "Couldn't end the room. Your recording is saved. Try again.",
  changed: "The room changed while ending. It is still open.",
} as const;

type Run = {
  sessionId: string;
  cancelled: boolean;
  /** People the host agreed to end without. */
  excuse: string[];
  /** Re-evaluates the wait; set only while one is open. */
  wake: (() => void) | null;
};

type Verdict =
  | { kind: "ready" }
  | { kind: "cancelled" }
  | { kind: "failed"; reason: string; failure: EndRoomFailure }
  | { kind: "lost"; people: EndRoomOwed[] };

/**
 * End room: ask when a take is live or anyone is in the room, stop the take, wait until everything
 * the room is owed has landed, then revoke with Undo. Nothing is revoked on a timer, on unmount, or
 * on any result but a full pass of `endRoomReadiness` read at that moment.
 */
export function useEndRoom(options: EndRoomOptions) {
  const [phase, setPhase] = useState<EndRoomPhase>("idle");
  const [progress, setProgress] = useState<{
    saved: number;
    owed: number;
  } | null>(null);
  const [waitingOn, setWaitingOn] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failure, setFailure] = useState<EndRoomFailure | null>(null);
  const opts = useRef(options);
  useLayoutEffect(() => {
    opts.current = options;
  });
  const run = useRef<Run | null>(null);
  const mounted = useRef(true);
  // A revoke that failed after the confirm: the next tap goes straight to it.
  const resume = useRef<{ sessionId: string; excuse: string[] } | null>(null);

  const snapshot = useRecordHostStore((s) => s.snapshot);
  const ask = snapshot ? endRoomAsk(snapshot) : null;

  const show = useCallback((fn: () => void) => {
    if (mounted.current) fn();
  }, []);

  const check = useCallback(
    (current: Run, mark: number): EndRoomReadiness | "away" | "dropped" => {
      const store = useRecordHostStore.getState();
      if (store.snapshot?.session_id !== current.sessionId) return "away";
      if (store.dropped) return "dropped";
      const live = opts.current.live;
      return endRoomReadiness(store.snapshot, live.segments, {
        fetchedAfterStop: live.segmentsSeq >= mark,
        hostKeeper: live.keeper,
        excuse: current.excuse,
      });
    },
    [],
  );

  const waitForVerdict = useCallback(
    (current: Run, mark: number): Promise<Verdict> =>
      new Promise((resolve) => {
        const settle = (verdict: Verdict) => {
          current.wake = null;
          resolve(verdict);
        };
        current.wake = () => {
          if (current.cancelled) return settle({ kind: "cancelled" });
          const now = check(current, mark);
          if (now === "away") {
            return settle({
              kind: "failed",
              reason: END_ROOM_COPY.changed,
              failure: "changed",
            });
          }
          if (now === "dropped") {
            return show(() => setWaitingOn("Reconnecting to the room."));
          }
          switch (now.status) {
            case "ready":
              return settle({ kind: "ready" });
            case "waiting":
              return show(() => {
                setWaitingOn(now.reason);
                setProgress((was) =>
                  was?.saved === now.saved && was.owed === now.owed
                    ? was
                    : { saved: now.saved, owed: now.owed },
                );
              });
            case "lost":
              return settle({ kind: "lost", people: now.people });
            case "failed":
              return settle({
                kind: "failed",
                reason: END_ROOM_COPY.unsaved,
                failure: "unsaved",
              });
            case "unknown":
              return settle({
                kind: "failed",
                reason: now.reason,
                failure: "unknown",
              });
          }
        };
        current.wake();
      }),
    [check, show],
  );

  // The wait re-reads whenever the room's live values or the store change; no timer drives it.
  const { segments, segmentsSeq, keeper } = options.live;
  useEffect(() => {
    run.current?.wake?.();
  }, [segments, segmentsSeq, keeper.settled, keeper.error]);
  useEffect(
    () => useRecordHostStore.subscribe(() => run.current?.wake?.()),
    [],
  );

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      // Leaving abandons the wait. A revoke already sent is left to finish.
      if (run.current) run.current.cancelled = true;
      run.current?.wake?.();
    };
  }, []);

  useEffect(() => {
    if (phase !== "stopping" && phase !== "saving") return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);

  const fail = useCallback(
    (message: string, why: EndRoomFailure) =>
      show(() => {
        setPhase("failed");
        setError(message);
        setFailure(why);
        setProgress(null);
        setWaitingOn(null);
      }),
    [show],
  );

  const back = useCallback(
    () =>
      show(() => {
        setPhase("idle");
        setProgress(null);
        setWaitingOn(null);
      }),
    [show],
  );

  const end = useCallback(async () => {
    if (run.current) return;
    const store = useRecordHostStore.getState();
    const first = store.snapshot;
    if (!first) {
      fail(
        "Open the Record stage to check this room before ending it.",
        "unknown",
      );
      return;
    }
    const sessionId = first.session_id;
    const current: Run = {
      sessionId,
      cancelled: false,
      excuse: [],
      wake: null,
    };
    run.current = current;
    const confirm = opts.current.ask ?? askConfirm;
    setError(null);
    setFailure(null);
    try {
      const resumed =
        resume.current?.sessionId === sessionId ? resume.current : null;
      if (resumed) {
        current.excuse = resumed.excuse;
      } else {
        resume.current = null;
        const question = endRoomAsk(first);
        if (question.needsConfirm) {
          show(() => setPhase("confirming"));
          const yes = await confirm({
            title: question.title,
            message: question.message,
            keepLabel: END_ROOM_COPY.keep,
            actionLabel: END_ROOM_COPY.action,
            danger: true,
          });
          if (!yes || current.cancelled) return back();
        }
      }
      // The room may have changed while the dialog was open.
      const now = useRecordHostStore.getState().snapshot;
      if (now?.session_id !== sessionId) {
        return fail(END_ROOM_COPY.changed, "changed");
      }
      if (now.state === "recording" || now.state === "paused") {
        show(() => setPhase("stopping"));
        const result = await opts.current.stop();
        if (current.cancelled) return back();
        if (result.status !== "ok") {
          const why =
            result.status === "error" ? result.message : result.reason;
          return fail(`${END_ROOM_COPY.stopFailed} ${why}`.trim(), "stop");
        }
      }
      show(() => setPhase("saving"));
      const mark = opts.current.refreshSegments();
      for (;;) {
        const verdict = await waitForVerdict(current, mark);
        if (verdict.kind === "cancelled") return back();
        if (verdict.kind === "failed") {
          return fail(verdict.reason, verdict.failure);
        }
        if (verdict.kind === "lost") {
          const names = verdict.people.map((p) => p.name).join(" and ");
          show(() => setPhase("confirming"));
          const lose = await confirm({
            title: `End room without ${names}'s audio?`,
            message: `${names} left before their recording saved. Ending the room cannot bring it back.`,
            keepLabel: END_ROOM_COPY.keep,
            actionLabel: `End room and lose ${names}'s audio`,
            danger: true,
          });
          if (!lose || current.cancelled) return back();
          current.excuse = [
            ...current.excuse,
            ...verdict.people.map((p) => p.participant_id),
          ];
          show(() => setPhase("saving"));
          continue;
        }
        // Ready a moment ago: read the live values once more, in the tick that revokes.
        const last = check(current, mark);
        if (last === "away") {
          return fail(END_ROOM_COPY.changed, "changed");
        }
        if (last === "dropped" || last.status !== "ready") continue;
        show(() => setPhase("revoking"));
        const outcome = await opts.current.endRoom(sessionId);
        if (outcome.status === "ended") {
          resume.current = null;
          show(() => {
            setPhase("ended");
            setProgress(null);
            setWaitingOn(null);
          });
          return;
        }
        resume.current = { sessionId, excuse: current.excuse };
        const why =
          outcome.status === "refused" ? outcome.reason : outcome.message;
        return fail(`${END_ROOM_COPY.revokeFailed} ${why}`.trim(), "revoke");
      }
    } finally {
      if (run.current === current) run.current = null;
    }
  }, [back, check, fail, show, waitForVerdict]);

  /** Gives up the wait. The take stays stopped and the room stays open. */
  const cancel = useCallback(() => {
    const current = run.current;
    if (!current || phase === "stopping" || phase === "revoking") return;
    current.cancelled = true;
    resume.current = null;
    current.wake?.();
  }, [phase]);

  /** Dismisses a failure message. */
  const dismiss = useCallback(() => {
    if (run.current) return;
    setError(null);
    setFailure(null);
    setPhase((now) => (now === "failed" ? "idle" : now));
  }, []);

  return {
    phase,
    busy: phase !== "idle" && phase !== "failed" && phase !== "ended",
    guestCount: ask?.guests ?? 0,
    needsConfirm: ask?.needsConfirm ?? false,
    progress,
    waitingOn,
    error,
    failure,
    end,
    cancel,
    dismiss,
  };
}
