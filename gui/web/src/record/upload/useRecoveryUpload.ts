import {
  type SetStateAction,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useMountedRef } from "../../hooks/useMountedRef";
import { useSingleFlight } from "../../hooks/useSingleFlight";
import { errorMessage, isAbortError } from "../../utils/apiError";
import { createKeeperReclaimTracker } from "../keeper/reclaim";
import type { ByteSink } from "../keeper/store";
import type { RecordRecoveryBootstrap } from "../recordBootstrap";
import { type TakeShortfall, takeShortfalls } from "../recoveryShortfall";
import type { SegmentAckRow } from "../saveStatus";
import {
  guestRecordUploadTransport,
  isPermanentUploadRefusal,
  isTransientUploadFailure,
} from "./http";
import { downloadLocalKeepers } from "./recovery";
import { ROOM_TONE_SEGMENT, useKeeperSink } from "./recoveryEvidence";
import {
  type RecoveryPassState,
  type RecoveryPhase,
  runRecoveryUploadPass,
} from "./runRecoveryUploadPass";
import type { RecordUploadTransport } from "./transport";

export type { RecoveryPhase };

export type RecoveryUploadState = RecoveryPassState & {
  downloadBusy: boolean;
  downloadError: string | null;
  downloadNotice: string | null;
};

export type RecoveryUploadControls = RecoveryUploadState & {
  /** Takes the host holds in full that still lack audio; empty unless saved. */
  shortfalls: TakeShortfall[];
  /** The one sink of this page, opened on first use. */
  openSink: () => Promise<ByteSink>;
  pause: () => void;
  resume: () => void;
  retry: () => void;
  downloadLocalCopy: () => void;
};

const YIELDS_TO_PAUSE: ReadonlySet<RecoveryPhase> = new Set([
  "sending",
  "verifying",
  "host-offline",
]);

const DEFAULT_OFFLINE_POLL_MS = 4000;
const DEFAULT_VERIFY_POLL_MS = 1500;

export type UseRecoveryUploadOptions = {
  sinkFactory?: () => Promise<ByteSink>;
  transport?: RecordUploadTransport;
  offlinePollMs?: number;
  verifyPollMs?: number;
};

export function useRecoveryUpload(
  bootstrap: RecordRecoveryBootstrap,
  token: string,
  options: UseRecoveryUploadOptions = {},
): RecoveryUploadControls {
  const {
    sinkFactory,
    transport: injectedTransport,
    offlinePollMs = DEFAULT_OFFLINE_POLL_MS,
    verifyPollMs = DEFAULT_VERIFY_POLL_MS,
  } = options;

  const mountedRef = useMountedRef();
  const { busy: downloadBusy, run: runDownload } = useSingleFlight();
  const reclaimTracker = useRef(createKeeperReclaimTracker());
  const maxTakeRef = useRef<number>(
    bootstrap.takes.reduce((max, take) => Math.max(max, take.take_index), -1),
  );
  const discardedTakes = useRef(new Set<number>());
  const abortRef = useRef<AbortController | null>(null);
  const pausedRef = useRef(false);

  const [runNonce, setRunNonce] = useState(0);
  const [downloadFeedback, setDownloadFeedback] = useState<{
    error: string | null;
    notice: string | null;
  }>({ error: null, notice: null });

  const [state, setState] = useState<RecoveryPassState>(() => ({
    phase: bootstrap.takes.length === 0 ? "no-takes" : "waiting-connection",
    sentBytes: 0,
    totalBytes: 0,
    etaSeconds: null,
    hasLocalCopy: false,
    localSegmentCount: 0,
    localSegments: [],
    errorDetail: null,
  }));
  // Room tone has no scan: assume it is here until a read finds none.
  const [roomTone, setRoomTone] = useState(true);

  // Status rows fetched for this bootstrap; a new bootstrap starts from its own rows.
  const [fetchedRows, setFetchedRows] = useState<{
    from: readonly SegmentAckRow[];
    rows: readonly SegmentAckRow[];
  } | null>(null);
  const knownRows =
    fetchedRows?.from === bootstrap.uploads.segments
      ? fetchedRows.rows
      : bootstrap.uploads.segments;

  const transport = useMemo(
    () =>
      injectedTransport ??
      guestRecordUploadTransport(token, bootstrap.participant_id),
    [injectedTransport, token, bootstrap.participant_id],
  );

  const openSink = useKeeperSink(sinkFactory);
  const inventory = useMemo(
    () => ({ bootstrap, confirmedExclusions: new Set<string>() }),
    [bootstrap],
  );

  useEffect(() => {
    if (bootstrap.takes.length === 0) {
      setState((prev) =>
        prev.phase === "no-takes"
          ? prev
          : { ...prev, phase: "no-takes", etaSeconds: null, errorDetail: null },
      );
      return;
    }
    if (pausedRef.current) {
      return;
    }

    let cancelled = false;
    let pollTimer: number | undefined;
    const abort = new AbortController();
    abortRef.current = abort;

    /*
     * A run can still learn something after Pause. A phase that would keep it
     * going yields to the pause; one that ends it, as a file released does, wins.
     */
    const report = (next: SetStateAction<typeof state>) =>
      setState((prev) => {
        const value = typeof next === "function" ? next(prev) : next;
        return pausedRef.current && YIELDS_TO_PAUSE.has(value.phase)
          ? { ...value, phase: "paused", etaSeconds: null, errorDetail: null }
          : value;
      });

    const scheduleNext = (delayMs: number) => {
      if (cancelled || pausedRef.current) return;
      window.clearTimeout(pollTimer);
      pollTimer = window.setTimeout(() => {
        if (!cancelled && !pausedRef.current) {
          setRunNonce((n) => n + 1);
        }
      }, delayMs);
    };

    const failRun = (err: unknown) => {
      if (cancelled) return;
      if (isAbortError(err)) {
        if (pausedRef.current) {
          report((prev) => ({
            ...prev,
            phase: "paused",
            etaSeconds: null,
          }));
        }
        return;
      }
      if (isPermanentUploadRefusal(err)) {
        report((prev) => ({
          ...prev,
          phase: "link-ended",
          etaSeconds: null,
          errorDetail: null,
        }));
        return;
      }
      if (isTransientUploadFailure(err)) {
        report((prev) => ({
          ...prev,
          phase: "host-offline",
          etaSeconds: null,
          errorDetail: null,
        }));
        scheduleNext(offlinePollMs);
        return;
      }
      report((prev) => ({
        ...prev,
        phase: "error",
        etaSeconds: null,
        errorDetail: errorMessage(err, undefined, { guest: true }),
      }));
    };

    const onWindowOnline = () => {
      if (!cancelled && !pausedRef.current) {
        window.clearTimeout(pollTimer);
        setRunNonce((n) => n + 1);
      }
    };
    window.addEventListener("online", onWindowOnline);

    const bootstrapMaxTake = bootstrap.takes.reduce(
      (max, take) => Math.max(max, take.take_index),
      -1,
    );

    void runRecoveryUploadPass({
      ...inventory,
      bootstrapMaxTake,
      transport,
      openSink,
      offlinePollMs,
      verifyPollMs,
      abortSignal: abort.signal,
      reclaimTracker: reclaimTracker.current,
      maxTakeRef,
      discardedTakes: discardedTakes.current,
      pausedRef,
      isCancelled: () => cancelled,
      report,
      scheduleNext,
      failRun,
      onRoomTone: setRoomTone,
      onFetchedRows: (rows) =>
        setFetchedRows({ from: bootstrap.uploads.segments, rows }),
    });

    return () => {
      cancelled = true;
      abort.abort();
      window.clearTimeout(pollTimer);
      window.removeEventListener("online", onWindowOnline);
    };
  }, [
    bootstrap,
    inventory,
    transport,
    openSink,
    offlinePollMs,
    verifyPollMs,
    runNonce,
  ]);

  const pause = useCallback(() => {
    pausedRef.current = true;
    abortRef.current?.abort();
    setState((prev) => ({
      ...prev,
      phase: "paused",
      etaSeconds: null,
    }));
  }, []);

  const resume = useCallback(() => {
    pausedRef.current = false;
    setState((prev) => ({
      ...prev,
      phase: "waiting-connection",
      etaSeconds: null,
      errorDetail: null,
    }));
    setRunNonce((n) => n + 1);
  }, []);

  const retry = useCallback(() => {
    pausedRef.current = false;
    setState((prev) => ({
      ...prev,
      phase: "waiting-connection",
      etaSeconds: null,
      errorDetail: null,
    }));
    setRunNonce((n) => n + 1);
  }, []);

  const downloadLocalCopy = useCallback(() => {
    void runDownload(async () => {
      setDownloadFeedback({ error: null, notice: null });
      try {
        const sink = await openSink();
        const lastTake = Math.max(0, maxTakeRef.current);
        await downloadLocalKeepers(
          sink,
          bootstrap.session_id,
          bootstrap.participant_id,
          lastTake,
        );
        if (mountedRef.current) {
          setDownloadFeedback({
            error: null,
            notice: "Local copy download started. Check your downloads folder.",
          });
        }
      } catch (err) {
        if (mountedRef.current) {
          setDownloadFeedback({
            error: errorMessage(err, undefined, { guest: true }),
            notice: null,
          });
        }
      }
    });
  }, [
    runDownload,
    openSink,
    bootstrap.session_id,
    bootstrap.participant_id,
    mountedRef,
  ]);

  const shortfalls = useMemo(
    () =>
      state.phase === "saved"
        ? takeShortfalls(bootstrap.takes, knownRows, bootstrap.participant_id)
        : [],
    [state.phase, bootstrap.takes, knownRows, bootstrap.participant_id],
  );

  const localSegments = useMemo(
    () =>
      roomTone
        ? [...state.localSegments, ROOM_TONE_SEGMENT]
        : state.localSegments,
    [state.localSegments, roomTone],
  );

  return {
    ...state,
    localSegments,
    openSink,
    shortfalls,
    downloadBusy,
    downloadError: downloadFeedback.error,
    downloadNotice: downloadFeedback.notice,
    pause,
    resume,
    retry,
    downloadLocalCopy,
  };
}
