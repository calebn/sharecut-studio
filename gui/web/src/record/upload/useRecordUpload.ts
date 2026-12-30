import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useRef,
  useState,
} from "react";
import type { UploadOutages } from "../alertGates";
import {
  canReclaimKeeperSegment,
  createKeeperReclaimTracker,
  keeperReclaimStuck,
  reclaimKeeperWav,
} from "../keeper/reclaim";
import {
  type ByteSink,
  keeperSegmentPaths,
  pruneExpiredKeeperWavs,
} from "../keeper/store";
import {
  mergeSegmentSaves,
  type SegmentAckRow,
  type SegmentSave,
} from "../saveStatus";
import { UPLOAD_STALLED_COPY } from "../types";
import { isDiscardedRefusal, isSegmentRefusal } from "./http";
import {
  afterFailure,
  createHostProbe,
  holdsKeeperSegment,
  readStatus,
  useOutageGate,
} from "./outage";
import { uploadKeeperWav } from "./pump";
import { finalizedSegmentHoldsAudio, inspectKeeperRecovery } from "./recovery";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";

/** What the last pass saw of one take: its segments with audio, and whether the host holds all of them. */
export type TakeAck = { segments: number; acked: boolean; landed: boolean };

export type RecordUploadProgress = {
  acked: number;
  total: number;
  /** Every take the pass walked that holds audio; a take with none is absent. */
  takes: ReadonlyMap<number, TakeAck>;
  /** The host's own rows for this participant, from the last status read; what it holds whatever this device holds. */
  remote: readonly SegmentAckRow[];
  /** The current take is acknowledged and so is every take the pass walked. */
  fileAck: boolean;
  landed: boolean;
  /** One-based number of the current take once capture settled with no audio held for it. */
  notRecorded: number | null;
  landFailed: boolean;
  /** Landed keeper WAVs could not be deleted after repeated attempts. */
  reclaimFailed: boolean;
  /** Local WAV, metadata, and landed host fingerprint do not agree. */
  reclaimMismatch?: boolean;
  uploading: boolean;
  pending: boolean;
  recoverable: boolean;
  error: string | null;
  outage?: UploadOutages;
  retrying?: boolean;
  /** Each complete local segment's save state, in take and segment order. */
  segments: SegmentSave[];
};

/**
 * True while audio upload work still needs network headroom ahead of video.
 * Bare `pending` (before `transport.status()` settles with `total === 0` or
 * after `fileAck` is true) does not throttle live video capture.
 */
export function isAudioUploadPriorityActive(
  progress: Pick<
    RecordUploadProgress,
    "uploading" | "pending" | "total" | "fileAck"
  >,
): boolean {
  return (
    progress.uploading ||
    (progress.pending && progress.total > 0 && !progress.fileAck)
  );
}

/**
 * Capture is settled once nothing more can be written: not recording and not
 * finalizing, or finalization latched a failure (it will not finish on its
 * own, so recovery and export must become available).
 */
export function keeperCaptureSettled(keeper: {
  recordingLocally: boolean;
  finalizing: boolean;
  error: string | null;
}): boolean {
  return (
    !keeper.recordingLocally && (!keeper.finalizing || keeper.error !== null)
  );
}

const RECOVERABLE_COPY =
  "A readable partial full-quality recording was kept on this device. Recover it before saving to the project.";
const INCOMPLETE_COPY =
  "An incomplete segment of your full-quality recording was kept on this device for recovery.";

/** Every retained-segment problem is reported, not only the first. */
function abandonedCopy(recoverable: boolean, lossReasons: string[]): string {
  const parts = recoverable ? [RECOVERABLE_COPY, ...lossReasons] : lossReasons;
  return parts.length > 0 ? parts.join(" ") : INCOMPLETE_COPY;
}

const EMPTY: RecordUploadProgress = {
  acked: 0,
  total: 0,
  takes: new Map(),
  remote: [],
  fileAck: false,
  landed: false,
  notRecorded: null,
  landFailed: false,
  reclaimFailed: false,
  reclaimMismatch: false,
  uploading: false,
  pending: false,
  recoverable: false,
  error: null,
  outage: {},
  retrying: false,
  segments: [],
};

export type UploadArgs = {
  enabled: boolean;
  roomState?: string;
  captureSettled?: boolean;
  sessionId: string | null;
  takeIndex: number;
  participantId: string | null;
  transport: RecordUploadTransport | null;
  sink: ByteSink | null;
  captureExpected?: boolean;
  retryNonce?: number;
  /** Takes the host threw away: none of their files is sent. */
  discardedTakes?: ReadonlySet<number>;
};

type RestartInputs = Pick<
  UploadArgs,
  "enabled" | "sessionId" | "participantId" | "transport" | "sink"
>;

export type UploadObservation =
  | { kind: "inactive" }
  | { kind: "active"; retried: boolean }
  | {
      kind: "chunk-progress";
      takes: ReadonlyMap<number, TakeAck>;
      ackedBefore: number;
      totalBefore: number;
      chunks: { acked: number; total: number };
      live: SegmentSave;
      partSent: boolean;
      passSegments: readonly SegmentSave[];
    }
  | {
      kind: "pass-complete";
      progress: RecordUploadProgress;
    }
  | {
      kind: "pass-failed";
      cause: unknown;
      holdsSegment: boolean;
      sinceMs: number;
      probed: boolean;
    }
  | { kind: "host-answered" };

class UploadPoller {
  private retryNonce: number | undefined;
  private readonly observe: (event: UploadObservation) => void;

  constructor(observe: (event: UploadObservation) => void) {
    this.observe = observe;
  }

  acquire(
    inputs: RestartInputs,
    readCommitted: () => UploadArgs,
    reclaim: ReturnType<typeof createKeeperReclaimTracker>,
  ): (() => void) | undefined {
    if (
      !inputs.enabled ||
      !inputs.sessionId ||
      !inputs.participantId ||
      !inputs.transport ||
      !inputs.sink
    ) {
      this.observe({ kind: "inactive" });
      return;
    }
    let cancelled = false;
    let inFlight = false;
    let pass = 0;
    let quietSinceMs: number | null = null;
    let stalledTicks = 0;
    let lastAcked = -1;
    let lastTotal = -1;
    let cleanupInFlight = false;
    let nextCleanupAt = 0;
    let refreshAfterCleanup = false;
    /** Takes refused as discarded before the room's word of it reached this page. */
    const refusedTakes = new Set<number>();
    const abort = new AbortController();
    const { retryNonce } = readCommitted();
    this.observe({ kind: "active", retried: retryNonce !== this.retryNonce });
    this.retryNonce = retryNonce;
    const probe = createHostProbe({
      signal: abort.signal,
      readCommitted,
      quietSinceMs: () => quietSinceMs,
      currentPass: () => (!cancelled && inFlight ? pass : null),
      observe: this.observe,
    });
    const tick = async () => {
      if (cancelled) {
        return;
      }
      if (inFlight) {
        void probe();
        return;
      }
      inFlight = true;
      pass += 1;
      const passStartedAt = Date.now();
      const current = readCommitted();
      const { sessionId, participantId, transport, sink, takeIndex } = current;
      const stopped = current.roomState === "stopped";
      const settled = stopped && Boolean(current.captureSettled);
      if (!sessionId || !participantId || !transport || !sink) {
        inFlight = false;
        return;
      }
      try {
        if (settled && !cleanupInFlight && Date.now() >= nextCleanupAt) {
          cleanupInFlight = true;
          nextCleanupAt = Date.now() + 30_000;
          // Maintenance runs outside the host-status/upload critical path.
          void pruneExpiredKeeperWavs(sink, () => {
            if (cancelled) return false;
            const latest = readCommitted();
            return (
              latest.roomState === "stopped" && Boolean(latest.captureSettled)
            );
          })
            .then((cleanup) => {
              nextCleanupAt = cleanup.nextRunAt;
              if (cleanup.pruned > 0 && !cancelled) {
                refreshAfterCleanup = true;
                if (!inFlight) {
                  refreshAfterCleanup = false;
                  window.setTimeout(() => void tick(), 0);
                }
              }
            })
            .catch(() => {
              nextCleanupAt = Date.now() + 30_000;
            })
            .finally(() => {
              cleanupInFlight = false;
            });
        }
        const remote = await readStatus(transport, abort.signal);
        quietSinceMs = Date.now();
        let acked = 0;
        let total = 0;
        let landFailed = false;
        const tallies = new Map<number, TakeAck>();
        const tally = (take: number) => {
          const entry = tallies.get(take) ?? {
            segments: 0,
            acked: true,
            landed: true,
          };
          tallies.set(take, entry);
          return entry;
        };
        let awaitingAck = false;
        let finalizing = false;
        let abandoned = false;
        let expired = false;
        let recoverable = false;
        let reclaimMismatch = false;
        const segments: SegmentSave[] = [];
        const lossReasons = new Set<string>();
        let firstRefusal: unknown = null;
        for await (const {
          takeIndex: take,
          segmentIndex,
          wavPath,
        } of keeperSegmentPaths(sink, sessionId, participantId, takeIndex)) {
          const remoteSeg = remote.segments.find(
            (row) =>
              row.take_index === take &&
              row.segment_index === segmentIndex &&
              row.participant_id === participantId,
          );
          // Local completion is required even when the host reports an ACK.
          // A pending WAV must still surface recovery instead of looking landed.
          if (
            (refusedTakes.has(take) || current.discardedTakes?.has(take)) &&
            (settled || take !== takeIndex)
          ) {
            // The file stays here, but there is nothing left to save or wait on.
            tally(take).segments += 1;
            continue;
          }
          const recovery = await inspectKeeperRecovery(sink, wavPath, {
            inspectPending: settled,
          });
          const entry = tally(take);
          if (recovery.kind === "pruned") {
            expired = true;
            entry.segments += 1;
            entry.acked = false;
            entry.landed = false;
            continue;
          }
          if (remoteSeg?.file_ack && recovery.kind === "complete") {
            const n = remoteSeg.expected_parts ?? remoteSeg.acked_parts.length;
            acked += n;
            total += n;
            entry.segments += 1;
            segments.push({
              take,
              segment: segmentIndex,
              state: "saved",
              chunks: null,
              landFailed: Boolean(remoteSeg.land_failed),
            });
            entry.landed = entry.landed && Boolean(remoteSeg.landed);
            landFailed = landFailed || Boolean(remoteSeg.land_failed);
            entry.landed = entry.landed && !remoteSeg.land_failed;
            if (
              canReclaimKeeperSegment({ remoteSeg, take, takeIndex, settled })
            ) {
              // A fresh status response is the authority for cleanup. The
              // completion metadata stays as the segment identity marker.
              if (
                (await reclaimKeeperWav(sink, wavPath, reclaim, remoteSeg)) ===
                "mismatch"
              ) {
                reclaimMismatch = true;
              }
            }
            continue;
          }
          // Pending segments are never uploaded, and their WAV is only probed
          // once capture has settled: during REC it may still be open.
          if (recovery.kind !== "complete") {
            entry.segments += 1;
            entry.landed = false;
            entry.acked = false;
            if (!stopped) continue;
            if (!settled) {
              // Stop is still finalizing this segment; hold Leave until the
              // complete metadata lands (or capture latches a failure).
              finalizing = true;
              continue;
            }
            abandoned = true;
            if (recovery.kind === "recoverable") recoverable = true;
            if (recovery.kind === "unrecoverable") {
              lossReasons.add(recovery.reason);
            }
            continue;
          }
          const wav = await sink.read(wavPath);
          if (!wav) {
            // Complete metadata without its WAV is a landed, reclaimed segment
            // (see missingKeeperWavState); the host row may since have gone
            // (e.g. Discard take). Nothing left to upload or wait on.
            entry.segments += 1;
            continue;
          }
          // A finalized segment with no audio, or a WAV cut short of what it
          // finalized with, holds nothing to save: it counts for no take, so it
          // can neither block the take nor pass for a save.
          if (
            !finalizedSegmentHoldsAudio(recovery.samplesWritten, wav.byteLength)
          ) {
            if (entry.segments === 0) tallies.delete(take);
            continue;
          }
          entry.segments += 1;
          const landedBefore = entry.landed;
          entry.landed = false;
          const ackedBefore = acked;
          const totalBefore = total;
          let reports = 0;
          const upload = uploadKeeperWav({
            wav,
            takeIndex: take,
            segmentIndex,
            transport,
            ackedParts: remoteSeg?.acked_parts ?? [],
            fileAck: false,
            joinOffsetMs: recovery.joinOffsetMs,
            clippingRegions: recovery.clippingRegions,
            clippingTruncated: recovery.clippingTruncated,
            signal: abort.signal,
            onProgress: (chunks) => {
              if (cancelled) return;
              reports += 1;
              const partSent = reports > 1;
              if (partSent) {
                quietSinceMs = Date.now();
              }
              // Publish mid-pass: the pass runs as long as every segment's
              // upload, and a person watching sees only what this publishes.
              const live: SegmentSave = {
                take,
                segment: segmentIndex,
                state: "saving",
                chunks: { acked: chunks.acked, total: chunks.total },
                landFailed: false,
              };
              this.observe({
                kind: "chunk-progress",
                takes: new Map(
                  [...tallies].map(([at, entry]) => [
                    at,
                    {
                      ...entry,
                      acked: entry.acked && at !== take,
                      landed: false,
                    },
                  ]),
                ),
                ackedBefore,
                totalBefore,
                chunks,
                live,
                partSent,
                passSegments: segments,
              });
            },
          });
          const result = await upload.catch((error: unknown) => {
            if (isDiscardedRefusal(error)) {
              refusedTakes.add(take);
              return null;
            }
            if (!isSegmentRefusal(error)) throw error;
            firstRefusal ??= error;
            return null;
          });
          if (!result && refusedTakes.has(take)) {
            entry.landed = landedBefore;
            continue;
          }
          if (!result) {
            entry.acked = false;
            continue;
          }
          acked += result.acked;
          total += result.total;
          segments.push({
            take,
            segment: segmentIndex,
            state: result.fileAck ? "saved" : "saving",
            chunks: result.fileAck
              ? null
              : { acked: result.acked, total: result.total },
            landFailed: result.landFailed,
          });
          if (!result.fileAck) {
            entry.acked = false;
            awaitingAck = true;
          }
          entry.landed = entry.landed && result.landed && !result.landFailed;
          landFailed = landFailed || result.landFailed;
        }
        if (firstRefusal) throw firstRefusal;
        if (!cancelled) {
          if (!stopped || acked !== lastAcked || total !== lastTotal) {
            stalledTicks = 0;
          } else if (awaitingAck) {
            stalledTicks += 1;
          } else {
            stalledTicks = 0;
          }
          lastAcked = acked;
          lastTotal = total;
          const stalled = stalledTicks >= 3;
          const abandonedError =
            abandoned && !awaitingAck
              ? abandonedCopy(recoverable, [...lossReasons])
              : null;
          const expiredError = expired
            ? "A segment of your full-quality recording without recovery information expired after seven days; that audio is no longer available here."
            : null;
          const recoveryError = [abandonedError, expiredError]
            .filter(Boolean)
            .join(" ");
          const own = tallies.get(takeIndex);
          const everyTake = (holds: (entry: TakeAck) => boolean) =>
            [...tallies.values()].every(holds);
          const notRecorded =
            settled &&
            current.captureExpected !== false &&
            !own &&
            !abandoned &&
            !expired &&
            !finalizing;
          this.observe({
            kind: "pass-complete",
            progress: {
              acked,
              total,
              takes: tallies,
              remote: remote.segments.filter(
                (row) => row.participant_id === participantId,
              ),
              fileAck:
                (own?.acked && everyTake((entry) => entry.acked)) ?? false,
              landed:
                (own?.acked &&
                  everyTake((entry) => entry.landed) &&
                  !landFailed) ??
                false,
              notRecorded: notRecorded ? takeIndex + 1 : null,
              landFailed,
              reclaimFailed: keeperReclaimStuck(reclaim),
              reclaimMismatch,
              uploading: (awaitingAck && !stalled) || finalizing,
              pending: false,
              recoverable,
              segments,
              outage: {},
              retrying: false,
              error: recoveryError || (stalled ? UPLOAD_STALLED_COPY : null),
            },
          });
        }
      } catch (err) {
        if (cancelled || abort.signal.aborted) {
          return;
        }
        const sinceMs = quietSinceMs === null ? passStartedAt : Date.now();
        const holdsSegment = await holdsKeeperSegment(
          sink,
          sessionId,
          participantId,
          takeIndex,
        );
        if (cancelled) {
          return;
        }
        this.observe({
          kind: "pass-failed",
          cause: err,
          sinceMs,
          probed: false,
          holdsSegment,
        });
      } finally {
        inFlight = false;
        quietSinceMs = null;
        if (refreshAfterCleanup && !cancelled) {
          refreshAfterCleanup = false;
          window.setTimeout(() => void tick(), 0);
        }
      }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), 2000);
    return () => {
      cancelled = true;
      abort.abort();
      window.clearInterval(timer);
    };
  }
}

type UploadScope = Pick<
  UploadArgs,
  "sessionId" | "participantId" | "sink" | "takeIndex"
>;

function sameStore(a: UploadScope, b: UploadScope): boolean {
  return (
    a.sessionId === b.sessionId &&
    a.participantId === b.participantId &&
    a.sink === b.sink
  );
}

/** An acknowledgement belongs to the take it was given for, and a take list to the device it was read from. */
function rescope(
  prev: RecordUploadProgress,
  from: UploadScope,
  to: UploadScope,
): RecordUploadProgress {
  const unchanged =
    prev.takes.size === 0 &&
    !prev.fileAck &&
    !prev.landed &&
    prev.notRecorded === null;
  const replaced =
    !sameStore(from, to) &&
    Boolean(to.sessionId && to.participantId && to.sink);
  if (unchanged && !replaced) {
    return prev;
  }
  return {
    ...prev,
    takes: sameStore(from, to) ? prev.takes : EMPTY.takes,
    remote: sameStore(from, to) ? prev.remote : EMPTY.remote,
    outage: sameStore(from, to) ? prev.outage : EMPTY.outage,
    fileAck: false,
    landed: false,
    notRecorded: null,
  };
}

export function useRecordUpload(args: UploadArgs): RecordUploadProgress {
  const [progress, setProgress] = useState<RecordUploadProgress>(EMPTY);
  const [scope, setScope] = useState<UploadScope>(args);
  if (!sameStore(scope, args) || scope.takeIndex !== args.takeIndex) {
    setScope(args);
    setProgress(rescope(progress, scope, args));
  }
  const argsRef = useRef(args);
  const reclaim = useRef(createKeeperReclaimTracker());
  const [poller] = useState(
    () =>
      new UploadPoller((event) => {
        switch (event.kind) {
          case "inactive":
            setProgress((prev) =>
              prev.fileAck
                ? { ...prev, uploading: false, pending: false, outage: {} }
                : { ...EMPTY, takes: prev.takes, remote: prev.remote },
            );
            break;
          case "active":
            setProgress((prev) => ({
              ...prev,
              pending: true,
              error: null,
              outage:
                event.retried && prev.outage?.audio
                  ? { audio: { ...prev.outage.audio, message: undefined } }
                  : prev.outage,
            }));
            break;
          case "chunk-progress":
            setProgress((prev) => ({
              ...prev,
              takes: event.takes,
              acked: event.ackedBefore + event.chunks.acked,
              total: event.totalBefore + event.chunks.total,
              fileAck: false,
              landed: false,
              uploading: true,
              pending: false,
              outage: event.partSent ? {} : prev.outage,
              segments: mergeSegmentSaves(prev.segments, [
                ...event.passSegments,
                event.live,
              ]),
            }));
            break;
          case "pass-complete":
            setProgress(event.progress);
            break;
          case "pass-failed":
            setProgress((prev) => afterFailure(prev, event));
            break;
          case "host-answered":
            setProgress((prev) =>
              prev.outage?.audio?.probedOnly ? { ...prev, outage: {} } : prev,
            );
            break;
        }
      }),
  );
  useInsertionEffect(() => {
    argsRef.current = args;
  }, [args]);

  useEffect(
    () =>
      poller.acquire(
        {
          enabled: args.enabled,
          sessionId: args.sessionId,
          participantId: args.participantId,
          transport: args.transport,
          sink: args.sink,
        },
        () => argsRef.current,
        reclaim.current,
      ),
    [
      poller,
      args.enabled,
      args.roomState,
      args.captureSettled,
      args.sessionId,
      args.takeIndex,
      args.participantId,
      args.transport,
      args.sink,
      args.retryNonce,
    ],
  );

  return useOutageGate(progress);
}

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
