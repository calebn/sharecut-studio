import type { SetStateAction } from "react";
import { errorMessage, isAbortError } from "../../utils/apiError";
import type { CopyLimits } from "../audioConfirmation";
import {
  canReclaimKeeperSegment,
  type KeeperReclaimTracker,
  reclaimKeeperWav,
} from "../keeper/reclaim";
import { reconcileInventory } from "../keeper/reconcile";
import type { ByteSink } from "../keeper/store";
import type { RecordRecoveryBootstrap } from "../recordBootstrap";
import type { SegmentAckRow } from "../saveStatus";
import { RECORD_UPLOAD_WAV_HEADER } from "./chunker";
import {
  isDiscardedRefusal,
  isHostOfflineError,
  isPermanentUploadRefusal,
} from "./http";
import { confirmRecoveryInventory } from "./publishExclusions";
import { uploadKeeperWav } from "./pump";
import {
  keeperDownloadAvailability,
  recoverKeeperSegment,
  type ScannedKeeperSegment,
  scanParticipantKeepers,
} from "./recovery";
import {
  computeLocalFlags,
  hasRoomTone,
  type LocalSegment,
} from "./recoveryEvidence";
import {
  ackedBytesForSegment,
  computeEtaSeconds,
  findRemoteRow,
  remoteSavePhase,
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

export type RecoveryPassState = {
  phase: RecoveryPhase;
  sentBytes: number;
  totalBytes: number;
  etaSeconds: number | null;
  hasLocalCopy: boolean;
  copyLimits?: CopyLimits;
  localSegmentCount: number;
  /**
   * The files here that the direct route has not confirmed, and room tone while
   * it may be here.
   */
  localSegments: readonly LocalSegment[];
  errorDetail: string | null;
};

export type RecoveryReportFn = (
  next: SetStateAction<RecoveryPassState>,
) => void;

type LocalFlags = ReturnType<typeof computeLocalFlags>;

export type RunRecoveryUploadPassArgs = {
  bootstrap: RecordRecoveryBootstrap;
  bootstrapMaxTake: number;
  confirmedExclusions: Set<string>;
  transport: RecordUploadTransport;
  openSink: () => Promise<ByteSink>;
  offlinePollMs: number;
  verifyPollMs: number;
  abortSignal: AbortSignal;
  reclaimTracker: KeeperReclaimTracker;
  maxTakeRef: { current: number };
  /** Takes the host refused as discarded: their files stay here, unsent. */
  discardedTakes: Set<number>;
  pausedRef: { readonly current: boolean };
  isCancelled: () => boolean;
  report: RecoveryReportFn;
  scheduleNext: (delayMs: number) => void;
  failRun: (err: unknown) => void;
  onRoomTone: (tone: boolean) => void;
  onFetchedRows: (rows: readonly SegmentAckRow[]) => void;
};

function reportStorageFallback(ctx: RunRecoveryUploadPassArgs): void {
  if (ctx.isCancelled()) return;
  const remotePhase = remoteSavePhase(
    ctx.bootstrap.takes,
    ctx.bootstrap.uploads.segments,
    ctx.bootstrap.participant_id,
  );
  ctx.report((prev) => ({
    ...prev,
    phase: remotePhase ?? "unreadable-storage",
    etaSeconds: null,
    errorDetail: null,
  }));
}

// Finalize any interrupted local segments before querying the host so
// recoverable OPFS WAVs have valid headers even if the host is 503/410.
async function recoverLocalSegments(
  ctx: RunRecoveryUploadPassArgs,
  sink: ByteSink,
  recoverable: readonly ScannedKeeperSegment[],
): Promise<{
  local: LocalFlags | null;
  recoveryWriteError: string | null;
} | null> {
  let recoveryWriteError: string | null = null;
  let recoveredAny = false;
  for (const seg of recoverable) {
    if (ctx.isCancelled()) return null;
    if (!seg.plan) continue;
    try {
      await recoverKeeperSegment(sink, seg.wavPath, seg.plan);
      recoveredAny = true;
    } catch (err) {
      if (ctx.isCancelled() || isAbortError(err)) return null;
      recoveryWriteError = errorMessage(err, undefined, { guest: true });
    }
    if (ctx.isCancelled()) return null;
  }
  if (!recoveredAny) {
    return { local: null, recoveryWriteError };
  }
  try {
    const scan = await scanParticipantKeepers(
      sink,
      ctx.bootstrap.session_id,
      ctx.bootstrap.participant_id,
      ctx.bootstrapMaxTake,
    );
    if (ctx.isCancelled()) return null;
    return {
      local: computeLocalFlags(scan.segments, ctx.discardedTakes),
      recoveryWriteError,
    };
  } catch {
    reportStorageFallback(ctx);
    return null;
  }
}

async function fetchRemoteStatus(
  ctx: RunRecoveryUploadPassArgs,
  local: LocalFlags,
): Promise<RecordUploadStatus | null> {
  try {
    const remote = await ctx.transport.status(ctx.abortSignal);
    if (ctx.isCancelled()) return null;
    return remote;
  } catch (err) {
    if (ctx.isCancelled() || isAbortError(err)) return null;
    if (isPermanentUploadRefusal(err)) {
      ctx.report((prev) => ({
        ...prev,
        phase: "link-ended",
        hasLocalCopy: local.hasLocalCopy,
        localSegmentCount: local.localSegmentCount,
        localSegments: local.localSegments,
        etaSeconds: null,
        errorDetail: null,
      }));
      return null;
    }
    if (isHostOfflineError(err)) {
      const remotePhase = local.hasLocalCopy
        ? null
        : remoteSavePhase(
            ctx.bootstrap.takes,
            ctx.bootstrap.uploads.segments,
            ctx.bootstrap.participant_id,
          );
      ctx.report((prev) => ({
        ...prev,
        phase: remotePhase ?? "host-offline",
        hasLocalCopy: local.hasLocalCopy,
        localSegmentCount: local.localSegmentCount,
        localSegments: local.localSegments,
        etaSeconds: null,
        errorDetail: null,
      }));
      if (!remotePhase) {
        ctx.scheduleNext(ctx.offlinePollMs);
      }
      return null;
    }
    ctx.report((prev) => ({
      ...prev,
      phase: "error",
      hasLocalCopy: local.hasLocalCopy,
      localSegmentCount: local.localSegmentCount,
      localSegments: local.localSegments,
      etaSeconds: null,
      errorDetail: errorMessage(err, undefined, { guest: true }),
    }));
    return null;
  }
}

async function reclaimLandedSegments(
  ctx: RunRecoveryUploadPassArgs,
  sink: ByteSink,
  segments: readonly ScannedKeeperSegment[],
  remoteSegments: readonly SegmentAckRow[],
): Promise<boolean> {
  let allAcked = true;
  for (const seg of segments) {
    if (ctx.isCancelled()) return false;
    const remoteSeg = findRemoteRow(
      remoteSegments,
      seg.takeIndex,
      seg.segmentIndex,
      ctx.bootstrap.participant_id,
    );
    if (!remoteSeg?.file_ack) {
      allAcked = false;
      continue;
    }
    if (
      canReclaimKeeperSegment({
        remoteSeg,
        take: seg.takeIndex,
        takeIndex: ctx.maxTakeRef.current,
        settled: true,
      })
    ) {
      await reclaimKeeperWav(sink, seg.wavPath, ctx.reclaimTracker, remoteSeg);
      if (ctx.isCancelled()) return false;
    }
  }
  return allAcked;
}

function handleUnsentComplete(
  local: LocalFlags,
  remoteAllDone: ReturnType<typeof remoteSavePhase>,
  report: RecoveryReportFn,
): void {
  if (local.unrecoverable.length > 0 || local.pruned.length > 0) {
    if (
      remoteAllDone === "saved" ||
      (remoteAllDone === "no-takes" && !local.hasLocalCopy)
    ) {
      report({
        phase: remoteAllDone,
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
    report((prev) => ({
      ...prev,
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
    }));
    return;
  }
  if (remoteAllDone) {
    const allLocalBytes = local.complete.reduce(
      (sum, seg) => sum + segmentPcmBytes(seg.byteLength),
      0,
    );
    report({
      phase: remoteAllDone,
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
}

async function uploadUnsentSegments(
  ctx: RunRecoveryUploadPassArgs,
  sink: ByteSink,
  local: LocalFlags,
  remoteSegments: readonly SegmentAckRow[],
  unsentComplete: readonly ScannedKeeperSegment[],
): Promise<number | null> {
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
      remoteSegments,
      seg.takeIndex,
      seg.segmentIndex,
      ctx.bootstrap.participant_id,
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

  ctx.report((prev) => ({
    ...prev,
    phase: "sending",
    sentBytes: initialSentBytes,
    totalBytes,
    etaSeconds: null,
    hasLocalCopy: true,
    localSegmentCount: local.localSegmentCount,
    localSegments: local.localSegments,
    errorDetail: null,
  }));

  try {
    for (const seg of unsentComplete) {
      if (ctx.isCancelled()) return null;
      ctx.abortSignal.throwIfAborted();
      if (ctx.discardedTakes.has(seg.takeIndex)) continue;
      const wav = await sink.read(seg.wavPath);
      if (ctx.isCancelled()) return null;
      if (!wav || wav.byteLength <= RECORD_UPLOAD_WAV_HEADER) continue;
      const remoteSeg = findRemoteRow(
        remoteSegments,
        seg.takeIndex,
        seg.segmentIndex,
        ctx.bootstrap.participant_id,
      );
      const key = segKey(seg);
      let lastSegAckedParts = remoteSeg?.acked_parts.length ?? 0;

      await uploadKeeperWav({
        wav,
        takeIndex: seg.takeIndex,
        segmentIndex: seg.segmentIndex,
        transport: ctx.transport,
        ackedParts: remoteSeg?.acked_parts ?? [],
        fileAck: false,
        joinOffsetMs: seg.joinOffsetMs,
        clippingRegions: seg.clippingRegions,
        clippingTruncated: seg.clippingTruncated,
        signal: ctx.abortSignal,
        onProgress: (progress) => {
          if (ctx.isCancelled() || ctx.pausedRef.current) return;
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
          ctx.report((prev) => ({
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
      }).catch((error: unknown) => {
        if (!isDiscardedRefusal(error)) throw error;
        ctx.discardedTakes.add(seg.takeIndex);
      });
      if (ctx.isCancelled()) return null;
    }
  } catch (err) {
    ctx.failRun(err);
    return null;
  }

  return totalBytes;
}

async function pendingCopy(ctx: RunRecoveryUploadPassArgs, sink: ByteSink) {
  const { session_id, participant_id } = ctx.bootstrap;
  return keeperDownloadAvailability(
    sink,
    session_id,
    participant_id,
    ctx.maxTakeRef.current,
  ).catch(() => ({ available: false, waiting: false, unavailable: true }));
}

// Remote acknowledgements and local markers describe different things. Even if
// the server has every expected index, a new local recording may still be held.
async function waitingForRoom(
  ctx: RunRecoveryUploadPassArgs,
  sink: ByteSink,
  local: LocalFlags,
) {
  const copyLimits = await pendingCopy(ctx, sink);
  if (ctx.isCancelled()) return;
  ctx.report((prev) => ({
    ...prev,
    phase: "error",
    hasLocalCopy: true,
    copyLimits,
    localSegments: local.stranded,
    localSegmentCount: local.localSegmentCount,
    etaSeconds: null,
    errorDetail: null,
  }));
}

async function verifyRemoteUploads(
  ctx: RunRecoveryUploadPassArgs,
  sink: ByteSink,
  local: LocalFlags,
  totalBytes: number,
): Promise<void> {
  try {
    const verified = await ctx.transport.status(ctx.abortSignal);
    if (ctx.isCancelled() || ctx.pausedRef.current) return;
    ctx.onFetchedRows(verified.segments);

    const allVerified = await reclaimLandedSegments(
      ctx,
      sink,
      local.complete,
      verified.segments,
    );

    /* Files may be gone by now: a pause does not keep that unsaid. */
    if (ctx.isCancelled()) return;
    const verifiedAllRemote = await confirmRecoveryInventory(
      ctx,
      sink,
      verified.segments,
    );
    if (ctx.isCancelled()) return;
    if (allVerified && local.waiting) {
      await waitingForRoom(ctx, sink, local);
    } else if (allVerified && verifiedAllRemote === "saved") {
      ctx.report({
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
      ctx.report({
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
      ctx.scheduleNext(ctx.verifyPollMs);
    }
  } catch (err) {
    ctx.failRun(err);
  }
}

/** Run one recovery scan, upload, and verification pass. */
export async function runRecoveryUploadPass(
  ctx: RunRecoveryUploadPassArgs,
): Promise<void> {
  let sink: ByteSink;
  try {
    sink = await ctx.openSink();
  } catch {
    reportStorageFallback(ctx);
    return;
  }
  if (ctx.isCancelled()) return;

  let scan: Awaited<ReturnType<typeof scanParticipantKeepers>>;
  try {
    await reconcileInventory(
      sink,
      ctx.bootstrap.session_id,
      ctx.bootstrap.participant_id,
      ctx.bootstrap.takes,
    );
    scan = await scanParticipantKeepers(
      sink,
      ctx.bootstrap.session_id,
      ctx.bootstrap.participant_id,
      ctx.bootstrapMaxTake,
    );
  } catch {
    reportStorageFallback(ctx);
    return;
  }
  if (ctx.isCancelled()) return;

  /* Not awaited: the direct route has no use for the answer. */
  void hasRoomTone(
    sink,
    ctx.bootstrap.session_id,
    ctx.bootstrap.participant_id,
  ).then((tone) => {
    if (!ctx.isCancelled()) ctx.onRoomTone(tone);
  });
  ctx.maxTakeRef.current = Math.max(ctx.bootstrapMaxTake, scan.maxTakeIndex);

  let local = computeLocalFlags(scan.segments, ctx.discardedTakes);
  let recoveryWriteError: string | null = null;
  if (local.recoverable.length > 0) {
    const recovered = await recoverLocalSegments(ctx, sink, local.recoverable);
    if (!recovered) return;
    local = recovered.local ?? local;
    recoveryWriteError = recovered.recoveryWriteError;
  }

  if (local.waiting || local.unrecoverable.length) {
    const copyLimits = await pendingCopy(ctx, sink);
    if (ctx.isCancelled()) return;
    ctx.report((prev) => ({
      ...prev,
      hasLocalCopy: local.hasLocalCopy,
      copyLimits:
        copyLimits.waiting || copyLimits.unavailable ? copyLimits : undefined,
      localSegmentCount: local.localSegmentCount,
      localSegments: local.localSegments,
    }));
  } else {
    ctx.report((prev) =>
      prev.copyLimits ? { ...prev, copyLimits: undefined } : prev,
    );
  }
  const remote = await fetchRemoteStatus(ctx, local);
  if (!remote) return;

  ctx.onFetchedRows(remote.segments);

  if (recoveryWriteError !== null && local.recoverable.length > 0) {
    ctx.report((prev) => ({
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
  await reclaimLandedSegments(ctx, sink, local.complete, remote.segments);
  if (ctx.isCancelled()) return;

  const unsentComplete = local.complete.filter((seg) => {
    const remoteSeg = findRemoteRow(
      remote.segments,
      seg.takeIndex,
      seg.segmentIndex,
      ctx.bootstrap.participant_id,
    );
    return !remoteSeg?.file_ack;
  });

  if (unsentComplete.length === 0) {
    try {
      const remoteAllDone = await confirmRecoveryInventory(
        ctx,
        sink,
        remote.segments,
      );
      if (ctx.isCancelled()) return;
      if (local.waiting) await waitingForRoom(ctx, sink, local);
      else handleUnsentComplete(local, remoteAllDone, ctx.report);
    } catch (error) {
      ctx.failRun(error);
    }
    return;
  }

  const discardedBefore = ctx.discardedTakes.size;
  const totalBytes = await uploadUnsentSegments(
    ctx,
    sink,
    local,
    remote.segments,
    unsentComplete,
  );
  if (totalBytes === null) return;
  if (ctx.isCancelled() || ctx.pausedRef.current) return;

  if (ctx.discardedTakes.size > discardedBefore) {
    // What is left to save has changed: look again without those takes.
    ctx.scheduleNext(0);
    return;
  }

  // Never equate 100% bytes transferred with done: verify file_ack with the host.
  ctx.report((prev) => ({
    ...prev,
    phase: "verifying",
    sentBytes: totalBytes,
    totalBytes,
    etaSeconds: null,
    errorDetail: null,
  }));

  await verifyRemoteUploads(ctx, sink, local, totalBytes);
}
