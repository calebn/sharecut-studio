import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { answerQuestion, askConfirm, useAskStore } from "../feedback/ask";
import type { EndResult } from "../stage/hosts/shareFlowContext";
import {
  type EndRoomFailureCode,
  type EndRoomKeeper,
  type EndRoomOwed,
  type EndUnsaved,
  type EndUnsavedRead,
  type Excused,
  endRoomAsk,
  endRoomReadiness,
  excuseOf,
  isLive,
  presentIds,
  pruneExcuse,
} from "./endRoom";
import { videoMissing, videoMissingQuestion } from "./endRoomVideo";
import { END_ROOM_UNCHECKED_REASON } from "./hostControls";
import { useRecordHostStore } from "./hostStore";
import type { RecordSnapshot } from "./types";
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
  refreshSegments: () => number | null;
  /** Reads the session's state from the server: its unsaved counts, or that the room can no longer be read. Throws when the server is out of reach. */
  fetchUnsaved: (sessionId: string) => Promise<EndUnsavedRead>;
  /** The restorable revoke with its Undo toast; null where the room has no way to end. */
  endRoom: ((sessionId: string) => Promise<EndResult>) | null;
  /** Why the room cannot be ended right now (an Undo is open, a link change is running), read as End is tapped: the take is not stopped for an end the revoke would refuse. */
  blocked?: () => string | null;
  ask?: typeof askConfirm;
  /** How long a guest must stay gone before the missing-audio confirmation; a dropped socket often returns. */
  lostGraceMs?: number;
  /** How long a state read may take before the end fails and the room stays open. */
  readTimeoutMs?: number;
};

const LOST_GRACE_MS = 5000;
/** How long guests' pages and this one get, once all audio is saved, to send the end of the last take's video. */
const VIDEO_GRACE_MS = 5000;
const READ_TIMEOUT_MS = 20000;

export const END_ROOM_COPY = {
  keep: "Keep room",
  action: "End room",
  stopFailed: "Couldn't stop the take. The room is still open.",
  revokeFailed: "Couldn't end the room. Your recording is saved. Try again.",
  changed: "The room changed while ending. It is still open.",
  unchecked: "Couldn't check what has saved. The room is still open.",
} as const;

const FAILURE_COPY: Record<EndRoomFailureCode, string> = {
  land_failed: "A recording didn't save. Fix it in Record, then end the room.",
  keeper_error:
    "Your own recording didn't finish saving. Recover it in Record, then end the room.",
  stalled:
    "A recording stopped uploading and can't be saved. Check Record, then end the room.",
};

type Run = {
  sessionId: string;
  cancelled: boolean;
  /** The title of the dialog this run has open, so Cancel can close it. */
  asking: string | null;
  excuse: Excused[];
  agreed: string[];
  takeIndex: number;
  /** From a state read that began after the stop; null until one answers. */
  unsaved: EndUnsaved | null;
  fetching: boolean;
  /** The server cannot say what is saved: no waiting will change that. */
  unreadable: boolean;
  endRoom: (sessionId: string) => Promise<EndResult>;
  /** Re-evaluates the wait; set only while one is open. */
  wake: (() => void) | null;
};

type Verdict =
  | { kind: "ready" }
  | { kind: "cancelled" }
  | { kind: "failed"; reason: string }
  | { kind: "lost"; people: EndRoomOwed[] };

/** Where a failed revoke left things, so the next tap goes straight to it unless the room has changed. */
type Resume = {
  sessionId: string;
  excuse: Excused[];
  /** Who was in the room when the host agreed to end it. */
  agreed: string[];
  takeIndex: number;
};

type Step = "go" | "done";

/** Waits `ms`, or until `isOver` on a change in the room, or the run's cancel. */
function waitUpTo(
  current: Run,
  ms: number,
  isOver: () => boolean = () => false,
): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      current.wake = null;
      resolve();
    };
    const timer = setTimeout(done, ms);
    current.wake = () => {
      if (current.cancelled || isOver()) done();
    };
    current.wake();
  });
}

/** Closes the dialog this run has open, answering No. */
function closeAsk(current: Run) {
  const open = useAskStore.getState().pending;
  if (open && open.question.title === current.asking) {
    answerQuestion(open.id, false);
  }
}

/**
 * End room: ask when a take is live or anyone is in the room, stop the take, wait until everything
 * the room is owed has landed, then revoke with Undo. Nothing is revoked on a timer, on unmount, or
 * on any result but a full pass of `endRoomReadiness` read in the moment of the revoke.
 */
export function useEndRoom(options: EndRoomOptions) {
  const [phase, setPhase] = useState<EndRoomPhase>("idle");
  const [error, setError] = useState<string | null>(null);
  const opts = useRef(options);
  useLayoutEffect(() => {
    opts.current = options;
  });
  const run = useRef<Run | null>(null);
  const mounted = useRef(true);
  const resume = useRef<Resume | null>(null);

  const show = useCallback((fn: () => void) => {
    if (mounted.current) fn();
  }, []);

  const finish = useCallback(
    (to: EndRoomPhase, message: string | null = null): Step => {
      show(() => {
        setPhase(to);
        setError(message);
      });
      return "done";
    },
    [show],
  );
  const back = useCallback(() => finish("idle"), [finish]);
  const fail = useCallback(
    (message: string) => finish("failed", message),
    [finish],
  );

  /** The verdict in this moment, or null to keep waiting. */
  const verdictOf = useCallback(
    (current: Run, mark: number): Verdict | null => {
      if (current.cancelled) return { kind: "cancelled" };
      const store = useRecordHostStore.getState();
      if (store.snapshot?.session_id !== current.sessionId) {
        return { kind: "failed", reason: END_ROOM_COPY.changed };
      }
      current.excuse = pruneExcuse(store.snapshot, current.excuse);
      if (store.dropped) return null;
      const { live } = opts.current;
      const now = endRoomReadiness(store.snapshot, live.segments, {
        fetchedAfterStop: live.segmentsSeq >= mark,
        hostKeeper: live.keeper,
        unsaved: current.unsaved,
        excuse: current.excuse.map((entry) => entry.id),
      });
      switch (now.status) {
        case "ready":
          return { kind: "ready" };
        case "lost":
          return { kind: "lost", people: now.people };
        case "failed":
          return { kind: "failed", reason: FAILURE_COPY[now.code] };
        case "unknown":
          return { kind: "failed", reason: now.reason };
        default:
          return current.unreadable
            ? { kind: "failed", reason: END_ROOM_COPY.unchecked }
            : null;
      }
    },
    [],
  );

  /** One state read for this run; a failed call leaves the last counts and is tried again on the next poll. */
  const readUnsaved = useCallback(async (current: Run) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<"timeout">((resolve) => {
      timer = setTimeout(
        () => resolve("timeout"),
        opts.current.readTimeoutMs ?? READ_TIMEOUT_MS,
      );
    });
    const read = await Promise.race([
      opts.current.fetchUnsaved(current.sessionId).catch(() => null),
      timeout,
    ]);
    clearTimeout(timer);
    if (current.cancelled || !read) return;
    if (read === "timeout") {
      current.unreadable = true;
      return;
    }
    if (read.kind === "gone") {
      current.unreadable = true;
    } else {
      current.unreadable = false;
      current.unsaved = read.unsaved;
    }
  }, []);

  const refetchUnsaved = useCallback(
    (current: Run) => {
      if (current.fetching || current.cancelled) return;
      current.fetching = true;
      void readUnsaved(current).then(() => {
        current.fetching = false;
        current.wake?.();
      });
    },
    [readUnsaved],
  );

  const waitForVerdict = useCallback(
    (current: Run, mark: number): Promise<Verdict> =>
      new Promise((resolve) => {
        current.wake = () => {
          const verdict = verdictOf(current, mark);
          if (!verdict) return;
          current.wake = null;
          resolve(verdict);
        };
        current.wake();
      }),
    [verdictOf],
  );

  // The wait re-reads whenever the room's live values or the store change; no timer drives it.
  const { segments, segmentsSeq, keeper } = options.live;
  useEffect(() => {
    const current = run.current;
    if (current?.wake) {
      refetchUnsaved(current);
      current.wake();
    }
  }, [segments, segmentsSeq, keeper.settled, keeper.error, refetchUnsaved]);
  useEffect(
    () => useRecordHostStore.subscribe(() => run.current?.wake?.()),
    [],
  );

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const current = run.current;
      if (current) {
        current.cancelled = true;
        closeAsk(current);
      }
      current?.wake?.();
    };
  }, []);

  // An ended room that is live again (Undo) can be ended again.
  useEffect(() => {
    if (phase !== "ended") return;
    return useRecordHostStore.subscribe((state) => {
      if (state.snapshot && state.endedSessionId === null) setPhase("idle");
    });
  }, [phase]);

  useEffect(() => {
    if (phase !== "stopping" && phase !== "saving") return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);

  const askYesNo = useCallback(
    async (
      current: Run,
      question: Parameters<typeof askConfirm>[0],
    ): Promise<boolean> => {
      current.asking = question.title;
      show(() => setPhase("confirming"));
      const yes = await (opts.current.ask ?? askConfirm)(question);
      current.asking = null;
      return yes && !current.cancelled;
    },
    [show],
  );

  /** Asks unless one tap is enough, or a failed revoke's retry finds the room as the host last agreed to it. */
  const confirmStep = useCallback(
    async (current: Run, first: RecordSnapshot): Promise<Step> => {
      const before = resume.current;
      resume.current = null;
      const unchanged =
        before?.sessionId === first.session_id &&
        before.takeIndex === first.take_index &&
        !isLive(first) &&
        presentIds(first).every((id) => before.agreed.includes(id));
      if (unchanged) {
        // The first verdict of the wait prunes it against the room as it is then.
        current.excuse = before.excuse;
        current.agreed = before.agreed;
        current.takeIndex = before.takeIndex;
        return "go";
      }
      current.agreed = presentIds(first);
      current.takeIndex = first.take_index;
      const question = endRoomAsk(first);
      if (!question.needsConfirm) return "go";
      const yes = await askYesNo(current, {
        title: question.title,
        message: question.message,
        keepLabel: END_ROOM_COPY.keep,
        actionLabel: END_ROOM_COPY.action,
        danger: true,
      });
      return yes ? "go" : back();
    },
    [askYesNo, back],
  );

  const stopStep = useCallback(
    async (current: Run): Promise<Step> => {
      const now = useRecordHostStore.getState().snapshot;
      if (now?.session_id !== current.sessionId) {
        return fail(END_ROOM_COPY.changed);
      }
      if (now.state !== "recording" && now.state !== "paused") return "go";
      show(() => setPhase("stopping"));
      const result = await opts.current.stop();
      if (current.cancelled) return back();
      if (result.status === "ok") return "go";
      const why = result.status === "error" ? result.message : result.reason;
      return fail(`${END_ROOM_COPY.stopFailed} ${why}`.trim());
    },
    [back, fail, show],
  );

  /** Ending closes the guests' links, so what is left of their video would stay on their devices. */
  const confirmVideoStep = useCallback(
    async (current: Run): Promise<Step> => {
      const missing = () =>
        videoMissing(useRecordHostStore.getState().snapshot);
      // The host's own needs no question: the server keeps what it has (#6042).
      const saving = () => useRecordHostStore.getState().hostVideo.saving;
      await waitUpTo(
        current,
        VIDEO_GRACE_MS,
        () => missing().length === 0 && !saving(),
      );
      if (current.cancelled) return back();
      const question = videoMissingQuestion(missing());
      if (!question) return "go";
      const confirmed = await askYesNo(current, {
        ...question,
        keepLabel: END_ROOM_COPY.keep,
        danger: true,
      });
      return confirmed ? "go" : back();
    },
    [askYesNo, back],
  );

  const confirmMissingAudioStep = useCallback(
    async (current: Run, people: EndRoomOwed[]): Promise<Step> => {
      const names = people.map((p) => p.name).join(" and ");
      const asked = useRecordHostStore.getState().snapshot;
      const ids = people.map((p) => p.participant_id);
      const confirmed = await askYesNo(current, {
        title: `End room with ${names}'s audio still missing?`,
        message: `Studio hasn't received all of ${names}'s audio yet. They may still have a local copy to send later using a recovery link.`,
        keepLabel: END_ROOM_COPY.keep,
        actionLabel: "End room with audio still missing",
        danger: true,
      });
      if (!confirmed) return back();
      current.excuse = [
        ...current.excuse,
        ...(asked
          ? excuseOf(asked, ids)
          : ids.map((id) => ({ id, connectedAtMs: null }))),
      ];
      show(() => setPhase("saving"));
      return "go";
    },
    [askYesNo, back, show],
  );

  /** One more state read, then the readiness check in the same tick as the revoke. */
  const revokeStep = useCallback(
    async (current: Run, mark: number): Promise<Step | "again"> => {
      current.unsaved = null;
      await readUnsaved(current);
      const last = verdictOf(current, mark);
      if (last?.kind === "cancelled") return back();
      if (last?.kind === "failed") return fail(last.reason);
      if (last?.kind !== "ready") return "again";
      show(() => setPhase("revoking"));
      const outcome = await current.endRoom(current.sessionId);
      if (outcome.status === "ended") return finish("ended");
      resume.current = {
        sessionId: current.sessionId,
        excuse: current.excuse,
        agreed: current.agreed,
        takeIndex: current.takeIndex,
      };
      const why =
        outcome.status === "refused" ? outcome.reason : outcome.message;
      return fail(`${END_ROOM_COPY.revokeFailed} ${why}`.trim());
    },
    [back, fail, finish, readUnsaved, show, verdictOf],
  );

  /** True when the same people are still gone after a grace, so a socket drop that comes back asks nothing. */
  const stillLost = useCallback(
    async (current: Run, mark: number, people: EndRoomOwed[]) => {
      await waitUpTo(current, opts.current.lostGraceMs ?? LOST_GRACE_MS);
      const again = verdictOf(current, mark);
      if (again?.kind === "cancelled") return false;
      return (
        again?.kind === "lost" &&
        again.people.map((p) => p.participant_id).join() ===
          people.map((p) => p.participant_id).join()
      );
    },
    [verdictOf],
  );

  const saveStep = useCallback(
    async (current: Run): Promise<Step> => {
      show(() => setPhase("saving"));
      const mark = opts.current.refreshSegments();
      if (mark === null) return fail(END_ROOM_COPY.unchecked);
      current.unsaved = null;
      refetchUnsaved(current);
      let videoAgreed = false;
      for (;;) {
        const verdict = await waitForVerdict(current, mark);
        if (verdict.kind === "cancelled") return back();
        if (verdict.kind === "failed") return fail(verdict.reason);
        if (verdict.kind === "lost") {
          if (!(await stillLost(current, mark, verdict.people))) continue;
          if (
            (await confirmMissingAudioStep(current, verdict.people)) === "done"
          ) {
            return "done";
          }
          continue;
        }
        if (!videoAgreed) {
          if ((await confirmVideoStep(current)) === "done") return "done";
          videoAgreed = true;
          show(() => setPhase("saving"));
        }
        const step = await revokeStep(current, mark);
        if (step !== "again") return step;
      }
    },
    [
      back,
      fail,
      confirmMissingAudioStep,
      confirmVideoStep,
      refetchUnsaved,
      stillLost,
      revokeStep,
      show,
      waitForVerdict,
    ],
  );

  const end = useCallback(async () => {
    const endRoom = opts.current.endRoom;
    if (run.current || !endRoom) return;
    const blocked = opts.current.blocked?.() ?? null;
    if (blocked) {
      fail(blocked);
      return;
    }
    const first = useRecordHostStore.getState().snapshot;
    if (!first) {
      fail(END_ROOM_UNCHECKED_REASON);
      return;
    }
    const current: Run = {
      sessionId: first.session_id,
      cancelled: false,
      asking: null,
      excuse: [],
      agreed: [],
      takeIndex: first.take_index,
      unsaved: null,
      fetching: false,
      unreadable: false,
      endRoom,
      wake: null,
    };
    run.current = current;
    useRecordHostStore.getState().setEndingRoom(true);
    setError(null);
    try {
      if ((await confirmStep(current, first)) === "done") return;
      if ((await stopStep(current)) === "done") return;
      await saveStep(current);
    } finally {
      if (run.current === current) run.current = null;
      useRecordHostStore.getState().setEndingRoom(false);
    }
  }, [confirmStep, fail, saveStep, stopStep]);

  const cancel = useCallback(() => {
    const current = run.current;
    if (!current || phase === "stopping" || phase === "revoking") return;
    current.cancelled = true;
    closeAsk(current);
    current.wake?.();
  }, [phase]);

  const dismiss = useCallback(() => {
    if (run.current) return;
    setError(null);
    setPhase((now) => (now === "failed" ? "idle" : now));
  }, []);

  return { phase, error, end, cancel, dismiss };
}
