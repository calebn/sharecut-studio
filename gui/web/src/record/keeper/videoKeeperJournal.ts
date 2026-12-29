/**
 * Pure browser video keeper journal, 2 s fragment crash-recovery planner,
 * and 5 s sync ledger engine (`VID-13` Slice 2, `#6040` / `#6110`).
 */

import {
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_CAPTURE_SEGMENT_SEC,
  VIDEO_RUNG_SPECS,
  type VideoRungId,
} from "./videoCapabilities";
import {
  resolveVideoCodecForRung,
  type SegmentRotationReason,
} from "./videoSegmentPolicy";

export const FRAGMENT_DURATION_SEC = VIDEO_CAPTURE_FRAGMENT_SEC;
export const SEGMENT_ROTATE_SEC = VIDEO_CAPTURE_SEGMENT_SEC;
export const SYNC_LEDGER_INTERVAL_SEC = 5;
export const K2_MAX_CRASH_LOSS_SEC = 2.5;
export const K3_MAX_CRASH_LOSS_SEC = 4.0;

export type BrowserKeeperTier = "K2" | "K3";
export type ActiveVideoRungId = Exclude<VideoRungId, "audio-only">;

export type CommittedFragmentRecord = {
  readonly fragmentSeq: number;
  readonly byteStart: number;
  readonly byteEnd: number;
  readonly durationSec: number;
  readonly ptsEndSec: number;
};

export type PendingFragmentInput = {
  readonly fragmentSeq?: number;
  readonly bytes: number;
  readonly durationSec?: number;
  readonly ptsSec: number;
};

export type SealedSegmentRecord = {
  readonly segmentIndex: number;
  readonly tier: BrowserKeeperTier;
  readonly rung: ActiveVideoRungId;
  readonly codec: string;
  readonly durableLenBytes: number;
  readonly durableDurationSec: number;
  readonly fragmentCount: number;
  readonly committedFragments: readonly CommittedFragmentRecord[];
  readonly segmentStartedSec: number;
  readonly segmentEndedSec: number;
  readonly rotationReason: Exclude<SegmentRotationReason, "crash_recovery">;
};

export type KeeperJournalState = {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly tier: BrowserKeeperTier;
  readonly rung: ActiveVideoRungId;
  readonly codec: string;
  readonly segmentIndex: number;
  readonly segmentStartedSec: number;
  readonly durableLenBytes: number;
  readonly durableDurationSec: number;
  readonly pendingBytes: number;
  readonly pendingDurationSec: number;
  readonly totalDurableBytes: number;
  readonly totalDurableDurationSec: number;
  readonly committedFragments: readonly CommittedFragmentRecord[];
  readonly pendingFragments: readonly {
    readonly fragmentSeq: number;
    readonly bytes: number;
    readonly durationSec: number;
    readonly ptsSec: number;
  }[];
  readonly sealedSegments: readonly SealedSegmentRecord[];
  readonly lastCommittedSeq: number | null;
  readonly lastCommittedPtsSec: number;
  readonly lastEnqueuedPtsSec: number;
  readonly nextFragmentSeq: number;
  readonly flushedCount: number;
};

export type SyncLedgerSample = {
  readonly mediaPtsSec: number;
  readonly audioClockSec: number;
  readonly wallClockMs: number;
  readonly segmentIndex: number;
  readonly durableLenBytes: number;
  readonly rung?: ActiveVideoRungId;
};

const REASON_LIST =
  "|duration_cap|rung_change|pause|rejoin|size_cap|session_quota|stop|";

const roundSec = (sec: number): number =>
  Math.round(sec * 1_000_000) / 1_000_000 || 0;
const fail = (msg: string): never => {
  throw new RangeError(msg);
};
const asObj = (v: unknown, k: string): Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : fail(k);
const asStr = (v: unknown, k: string): string =>
  typeof v === "string" && v.trim().length > 0 ? v : fail(k);
const asInt = (v: unknown, k: string, min = 0): number =>
  typeof v === "number" && Number.isSafeInteger(v) && v >= min
    ? v || 0
    : fail(k);
const asFin = (v: unknown, k: string, pos = false): number =>
  typeof v === "number" && Number.isFinite(v) && (pos ? v > 0 : v >= 0)
    ? v || 0
    : fail(k);
const optInt = (v: unknown, k: string, d: number): number =>
  v === undefined ? d : asInt(v, k);
const optFin = (v: unknown, k: string, d: number, pos = false): number =>
  v === undefined ? d : asFin(v, k, pos);
const asTier = (v: unknown, k: string): BrowserKeeperTier =>
  v === "K2" || v === "K3" ? v : fail(k);
const asRung = (v: unknown, k: string): ActiveVideoRungId =>
  typeof v === "string" &&
  v !== "audio-only" &&
  Object.hasOwn(VIDEO_RUNG_SPECS, v)
    ? (v as ActiveVideoRungId)
    : fail(k);
const asReason = (
  v: unknown,
): Exclude<SegmentRotationReason, "crash_recovery"> =>
  typeof v === "string" && !v.includes("|") && REASON_LIST.includes(`|${v}|`)
    ? (v as Exclude<SegmentRotationReason, "crash_recovery">)
    : fail("invalid reason");
const optBool = (v: unknown, k: string, d: boolean): boolean =>
  v === undefined ? d : typeof v === "boolean" ? v : fail(k);

function assertJournal(j: KeeperJournalState): void {
  const r = asObj(j, "journal");
  asStr(j.cameraId, "cameraId");
  asStr(j.codec, "codec");
  asTier(j.tier, "tier");
  asRung(j.rung, "rung");
  for (const k of "takeIndex,segmentIndex,durableLenBytes,pendingBytes,totalDurableBytes,nextFragmentSeq,flushedCount".split(
    ",",
  ))
    asInt(r[k], k);
  for (const k of "segmentStartedSec,durableDurationSec,pendingDurationSec,totalDurableDurationSec,lastCommittedPtsSec,lastEnqueuedPtsSec".split(
    ",",
  ))
    asFin(r[k], k);
  if (
    !Array.isArray(j.committedFragments) ||
    !Array.isArray(j.pendingFragments) ||
    !Array.isArray(j.sealedSegments)
  )
    fail("journal arrays");
}

export function createKeeperJournal(input: {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly tier: BrowserKeeperTier;
  readonly initialRung: ActiveVideoRungId;
  readonly segmentIndex?: number;
  readonly startCaptureSec?: number;
}): KeeperJournalState {
  asObj(input, "input");
  const tier = asTier(input.tier, "tier");
  const rung = asRung(input.initialRung, "initialRung");
  const startSec = optFin(input.startCaptureSec, "startCaptureSec", 0);
  const codec =
    resolveVideoCodecForRung(tier, rung) ?? fail(`No codec for ${rung}`);
  return {
    cameraId: asStr(input.cameraId, "cameraId"),
    takeIndex: asInt(input.takeIndex, "takeIndex"),
    tier,
    rung,
    codec,
    segmentIndex: optInt(input.segmentIndex, "segmentIndex", 0),
    segmentStartedSec: startSec,
    durableLenBytes: 0,
    durableDurationSec: 0,
    pendingBytes: 0,
    pendingDurationSec: 0,
    totalDurableBytes: 0,
    totalDurableDurationSec: 0,
    committedFragments: [],
    pendingFragments: [],
    sealedSegments: [],
    lastCommittedSeq: null,
    lastCommittedPtsSec: startSec,
    lastEnqueuedPtsSec: startSec,
    nextFragmentSeq: 0,
    flushedCount: 0,
  };
}

export function appendPendingFragment(
  j: KeeperJournalState,
  fragment: PendingFragmentInput,
): KeeperJournalState {
  assertJournal(j);
  asObj(fragment, "fragment");
  const bytes = asInt(fragment.bytes, "bytes", 1);
  const dur = optFin(fragment.durationSec, "dur", FRAGMENT_DURATION_SEC, true);
  const ptsSec = asFin(fragment.ptsSec, "ptsSec", true);
  if (
    ptsSec <= j.lastEnqueuedPtsSec ||
    (fragment.fragmentSeq !== undefined &&
      asInt(fragment.fragmentSeq, "seq") !== j.nextFragmentSeq)
  ) {
    fail("out-of-order fragment");
  }
  const nextPending = j.pendingBytes + bytes;
  const maxCheck =
    Number.isSafeInteger(nextPending) &&
    Number.isSafeInteger(j.durableLenBytes + nextPending) &&
    Number.isSafeInteger(j.totalDurableBytes + nextPending) &&
    Number.isSafeInteger(j.nextFragmentSeq + 1);
  if (!maxCheck) fail("safe integer overflow");
  return {
    ...j,
    pendingBytes: nextPending,
    pendingDurationSec: roundSec(j.pendingDurationSec + dur),
    pendingFragments: [
      ...j.pendingFragments,
      { fragmentSeq: j.nextFragmentSeq, bytes, durationSec: dur, ptsSec },
    ],
    nextFragmentSeq: j.nextFragmentSeq + 1,
    lastEnqueuedPtsSec: ptsSec,
  };
}

export function commitFlush(
  j: KeeperJournalState,
  input?: { readonly fragmentCount?: number },
): KeeperJournalState {
  assertJournal(j);
  if (input !== undefined) asObj(input, "input");
  const pend = j.pendingFragments;
  const count = optInt(input?.fragmentCount, "fragmentCount", pend.length);
  if (count > pend.length) fail("fragmentCount > pending");
  if (count === 0) return j;

  const toCommit = pend.slice(0, count);
  const rem = pend.slice(count);
  const added: CommittedFragmentRecord[] = [];
  let cursor = j.durableLenBytes;
  let addedDur = 0;
  for (const frag of toCommit) {
    const byteEnd = cursor + frag.bytes;
    if (!Number.isSafeInteger(byteEnd)) fail("byteEnd overflow");
    added.push({
      fragmentSeq: frag.fragmentSeq,
      byteStart: cursor,
      byteEnd,
      durationSec: frag.durationSec,
      ptsEndSec: frag.ptsSec,
    });
    cursor = byteEnd;
    addedDur = roundSec(addedDur + frag.durationSec);
  }
  const nextTotal = j.totalDurableBytes + (cursor - j.durableLenBytes);
  const last = toCommit[toCommit.length - 1];
  if (!Number.isSafeInteger(nextTotal) || !last)
    throw new RangeError("commitFlush overflow");

  return {
    ...j,
    durableLenBytes: cursor,
    durableDurationSec: roundSec(j.durableDurationSec + addedDur),
    totalDurableBytes: nextTotal,
    totalDurableDurationSec: roundSec(j.totalDurableDurationSec + addedDur),
    pendingBytes: rem.reduce((s, f) => s + f.bytes, 0),
    pendingDurationSec: rem.reduce((s, f) => roundSec(s + f.durationSec), 0),
    committedFragments: [...j.committedFragments, ...added],
    pendingFragments: rem,
    lastCommittedSeq: last.fragmentSeq,
    lastCommittedPtsSec: last.ptsSec,
    flushedCount: j.flushedCount + 1,
  };
}

/** Takes back what the open segment holds of the fragments that begin at *endSec* or later. */
export function dropFragmentsFrom(
  j: KeeperJournalState,
  endSec: number,
): KeeperJournalState {
  const kept = j.committedFragments.filter(
    (f) => roundSec(f.ptsEndSec - f.durationSec) < endSec,
  );
  if (kept.length === j.committedFragments.length) return j;
  const last = kept.at(-1);
  const durableLenBytes = last?.byteEnd ?? 0;
  const durableDurationSec = roundSec(
    kept.reduce((sum, f) => sum + f.durationSec, 0),
  );
  return {
    ...j,
    durableLenBytes,
    durableDurationSec,
    totalDurableBytes:
      j.totalDurableBytes - j.durableLenBytes + durableLenBytes,
    totalDurableDurationSec: roundSec(
      j.totalDurableDurationSec - j.durableDurationSec + durableDurationSec,
    ),
    committedFragments: kept,
    lastCommittedSeq: last?.fragmentSeq ?? null,
    lastCommittedPtsSec: last?.ptsEndSec ?? j.segmentStartedSec,
  };
}

export function rotateSegment(
  j: KeeperJournalState,
  input: {
    readonly reason: Exclude<SegmentRotationReason, "crash_recovery">;
    readonly nextRung?: ActiveVideoRungId;
    readonly flushPending?: boolean;
  },
): KeeperJournalState {
  assertJournal(j);
  asObj(input, "input");
  const reason = asReason(input.reason);
  const nextRung =
    input.nextRung === undefined ? j.rung : asRung(input.nextRung, "nextRung");
  const flushPending = optBool(input.flushPending, "flushPending", true);
  if (!flushPending && j.pendingBytes > 0) fail("unflushed pending bytes");

  const flushed = flushPending ? commitFlush(j) : j;
  if (!Number.isSafeInteger(flushed.segmentIndex + 1))
    fail("segmentIndex overflow");
  const nextCodec =
    resolveVideoCodecForRung(flushed.tier, nextRung) ?? fail("no codec");

  return {
    ...flushed,
    segmentIndex: flushed.segmentIndex + 1,
    rung: nextRung,
    codec: nextCodec,
    segmentStartedSec: flushed.lastCommittedPtsSec,
    durableLenBytes: 0,
    durableDurationSec: 0,
    committedFragments: [],
    sealedSegments: [
      ...flushed.sealedSegments,
      {
        segmentIndex: flushed.segmentIndex,
        tier: flushed.tier,
        rung: flushed.rung,
        codec: flushed.codec,
        durableLenBytes: flushed.durableLenBytes,
        durableDurationSec: flushed.durableDurationSec,
        fragmentCount: flushed.committedFragments.length,
        committedFragments: flushed.committedFragments,
        segmentStartedSec: flushed.segmentStartedSec,
        segmentEndedSec: flushed.lastCommittedPtsSec,
        rotationReason: reason,
      },
    ],
  };
}

/** The open segment at another rung, which only an empty one can take. */
export function withRung(
  j: KeeperJournalState,
  rung: ActiveVideoRungId,
): KeeperJournalState {
  if (j.durableLenBytes + j.pendingBytes > 0) fail("segment is not empty");
  const codec = resolveVideoCodecForRung(j.tier, rung) ?? fail("no codec");
  return { ...j, rung, codec };
}

export function planDurableUploadRead(
  journal: KeeperJournalState,
  requestedOffset: number,
  maxChunkBytes: number,
) {
  assertJournal(journal);
  const off = asInt(requestedOffset, "requestedOffset");
  const cap = asInt(maxChunkBytes, "maxChunkBytes", 1);
  const startBytes = Math.min(off, journal.durableLenBytes);
  const byteLength = Math.min(cap, journal.durableLenBytes - startBytes);
  const endBytes = startBytes + byteLength;
  return {
    segmentIndex: journal.segmentIndex,
    startBytes,
    endBytes,
    byteLength,
    durableLenBytes: journal.durableLenBytes,
    excludedPendingBytes: journal.pendingBytes,
    hasMoreDurable: endBytes < journal.durableLenBytes,
  };
}

function validateSnapshotFragments(
  fragments: readonly CommittedFragmentRecord[],
  durableLenBytes: number,
  lastCommittedPtsSec: number,
  segmentStartedSec?: number,
): void {
  let expectedStart = 0;
  let prevSeq = -1;
  let prevPts = segmentStartedSec ?? -1;
  for (let i = 0; i < fragments.length; i += 1) {
    const f = asObj(fragments[i], `committedFragments[${String(i)}]`);
    const seq = asInt(f.fragmentSeq, "fragmentSeq");
    const start = asInt(f.byteStart, "byteStart");
    const end = asInt(f.byteEnd, "byteEnd", 1);
    asFin(f.durationSec, "durationSec", true);
    const ptsEnd = asFin(f.ptsEndSec, "ptsEndSec", true);
    if (
      seq <= prevSeq ||
      start !== expectedStart ||
      end <= start ||
      ptsEnd <= prevPts ||
      ptsEnd > lastCommittedPtsSec + 1e-9
    ) {
      fail("invalid committedFragments");
    }
    expectedStart = end;
    prevSeq = seq;
    prevPts = ptsEnd;
  }
  if (expectedStart !== durableLenBytes)
    fail("committedFragments end !== durableLenBytes");
}

export function recoverJournalAfterCrash(input: {
  readonly snapshot: {
    readonly durableLenBytes: number;
    readonly durableDurationSec: number;
    readonly tier: BrowserKeeperTier;
    readonly lastCommittedPtsSec: number;
    readonly segmentStartedSec?: number;
    readonly committedFragments?: readonly CommittedFragmentRecord[];
  };
  readonly observedFileBytes: number;
  readonly captureClockSec: number;
}) {
  asObj(input, "input");
  const snap = asObj(input.snapshot, "snapshot");
  const tier = asTier(snap.tier, "snapshot.tier");
  const durableLen = asInt(snap.durableLenBytes, "durableLenBytes");
  const durableDur = asFin(snap.durableDurationSec, "durableDurationSec");
  const lastPts = asFin(snap.lastCommittedPtsSec, "lastCommittedPtsSec");
  const segStart = optFin(
    snap.segmentStartedSec,
    "segmentStartedSec",
    Math.max(0, roundSec(lastPts - durableDur)),
  );
  const observed = asInt(input.observedFileBytes, "observedFileBytes");
  const clockSec = asFin(input.captureClockSec, "captureClockSec");
  if (segStart > lastPts || clockSec < lastPts)
    fail("invalid recovery timestamps");

  let frags: readonly CommittedFragmentRecord[] | undefined;
  if (snap.committedFragments !== undefined) {
    if (!Array.isArray(snap.committedFragments)) fail("committedFragments");
    frags = snap.committedFragments as readonly CommittedFragmentRecord[];
    validateSnapshotFragments(
      frags,
      durableLen,
      lastPts,
      snap.segmentStartedSec === undefined ? undefined : segStart,
    );
  }

  let truncateTo = durableLen;
  let recDur = durableDur;
  let recPts = lastPts;
  if (observed < durableLen) {
    truncateTo = 0;
    recDur = 0;
    recPts = segStart;
    for (const frag of frags ?? []) {
      if (frag.byteEnd > observed) break;
      truncateTo = frag.byteEnd;
      recDur = roundSec(recDur + frag.durationSec);
      recPts = frag.ptsEndSec;
    }
  }

  const lostSec = roundSec(Math.max(0, clockSec - recPts));
  const budget = tier === "K2" ? K2_MAX_CRASH_LOSS_SEC : K3_MAX_CRASH_LOSS_SEC;
  return {
    tier,
    truncateToBytes: truncateTo,
    readyToUploadBytes: truncateTo,
    discardedTrailingBytes: observed - truncateTo,
    corruptBytesRemaining: 0 as const,
    recoveredDurationSec: recDur,
    recoveredPtsSec: recPts,
    estimatedLostSec: lostSec,
    maxLossBudgetSec: budget,
    withinTierLossBudget: lostSec <= budget,
  };
}

function parseLedgerSample(sample: unknown, label: string): SyncLedgerSample {
  const r = asObj(sample, label);
  return {
    mediaPtsSec: asFin(r.mediaPtsSec, `${label}.mediaPtsSec`),
    audioClockSec: asFin(r.audioClockSec, `${label}.audioClockSec`),
    wallClockMs: asFin(r.wallClockMs, `${label}.wallClockMs`),
    segmentIndex: asInt(r.segmentIndex, `${label}.segmentIndex`),
    durableLenBytes: asInt(r.durableLenBytes, `${label}.durableLenBytes`),
    ...(r.rung !== undefined ? { rung: asRung(r.rung, `${label}.rung`) } : {}),
  };
}

function validateLedgerList(
  ledger: readonly SyncLedgerSample[],
): SyncLedgerSample[] {
  if (!Array.isArray(ledger)) fail("ledger must be an array");
  let p: SyncLedgerSample | null = null;
  return ledger.map((raw, i) => {
    const c = parseLedgerSample(raw, `ledger[${String(i)}]`);
    const badSeq =
      p &&
      (c.mediaPtsSec < p.mediaPtsSec ||
        c.audioClockSec < p.audioClockSec ||
        c.wallClockMs < p.wallClockMs ||
        c.segmentIndex < p.segmentIndex);
    const badBytes =
      p &&
      c.segmentIndex === p.segmentIndex &&
      c.durableLenBytes < p.durableLenBytes;
    if (badSeq || badBytes) fail("sync ledger monotonicity violated");
    p = c;
    return c;
  });
}

export function shouldEmitLedgerSample(
  lastMediaPtsSec: number | null,
  currentMediaPtsSec: number,
  intervalSec = SYNC_LEDGER_INTERVAL_SEC,
): boolean {
  const last =
    lastMediaPtsSec === null ? null : asFin(lastMediaPtsSec, "lastMediaPtsSec");
  const curr = asFin(currentMediaPtsSec, "currentMediaPtsSec");
  const interval = asFin(intervalSec, "intervalSec", true);
  if (curr < (last ?? 0)) fail("currentMediaPtsSec < lastMediaPtsSec");
  return last === null || curr - last >= interval - 1e-9;
}

export function recordLedgerSample(
  ledger: readonly SyncLedgerSample[],
  sample: SyncLedgerSample,
): readonly SyncLedgerSample[] {
  if (!Array.isArray(ledger)) fail("ledger must be an array");
  return validateLedgerList([...ledger, sample]);
}

export function validateSyncLedger(
  ledger: readonly SyncLedgerSample[],
  maxIntervalGapSec = SYNC_LEDGER_INTERVAL_SEC,
) {
  const allowedGap = asFin(maxIntervalGapSec, "maxIntervalGapSec", true);
  const valid = validateLedgerList(ledger);
  const first = valid[0];
  let maxGap = 0;
  let maxDrift = 0;
  const violations: string[] = [];
  for (let i = 1; i < valid.length; i += 1) {
    const [prev, curr] = [valid[i - 1], valid[i]];
    if (!prev || !curr || !first) continue;
    const gap = roundSec(curr.mediaPtsSec - prev.mediaPtsSec);
    maxGap = Math.max(maxGap, gap);
    if (gap > allowedGap + 1e-9)
      violations.push(`Gap ${String(gap)}s > ${String(allowedGap)}s`);
    const d =
      curr.audioClockSec -
      first.audioClockSec -
      (curr.mediaPtsSec - first.mediaPtsSec);
    maxDrift = Math.max(maxDrift, roundSec(Math.abs(d)));
  }
  return {
    valid: violations.length === 0,
    sampleCount: valid.length,
    maxIntervalGapSec: maxGap,
    maxClockDriftSec: maxDrift,
    violations,
  };
}
