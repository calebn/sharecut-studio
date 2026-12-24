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
import {
  canReclaimKeeperSegment,
  createKeeperReclaimTracker,
  reclaimKeeperWav,
} from "../keeper/reclaim";
import type { ByteSink } from "../keeper/store";
import type { RecordRecoveryBootstrap } from "../recordBootstrap";
import { type TakeShortfall, takeShortfalls } from "../recoveryShortfall";
import type { SegmentAckRow } from "../saveStatus";
import { RECORD_UPLOAD_WAV_HEADER } from "./chunker";
import {
  guestRecordUploadTransport,
  isHostOfflineError,
  isPermanentUploadRefusal,
  isTransientUploadFailure,
} from "./http";
import { uploadKeeperWav } from "./pump";
import {
  downloadLocalKeepers,
  recoverKeeperSegment,
  type ScannedKeeperSegment,
  scanParticipantKeepers,
} from "./recovery";
import {
  computeLocalFlags,
  hasRoomTone,
  type LocalSegment,
  ROOM_TONE_SEGMENT,
  useKeeperSink,
} from "./recoveryEvidence";
import {
  ackedBytesForSegment,
  allRemoteTakesAcked,
  findRemoteRow,
  segmentPcmBytes,
} from "./recoveryRows";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";

export type RecoveryPhase =
  | "waiting-connection"
  | "sending"
  | "verifying"
  | "saved"
  | "paused"
  | "host-offline"
  | "different-browser"
  | "unreadable-storage"
  | "no-takes"
  | "link-ended"
  | "error";

export type RecoveryUploadState = {
  phase: RecoveryPhase;
  sentBytes: number;
  totalBytes: number;
  etaSeconds: number | null;
  hasLocalCopy: boolean;
  localSegmentCount: number;
  /**
   * The files here that the direct route has not confirmed, and room tone while
   * it may be here.
   */
  localSegments: readonly LocalSegment[];
  errorDetail: string | null;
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
const MIN_ETA_BYTES = 256 * 1024;
const MIN_ETA_ELAPSED_MS = 1000;

export function computeEtaSeconds(
  transferredSinceStart: number,
  elapsedMs: number,
  remainingBytes: number,
  partsAckedSinceStart: number,
): number | null {
  if (
    partsAckedSinceStart < 1 ||
    transferredSinceStart < MIN_ETA_BYTES ||
    elapsedMs < MIN_ETA_ELAPSED_MS ||
    remainingBytes <= 0
  ) {
    return null;
  }
  const bytesPerSecond = transferredSinceStart / (elapsedMs / 1000);
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond <= 0) {
    return null;
  }
  return Math.max(1, Math.round(remainingBytes / bytesPerSecond));
}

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
  const abortRef = useRef<AbortController | null>(null);
  const pausedRef = useRef(false);

  const [runNonce, setRunNonce] = useState(0);
  const [downloadFeedback, setDownloadFeedback] = useState<{
    error: string | null;
    notice: string | null;
  }>({ error: null, notice: null });

  const [state, setState] = useState<
    Omit<
      RecoveryUploadState,
      "downloadBusy" | "downloadError" | "downloadNotice"
    >
  >(() => ({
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
        errorDetail: errorMessage(err),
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

    const run = async () => {
      let sink: ByteSink;
      try {
        sink = await openSink();
      } catch {
        if (cancelled) return;
        const alreadySaved = allRemoteTakesAcked(
          bootstrap.takes,
          bootstrap.uploads.segments,
          bootstrap.participant_id,
        );
        report((prev) => ({
          ...prev,
          phase: alreadySaved ? "saved" : "unreadable-storage",
          etaSeconds: null,
          errorDetail: null,
        }));
        return;
      }

      let scan: Awaited<ReturnType<typeof scanParticipantKeepers>>;
      try {
        scan = await scanParticipantKeepers(
          sink,
          bootstrap.session_id,
          bootstrap.participant_id,
          bootstrapMaxTake,
        );
      } catch {
        if (cancelled) return;
        const alreadySaved = allRemoteTakesAcked(
          bootstrap.takes,
          bootstrap.uploads.segments,
          bootstrap.participant_id,
        );
        report((prev) => ({
          ...prev,
          phase: alreadySaved ? "saved" : "unreadable-storage",
          etaSeconds: null,
          errorDetail: null,
        }));
        return;
      }

      const tone = await hasRoomTone(
        sink,
        bootstrap.session_id,
        bootstrap.participant_id,
      );
      if (cancelled) return;
      setRoomTone(tone);
      maxTakeRef.current = Math.max(bootstrapMaxTake, scan.maxTakeIndex);

      let local = computeLocalFlags(scan.segments);

      // Finalize any interrupted local segments before querying the host so
      // recoverable OPFS WAVs have valid headers even if the host is 503/410.
      let recoveryWriteError: string | null = null;
      if (local.recoverable.length > 0) {
        let recoveredAny = false;
        for (const seg of local.recoverable) {
          if (cancelled || !seg.plan) continue;
          try {
            await recoverKeeperSegment(sink, seg.wavPath, seg.plan);
            recoveredAny = true;
          } catch (err) {
            if (cancelled || isAbortError(err)) return;
            recoveryWriteError = errorMessage(err);
          }
        }
        if (cancelled) return;
        if (recoveredAny) {
          try {
            scan = await scanParticipantKeepers(
              sink,
              bootstrap.session_id,
              bootstrap.participant_id,
              bootstrapMaxTake,
            );
            local = computeLocalFlags(scan.segments);
          } catch {
            if (cancelled) return;
            const alreadySaved = allRemoteTakesAcked(
              bootstrap.takes,
              bootstrap.uploads.segments,
              bootstrap.participant_id,
            );
            report((prev) => ({
              ...prev,
              phase: alreadySaved ? "saved" : "unreadable-storage",
              etaSeconds: null,
              errorDetail: null,
            }));
            return;
          }
        }
      }

      let remote: RecordUploadStatus;
      try {
        remote = await transport.status(abort.signal);
      } catch (err) {
        if (cancelled || isAbortError(err)) return;
        if (isPermanentUploadRefusal(err)) {
          report((prev) => ({
            ...prev,
            phase: "link-ended",
            hasLocalCopy: local.hasLocalCopy,
            localSegmentCount: local.localSegmentCount,
            localSegments: local.localSegments,
            etaSeconds: null,
            errorDetail: null,
          }));
          return;
        }
        if (isHostOfflineError(err)) {
          const alreadySaved =
            !local.hasLocalCopy &&
            allRemoteTakesAcked(
              bootstrap.takes,
              bootstrap.uploads.segments,
              bootstrap.participant_id,
            );
          report((prev) => ({
            ...prev,
            phase: alreadySaved ? "saved" : "host-offline",
            hasLocalCopy: local.hasLocalCopy,
            localSegmentCount: local.localSegmentCount,
            localSegments: local.localSegments,
            etaSeconds: null,
            errorDetail: null,
          }));
          if (!alreadySaved) {
            scheduleNext(offlinePollMs);
          }
          return;
        }
        report((prev) => ({
          ...prev,
          phase: "error",
          hasLocalCopy: local.hasLocalCopy,
          localSegmentCount: local.localSegmentCount,
          localSegments: local.localSegments,
          etaSeconds: null,
          errorDetail: errorMessage(err),
        }));
        return;
      }

      if (cancelled) return;
      setFetchedRows({
        from: bootstrap.uploads.segments,
        rows: remote.segments,
      });

      if (recoveryWriteError !== null && local.recoverable.length > 0) {
        report((prev) => ({
          ...prev,
          phase: "error",
          hasLocalCopy: true,
          localSegmentCount: local.localSegmentCount,
          localSegments: local.localSegments,
          etaSeconds: null,
          errorDetail: recoveryWriteError,
        }));
        return;
      }

      // Safely reclaim already-landed complete segments whose fingerprint matches.
      for (const seg of local.complete) {
        const remoteSeg = findRemoteRow(
          remote.segments,
          seg.takeIndex,
          seg.segmentIndex,
          bootstrap.participant_id,
        );
        if (
          canReclaimKeeperSegment({
            remoteSeg,
            take: seg.takeIndex,
            takeIndex: maxTakeRef.current,
            settled: true,
          }) &&
          remoteSeg
        ) {
          await reclaimKeeperWav(
            sink,
            seg.wavPath,
            reclaimTracker.current,
            remoteSeg,
          );
        }
      }

      const unsentComplete = local.complete.filter((seg) => {
        const remoteSeg = findRemoteRow(
          remote.segments,
          seg.takeIndex,
          seg.segmentIndex,
          bootstrap.participant_id,
        );
        return !remoteSeg?.file_ack;
      });

      const remoteAllDone = allRemoteTakesAcked(
        bootstrap.takes,
        remote.segments,
        bootstrap.participant_id,
      );

      if (unsentComplete.length === 0) {
        if (local.unrecoverable.length > 0 || local.pruned.length > 0) {
          if (remoteAllDone) {
            report({
              phase: "saved",
              sentBytes: 0,
              totalBytes: 0,
              etaSeconds: null,
              hasLocalCopy: false,
              localSegmentCount: 0,
              localSegments: local.stranded,
              errorDetail: null,
            });
            return;
          }
          const reasons = [
            ...local.unrecoverable.map((seg) => seg.reason).filter(Boolean),
            local.pruned.length > 0
              ? "An older segment expired after seven days and is no longer stored on this device."
              : null,
          ].filter(Boolean);
          report({
            phase: "error",
            sentBytes: 0,
            totalBytes: 0,
            etaSeconds: null,
            hasLocalCopy: local.hasLocalCopy,
            localSegmentCount: local.localSegmentCount,
            localSegments: local.localSegments,
            errorDetail:
              reasons.join(" ") ||
              "Part of this device's recording couldn't be read automatically. Save a local copy and send it to the host.",
          });
          return;
        }
        if (remoteAllDone) {
          const allLocalBytes = local.complete.reduce(
            (sum, seg) => sum + segmentPcmBytes(seg.byteLength),
            0,
          );
          report({
            phase: "saved",
            sentBytes: allLocalBytes,
            totalBytes: allLocalBytes,
            etaSeconds: null,
            hasLocalCopy: false,
            localSegmentCount: 0,
            localSegments: local.stranded,
            errorDetail: null,
          });
          return;
        }
        report({
          phase: "different-browser",
          sentBytes: 0,
          totalBytes: 0,
          etaSeconds: null,
          hasLocalCopy: local.hasLocalCopy,
          localSegmentCount: local.localSegmentCount,
          localSegments: local.stranded,
          errorDetail: null,
        });
        return;
      }

      // Compute exact byte totals across complete segments in this recovery session.
      const totalBytes = local.complete.reduce(
        (sum, seg) => sum + segmentPcmBytes(seg.byteLength),
        0,
      );
      const segmentSentBytes = new Map<string, number>();
      const segKey = (
        seg: Pick<ScannedKeeperSegment, "takeIndex" | "segmentIndex">,
      ) => `${seg.takeIndex}:${seg.segmentIndex}`;
      for (const seg of local.complete) {
        const pcmBytes = segmentPcmBytes(seg.byteLength);
        const remoteSeg = findRemoteRow(
          remote.segments,
          seg.takeIndex,
          seg.segmentIndex,
          bootstrap.participant_id,
        );
        const acked = remoteSeg?.file_ack
          ? pcmBytes
          : ackedBytesForSegment(pcmBytes, remoteSeg?.acked_parts ?? []);
        segmentSentBytes.set(segKey(seg), acked);
      }

      const sumSentBytes = () => {
        let sum = 0;
        for (const value of segmentSentBytes.values()) sum += value;
        return Math.min(sum, totalBytes);
      };

      const initialSentBytes = sumSentBytes();
      const startedAt = performance.now();
      let partsAckedThisRun = 0;

      report({
        phase: "sending",
        sentBytes: initialSentBytes,
        totalBytes,
        etaSeconds: null,
        hasLocalCopy: true,
        localSegmentCount: local.localSegmentCount,
        localSegments: local.localSegments,
        errorDetail: null,
      });

      try {
        for (const seg of unsentComplete) {
          abort.signal.throwIfAborted();
          const wav = await sink.read(seg.wavPath);
          if (!wav || wav.byteLength <= RECORD_UPLOAD_WAV_HEADER) continue;
          const remoteSeg = findRemoteRow(
            remote.segments,
            seg.takeIndex,
            seg.segmentIndex,
            bootstrap.participant_id,
          );
          const key = segKey(seg);
          let lastSegAckedParts = remoteSeg?.acked_parts.length ?? 0;

          await uploadKeeperWav({
            wav,
            takeIndex: seg.takeIndex,
            segmentIndex: seg.segmentIndex,
            transport,
            ackedParts: remoteSeg?.acked_parts ?? [],
            fileAck: false,
            joinOffsetMs: seg.joinOffsetMs,
            clippingRegions: seg.clippingRegions,
            clippingTruncated: seg.clippingTruncated,
            signal: abort.signal,
            onProgress: (progress) => {
              if (cancelled || pausedRef.current) return;
              if (progress.acked > lastSegAckedParts) {
                partsAckedThisRun += progress.acked - lastSegAckedParts;
                lastSegAckedParts = progress.acked;
              }
              segmentSentBytes.set(key, progress.ackedBytes);
              const sent = sumSentBytes();
              const remaining = Math.max(0, totalBytes - sent);
              const etaSeconds = computeEtaSeconds(
                sent - initialSentBytes,
                performance.now() - startedAt,
                remaining,
                partsAckedThisRun,
              );
              report((prev) => ({
                ...prev,
                phase: "sending",
                sentBytes: sent,
                totalBytes,
                etaSeconds,
                hasLocalCopy: true,
                localSegmentCount: local.localSegmentCount,
                localSegments: local.localSegments,
                errorDetail: null,
              }));
            },
          });
        }
      } catch (err) {
        failRun(err);
        return;
      }

      if (cancelled || pausedRef.current) return;

      // Never equate 100% bytes transferred with done: verify file_ack with the host.
      report((prev) => ({
        ...prev,
        phase: "verifying",
        sentBytes: totalBytes,
        totalBytes,
        etaSeconds: null,
        errorDetail: null,
      }));

      try {
        const verified = await transport.status(abort.signal);
        if (cancelled || pausedRef.current) return;
        setFetchedRows({
          from: bootstrap.uploads.segments,
          rows: verified.segments,
        });

        let allVerified = true;
        for (const seg of local.complete) {
          const remoteSeg = findRemoteRow(
            verified.segments,
            seg.takeIndex,
            seg.segmentIndex,
            bootstrap.participant_id,
          );
          if (!remoteSeg?.file_ack) {
            allVerified = false;
            continue;
          }
          if (
            canReclaimKeeperSegment({
              remoteSeg,
              take: seg.takeIndex,
              takeIndex: maxTakeRef.current,
              settled: true,
            })
          ) {
            await reclaimKeeperWav(
              sink,
              seg.wavPath,
              reclaimTracker.current,
              remoteSeg,
            );
          }
        }

        /* Files may be gone by now: a pause does not keep that unsaid. */
        if (cancelled) return;
        const verifiedAllRemote = allRemoteTakesAcked(
          bootstrap.takes,
          verified.segments,
          bootstrap.participant_id,
        );
        if (allVerified && verifiedAllRemote) {
          report({
            phase: "saved",
            sentBytes: totalBytes,
            totalBytes,
            etaSeconds: null,
            hasLocalCopy: false,
            localSegmentCount: 0,
            localSegments: local.stranded,
            errorDetail: null,
          });
        } else if (allVerified) {
          report({
            phase: "different-browser",
            sentBytes: totalBytes,
            totalBytes,
            etaSeconds: null,
            hasLocalCopy: false,
            localSegmentCount: 0,
            localSegments: local.stranded,
            errorDetail: null,
          });
        } else {
          scheduleNext(verifyPollMs);
        }
      } catch (err) {
        failRun(err);
      }
    };

    void run();

    return () => {
      cancelled = true;
      abort.abort();
      window.clearTimeout(pollTimer);
      window.removeEventListener("online", onWindowOnline);
    };
  }, [bootstrap, transport, openSink, offlinePollMs, verifyPollMs, runNonce]);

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
            error: errorMessage(err),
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
