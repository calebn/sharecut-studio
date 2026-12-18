import { describe, expect, it } from "vitest";
import {
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_CAPTURE_SEGMENT_SEC,
  VIDEO_RUNG_SPECS,
} from "./videoCapabilities";
import {
  type ActiveVideoRungId,
  appendPendingFragment,
  type BrowserKeeperTier,
  type CommittedFragmentRecord,
  commitFlush,
  createKeeperJournal,
  FRAGMENT_DURATION_SEC,
  K2_MAX_CRASH_LOSS_SEC,
  K3_MAX_CRASH_LOSS_SEC,
  planDurableUploadRead,
  recordLedgerSample,
  recoverJournalAfterCrash,
  rotateSegment,
  SEGMENT_ROTATE_SEC,
  SYNC_LEDGER_INTERVAL_SEC,
  type SyncLedgerSample,
  shouldEmitLedgerSample,
  validateSyncLedger,
} from "./videoKeeperJournal";

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

describe("videoKeeperJournal", () => {
  it("exposes canonical #6040 constants aligned with videoCapabilities", () => {
    expect(FRAGMENT_DURATION_SEC).toBe(VIDEO_CAPTURE_FRAGMENT_SEC);
    expect(FRAGMENT_DURATION_SEC).toBe(2);
    expect(SEGMENT_ROTATE_SEC).toBe(VIDEO_CAPTURE_SEGMENT_SEC);
    expect(SEGMENT_ROTATE_SEC).toBe(300);
    expect(SYNC_LEDGER_INTERVAL_SEC).toBe(5);
    expect(K2_MAX_CRASH_LOSS_SEC).toBe(2.5);
    expect(K3_MAX_CRASH_LOSS_SEC).toBe(4.0);
  });

  it("initializes immutable journal state and separates pending appends from durable flushes", () => {
    const initial = createKeeperJournal({
      cameraId: "cam-host",
      takeIndex: 1,
      tier: "K2",
      initialRung: "4k30",
      segmentIndex: 0,
      startCaptureSec: 0,
    });

    expect(initial.codec).toBe(VIDEO_RUNG_SPECS["4k30"].codecString);
    expect(initial.durableLenBytes).toBe(0);
    expect(initial.durableDurationSec).toBe(0);
    expect(initial.pendingBytes).toBe(0);
    expect(initial.pendingDurationSec).toBe(0);
    expect(initial.committedFragments).toEqual([]);
    expect(initial.pendingFragments).toEqual([]);
    expect(initial.sealedSegments).toEqual([]);
    expect(initial.lastCommittedSeq).toBeNull();
    expect(initial.lastCommittedPtsSec).toBe(0);
    expect(initial.lastEnqueuedPtsSec).toBe(0);
    expect(initial.nextFragmentSeq).toBe(0);
    expect(initial.flushedCount).toBe(0);

    const after1 = appendPendingFragment(initial, {
      bytes: 1_250_000,
      ptsSec: 2,
    });
    const after2 = appendPendingFragment(after1, {
      fragmentSeq: 1,
      bytes: 1_300_000,
      durationSec: 2,
      ptsSec: 4,
    });
    const after3 = appendPendingFragment(after2, {
      bytes: 1_100_000,
      ptsSec: 6,
    });

    // Original state remains untouched.
    expect(initial.pendingFragments).toHaveLength(0);
    // Append NEVER advances durable byte or duration counters.
    expect(after3.durableLenBytes).toBe(0);
    expect(after3.durableDurationSec).toBe(0);
    expect(after3.totalDurableBytes).toBe(0);
    expect(after3.committedFragments).toHaveLength(0);
    expect(after3.lastCommittedSeq).toBeNull();
    expect(after3.lastCommittedPtsSec).toBe(0);
    expect(after3.flushedCount).toBe(0);

    expect(after3.pendingBytes).toBe(3_650_000);
    expect(after3.pendingDurationSec).toBe(6);
    expect(after3.nextFragmentSeq).toBe(3);
    expect(after3.lastEnqueuedPtsSec).toBe(6);

    // Partial flush of 2 fragments leaves fragment 2 pending.
    const partial = commitFlush(after3, { fragmentCount: 2 });
    expect(partial.durableLenBytes).toBe(2_550_000);
    expect(partial.durableDurationSec).toBe(4);
    expect(partial.totalDurableBytes).toBe(2_550_000);
    expect(partial.pendingBytes).toBe(1_100_000);
    expect(partial.pendingDurationSec).toBe(2);
    expect(partial.lastCommittedSeq).toBe(1);
    expect(partial.lastCommittedPtsSec).toBe(4);
    expect(partial.flushedCount).toBe(1);
    expect(partial.committedFragments).toEqual([
      {
        fragmentSeq: 0,
        byteStart: 0,
        byteEnd: 1_250_000,
        durationSec: 2,
        ptsEndSec: 2,
      },
      {
        fragmentSeq: 1,
        byteStart: 1_250_000,
        byteEnd: 2_550_000,
        durationSec: 2,
        ptsEndSec: 4,
      },
    ]);
    expect(partial.pendingFragments).toHaveLength(1);

    // Zero-count flush is a no-op.
    const zeroNoOp = commitFlush(partial, { fragmentCount: 0 });
    expect(zeroNoOp).toBe(partial);

    // Full flush promotes remaining pending fragment; subsequent empty flush is a no-op.
    const flushedAll = commitFlush(partial);
    expect(flushedAll.durableLenBytes).toBe(3_650_000);
    expect(flushedAll.durableDurationSec).toBe(6);
    expect(flushedAll.pendingBytes).toBe(0);
    expect(flushedAll.pendingDurationSec).toBe(0);
    expect(flushedAll.lastCommittedSeq).toBe(2);
    expect(flushedAll.lastCommittedPtsSec).toBe(6);
    expect(flushedAll.flushedCount).toBe(2);
    expect(commitFlush(flushedAll)).toBe(flushedAll);
  });

  it("clamps upload reads strictly to durableLenBytes and never exposes pending bytes", () => {
    let journal = createKeeperJournal({
      cameraId: "cam-guest",
      takeIndex: 0,
      tier: "K3",
      initialRung: "1080p30",
    });
    journal = appendPendingFragment(journal, { bytes: 500_000, ptsSec: 2 });
    journal = commitFlush(journal);
    journal = appendPendingFragment(journal, { bytes: 400_000, ptsSec: 4 });

    const chunk1 = planDurableUploadRead(journal, 0, 300_000);
    expect(chunk1).toEqual({
      segmentIndex: 0,
      startBytes: 0,
      endBytes: 300_000,
      byteLength: 300_000,
      durableLenBytes: 500_000,
      excludedPendingBytes: 400_000,
      hasMoreDurable: true,
    });

    const chunk2 = planDurableUploadRead(journal, 300_000, 300_000);
    expect(chunk2).toEqual({
      segmentIndex: 0,
      startBytes: 300_000,
      endBytes: 500_000,
      byteLength: 200_000,
      durableLenBytes: 500_000,
      excludedPendingBytes: 400_000,
      hasMoreDurable: false,
    });
    expect(chunk2.endBytes).toBeLessThanOrEqual(journal.durableLenBytes);

    const pastDurable = planDurableUploadRead(journal, 650_000, 100_000);
    expect(pastDurable.startBytes).toBe(500_000);
    expect(pastDurable.endBytes).toBe(500_000);
    expect(pastDurable.byteLength).toBe(0);
    expect(pastDurable.excludedPendingBytes).toBe(400_000);
    expect(pastDurable.hasMoreDurable).toBe(false);
  });

  it("rotates segments at 5-minute boundaries and across rung changes while tracking totals", () => {
    let journal = createKeeperJournal({
      cameraId: "cam-host",
      takeIndex: 2,
      tier: "K2",
      initialRung: "4k30",
    });

    // 150 x 2s fragments = 300s (SEGMENT_ROTATE_SEC).
    for (let i = 0; i < 150; i += 1) {
      journal = appendPendingFragment(journal, {
        bytes: 1_000_000,
        ptsSec: (i + 1) * FRAGMENT_DURATION_SEC,
      });
    }
    expect(journal.pendingDurationSec).toBe(SEGMENT_ROTATE_SEC);

    // flushPending: false must reject when pending bytes exist.
    expect(() =>
      rotateSegment(journal, {
        reason: "duration_cap",
        flushPending: false,
      }),
    ).toThrow(RangeError);

    // Default rotate auto-flushes pending fragments and seals segment 0.
    const rotated = rotateSegment(journal, {
      reason: "duration_cap",
      nextRung: "1080p60",
    });
    expect(rotated.segmentIndex).toBe(1);
    expect(rotated.rung).toBe("1080p60");
    expect(rotated.codec).toBe(VIDEO_RUNG_SPECS["1080p60"].codecString);
    expect(rotated.durableLenBytes).toBe(0);
    expect(rotated.durableDurationSec).toBe(0);
    expect(rotated.committedFragments).toEqual([]);
    expect(rotated.pendingBytes).toBe(0);
    expect(rotated.segmentStartedSec).toBe(300);
    expect(rotated.totalDurableBytes).toBe(150_000_000);
    expect(rotated.totalDurableDurationSec).toBe(300);
    expect(rotated.nextFragmentSeq).toBe(150);
    expect(rotated.lastCommittedSeq).toBe(149);
    expect(rotated.sealedSegments).toHaveLength(1);
    expect(rotated.sealedSegments[0]).toMatchObject({
      segmentIndex: 0,
      tier: "K2",
      rung: "4k30",
      codec: VIDEO_RUNG_SPECS["4k30"].codecString,
      durableLenBytes: 150_000_000,
      durableDurationSec: 300,
      fragmentCount: 150,
      segmentStartedSec: 0,
      segmentEndedSec: 300,
      rotationReason: "duration_cap",
    });

    // Empty rotation with flushPending: false succeeds when pendingBytes === 0.
    const rotatedAgain = rotateSegment(rotated, {
      reason: "rung_change",
      nextRung: "720p30",
      flushPending: false,
    });
    expect(rotatedAgain.segmentIndex).toBe(2);
    expect(rotatedAgain.rung).toBe("720p30");
    expect(rotatedAgain.sealedSegments).toHaveLength(2);
  });

  it("plans crash-recovery truncation for trailing unflushed bytes and partial disk flushes", () => {
    const frags: CommittedFragmentRecord[] = [
      {
        fragmentSeq: 10,
        byteStart: 0,
        byteEnd: 400_000,
        durationSec: 2,
        ptsEndSec: 302,
      },
      {
        fragmentSeq: 11,
        byteStart: 400_000,
        byteEnd: 850_000,
        durationSec: 2,
        ptsEndSec: 304,
      },
      {
        fragmentSeq: 12,
        byteStart: 850_000,
        byteEnd: 1_200_000,
        durationSec: 2,
        ptsEndSec: 306,
      },
    ];

    // Case 1: observedFileBytes > durableLenBytes (trailing unflushed partial fragment).
    const trailing = recoverJournalAfterCrash({
      snapshot: {
        durableLenBytes: 1_200_000,
        durableDurationSec: 6,
        tier: "K2",
        lastCommittedPtsSec: 306,
        segmentStartedSec: 300,
        committedFragments: frags,
      },
      observedFileBytes: 1_412_345,
      captureClockSec: 308.1,
    });
    expect(trailing).toEqual({
      tier: "K2",
      truncateToBytes: 1_200_000,
      readyToUploadBytes: 1_200_000,
      discardedTrailingBytes: 212_345,
      corruptBytesRemaining: 0,
      recoveredDurationSec: 6,
      recoveredPtsSec: 306,
      estimatedLostSec: 2.1,
      maxLossBudgetSec: 2.5,
      withinTierLossBudget: true,
    });

    // Case 2: observedFileBytes < durableLenBytes with committedFragments -> clamp to last complete fragment.
    const partialWithFrags = recoverJournalAfterCrash({
      snapshot: {
        durableLenBytes: 1_200_000,
        durableDurationSec: 6,
        tier: "K3",
        lastCommittedPtsSec: 306,
        segmentStartedSec: 300,
        committedFragments: frags,
      },
      observedFileBytes: 900_000,
      captureClockSec: 307.5,
    });
    expect(partialWithFrags).toEqual({
      tier: "K3",
      truncateToBytes: 850_000,
      readyToUploadBytes: 850_000,
      discardedTrailingBytes: 50_000,
      corruptBytesRemaining: 0,
      recoveredDurationSec: 4,
      recoveredPtsSec: 304,
      estimatedLostSec: 3.5,
      maxLossBudgetSec: 4.0,
      withinTierLossBudget: true,
    });

    // Case 3: observedFileBytes < durableLenBytes WITHOUT committedFragments -> truncate to 0.
    const partialNoFrags = recoverJournalAfterCrash({
      snapshot: {
        durableLenBytes: 1_200_000,
        durableDurationSec: 6,
        tier: "K2",
        lastCommittedPtsSec: 306,
      },
      observedFileBytes: 900_000,
      captureClockSec: 307.5,
    });
    expect(partialNoFrags.truncateToBytes).toBe(0);
    expect(partialNoFrags.readyToUploadBytes).toBe(0);
    expect(partialNoFrags.discardedTrailingBytes).toBe(900_000);
    expect(partialNoFrags.recoveredDurationSec).toBe(0);
    expect(partialNoFrags.recoveredPtsSec).toBe(300);
    expect(partialNoFrags.estimatedLostSec).toBe(7.5);
    expect(partialNoFrags.withinTierLossBudget).toBe(false);
  });

  it("tracks 5 s sync ledger cadence, drift, and monotonicity across segment rotations", () => {
    expect(shouldEmitLedgerSample(null, 0)).toBe(true);
    expect(shouldEmitLedgerSample(0, 4.99)).toBe(false);
    expect(shouldEmitLedgerSample(0, 5)).toBe(true);
    expect(shouldEmitLedgerSample(5, 10 - 1e-10)).toBe(true);

    let ledger: readonly SyncLedgerSample[] = [];
    ledger = recordLedgerSample(ledger, {
      mediaPtsSec: 0,
      audioClockSec: 120,
      wallClockMs: 1_000,
      segmentIndex: 0,
      durableLenBytes: 0,
      rung: "4k30",
    });
    ledger = recordLedgerSample(ledger, {
      mediaPtsSec: 5,
      audioClockSec: 125.012,
      wallClockMs: 6_010,
      segmentIndex: 0,
      durableLenBytes: 2_000_000,
      rung: "4k30",
    });
    // Rotation to segment 1 resets durableLenBytes cleanly.
    ledger = recordLedgerSample(ledger, {
      mediaPtsSec: 10,
      audioClockSec: 130.005,
      wallClockMs: 11_005,
      segmentIndex: 1,
      durableLenBytes: 0,
      rung: "1080p30",
    });

    const ok = validateSyncLedger(ledger);
    expect(ok).toEqual({
      valid: true,
      sampleCount: 3,
      maxIntervalGapSec: 5,
      maxClockDriftSec: 0.012,
      violations: [],
    });

    const gapped = recordLedgerSample(ledger, {
      mediaPtsSec: 17.25,
      audioClockSec: 137.25,
      wallClockMs: 18_250,
      segmentIndex: 1,
      durableLenBytes: 500_000,
    });
    const invalid = validateSyncLedger(gapped);
    expect(invalid.valid).toBe(false);
    expect(invalid.maxIntervalGapSec).toBe(7.25);
    expect(invalid.violations).toHaveLength(1);
    expect(validateSyncLedger(gapped, 8).valid).toBe(true);
    expect(validateSyncLedger([]).valid).toBe(true);
  });

  it("enforces RangeError runtime guards on invalid enums, booleans, numbers, strings, and sequences", () => {
    expect(() =>
      createKeeperJournal({
        cameraId: "   ",
        takeIndex: 0,
        tier: "K2",
        initialRung: "1080p30",
      }),
    ).toThrow(RangeError);

    for (const badTier of ["K1", "K4", "K9", "", null, 2]) {
      expect(() =>
        createKeeperJournal({
          cameraId: "cam",
          takeIndex: 0,
          tier: badTier as never,
          initialRung: "1080p30",
        }),
      ).toThrow(RangeError);
    }

    for (const badRung of ["audio-only", "8k60", "", null]) {
      expect(() =>
        createKeeperJournal({
          cameraId: "cam",
          takeIndex: 0,
          tier: "K2",
          initialRung: badRung as never,
        }),
      ).toThrow(RangeError);
    }

    for (const badNum of [
      -1,
      1.5,
      Number.NaN,
      Number.POSITIVE_INFINITY,
      Number.MAX_SAFE_INTEGER + 1,
    ]) {
      expect(() =>
        createKeeperJournal({
          cameraId: "cam",
          takeIndex: badNum,
          tier: "K2",
          initialRung: "1080p30",
        }),
      ).toThrow(RangeError);
    }

    const journal = createKeeperJournal({
      cameraId: "cam",
      takeIndex: 0,
      tier: "K2",
      initialRung: "1080p30",
      startCaptureSec: 10,
    });

    // Out-of-order PTS and sequence numbers.
    expect(() =>
      appendPendingFragment(journal, { bytes: 100, ptsSec: 10 }),
    ).toThrow(RangeError);
    expect(() =>
      appendPendingFragment(journal, { bytes: 100, ptsSec: 8 }),
    ).toThrow(RangeError);
    expect(() =>
      appendPendingFragment(journal, {
        bytes: 100,
        ptsSec: 12,
        fragmentSeq: 1,
      }),
    ).toThrow(RangeError);
    expect(() =>
      appendPendingFragment(journal, { bytes: 0, ptsSec: 12 }),
    ).toThrow(RangeError);
    expect(() =>
      appendPendingFragment(journal, {
        bytes: 100,
        ptsSec: 12,
        durationSec: Number.POSITIVE_INFINITY,
      }),
    ).toThrow(RangeError);

    // Safe integer overflow guard.
    const nearMax = {
      ...journal,
      durableLenBytes: Number.MAX_SAFE_INTEGER - 10,
      totalDurableBytes: Number.MAX_SAFE_INTEGER - 10,
      pendingBytes: 5,
    };
    expect(() =>
      appendPendingFragment(nearMax, { bytes: 6, ptsSec: 12 }),
    ).toThrow(RangeError);

    // Flush bounds, upload read guards, and rotation guards.
    expect(() => commitFlush(journal, { fragmentCount: 1 })).toThrow(
      RangeError,
    );
    expect(() => commitFlush(journal, { fragmentCount: -1 })).toThrow(
      RangeError,
    );
    expect(() => planDurableUploadRead(journal, -1, 100)).toThrow(RangeError);
    expect(() => planDurableUploadRead(journal, 0, 0)).toThrow(RangeError);
    expect(() =>
      rotateSegment(journal, { reason: "crash_recovery" as never }),
    ).toThrow(RangeError);
    expect(() =>
      rotateSegment(journal, {
        reason: "rung_change",
        nextRung: "audio-only" as never,
      }),
    ).toThrow(RangeError);
    expect(() =>
      rotateSegment(journal, {
        reason: "pause",
        flushPending: "false" as never,
      }),
    ).toThrow(RangeError);

    // Crash recovery runtime validation.
    expect(() =>
      recoverJournalAfterCrash({
        snapshot: {
          durableLenBytes: 100,
          durableDurationSec: 2,
          tier: "K1" as never,
          lastCommittedPtsSec: 2,
        },
        observedFileBytes: 100,
        captureClockSec: 2,
      }),
    ).toThrow(RangeError);
    expect(() =>
      recoverJournalAfterCrash({
        snapshot: {
          durableLenBytes: 100,
          durableDurationSec: 2,
          tier: "K2",
          lastCommittedPtsSec: 5,
        },
        observedFileBytes: 100,
        captureClockSec: 4,
      }),
    ).toThrow(RangeError);
    expect(() =>
      recoverJournalAfterCrash({
        snapshot: {
          durableLenBytes: 200,
          durableDurationSec: 4,
          tier: "K2",
          lastCommittedPtsSec: 4,
          committedFragments: [
            {
              fragmentSeq: 0,
              byteStart: 0,
              byteEnd: 100,
              durationSec: 2,
              ptsEndSec: 2,
            },
            {
              fragmentSeq: 1,
              byteStart: 110,
              byteEnd: 200,
              durationSec: 2,
              ptsEndSec: 4,
            },
          ],
        },
        observedFileBytes: 200,
        captureClockSec: 4,
      }),
    ).toThrow(RangeError);

    // Sync ledger backwards clock / shrinking durableLenBytes guards.
    expect(() => shouldEmitLedgerSample(10, 9.5)).toThrow(RangeError);
    const baseSample: SyncLedgerSample = {
      mediaPtsSec: 5,
      audioClockSec: 5,
      wallClockMs: 5_000,
      segmentIndex: 1,
      durableLenBytes: 1_000,
    };
    expect(() =>
      recordLedgerSample([baseSample], { ...baseSample, mediaPtsSec: 4.9 }),
    ).toThrow(RangeError);
    expect(() =>
      recordLedgerSample([baseSample], { ...baseSample, audioClockSec: 4.9 }),
    ).toThrow(RangeError);
    expect(() =>
      recordLedgerSample([baseSample], { ...baseSample, wallClockMs: 4_999 }),
    ).toThrow(RangeError);
    expect(() =>
      recordLedgerSample([baseSample], { ...baseSample, segmentIndex: 0 }),
    ).toThrow(RangeError);
    expect(() =>
      recordLedgerSample([baseSample], { ...baseSample, durableLenBytes: 999 }),
    ).toThrow(RangeError);
    expect(() =>
      validateSyncLedger([baseSample, { ...baseSample, mediaPtsSec: 4 }]),
    ).toThrow(RangeError);
  });

  it("bounds crash loss within K2 (<= 2.5s) and K3 (<= 4.0s) with 0 corrupt bytes across 50-trial PRNG sudden-tab-kill simulations", () => {
    const tiers: readonly {
      tier: BrowserKeeperTier;
      maxLoss: number;
      maxFlushLagSec: number;
      rung: ActiveVideoRungId;
    }[] = [
      {
        tier: "K2",
        maxLoss: K2_MAX_CRASH_LOSS_SEC,
        maxFlushLagSec: 0.45,
        rung: "4k30",
      },
      {
        tier: "K3",
        maxLoss: K3_MAX_CRASH_LOSS_SEC,
        maxFlushLagSec: 1.9,
        rung: "1080p30",
      },
    ];

    for (const cfg of tiers) {
      const rand = mulberry32(cfg.tier === "K2" ? 0x6040_0002 : 0x6040_0003);

      for (let trial = 0; trial < 50; trial += 1) {
        const killClockSec = 4 + rand() * 720;
        let journal = createKeeperJournal({
          cameraId: `cam-${cfg.tier}-${String(trial)}`,
          takeIndex: trial,
          tier: cfg.tier,
          initialRung: cfg.rung,
        });
        let ledger: readonly SyncLedgerSample[] = [];
        let lastLedgerPts: number | null = null;
        let activePts = 0;
        let nextEmitSec = FRAGMENT_DURATION_SEC;

        while (nextEmitSec <= killClockSec) {
          const fragBytes = Math.floor(250_000 + rand() * 1_500_000);
          journal = appendPendingFragment(journal, {
            bytes: fragBytes,
            durationSec: FRAGMENT_DURATION_SEC,
            ptsSec: nextEmitSec,
          });
          activePts = nextEmitSec;

          // Simulate tier flush cadence: K2 flushes within 0.45 s of fragment close;
          // K3 MediaRecorder timeslice flushes up to 1.9 s behind capture clock.
          const flushSlack = rand() * cfg.maxFlushLagSec;
          if (activePts + flushSlack <= killClockSec) {
            journal = commitFlush(journal);
          }

          if (shouldEmitLedgerSample(lastLedgerPts, activePts)) {
            ledger = recordLedgerSample(ledger, {
              mediaPtsSec: activePts,
              audioClockSec: activePts + (rand() - 0.5) * 0.01,
              wallClockMs: Math.round(activePts * 1000),
              segmentIndex: journal.segmentIndex,
              durableLenBytes: journal.durableLenBytes,
              rung: journal.rung,
            });
            lastLedgerPts = activePts;
          }

          if (journal.durableDurationSec >= SEGMENT_ROTATE_SEC) {
            const nextRung: ActiveVideoRungId =
              cfg.tier === "K2" && rand() < 0.35 ? "1080p60" : cfg.rung;
            journal = rotateSegment(journal, {
              reason: "duration_cap",
              nextRung,
            });
          }

          nextEmitSec += FRAGMENT_DURATION_SEC;
        }

        // Simulate abrupt tab kill: trailing unflushed bytes landed on disk.
        const trailingGarbage = Math.floor(rand() * 180_000);
        const plan = recoverJournalAfterCrash({
          snapshot: {
            durableLenBytes: journal.durableLenBytes,
            durableDurationSec: journal.durableDurationSec,
            tier: cfg.tier,
            lastCommittedPtsSec: journal.lastCommittedPtsSec,
            segmentStartedSec: journal.segmentStartedSec,
            committedFragments: journal.committedFragments,
          },
          observedFileBytes: journal.durableLenBytes + trailingGarbage,
          captureClockSec: killClockSec,
        });

        expect(plan.corruptBytesRemaining).toBe(0);
        expect(plan.readyToUploadBytes).toBe(plan.truncateToBytes);
        expect(plan.truncateToBytes).toBe(journal.durableLenBytes);
        expect(plan.discardedTrailingBytes).toBe(trailingGarbage);
        expect(plan.estimatedLostSec).toBeLessThanOrEqual(cfg.maxLoss);
        expect(plan.withinTierLossBudget).toBe(true);

        // Also simulate a torn disk write inside the last committed fragment.
        const lastFrag =
          journal.committedFragments[journal.committedFragments.length - 1];
        if (lastFrag) {
          const tornOffset = Math.max(
            lastFrag.byteStart,
            lastFrag.byteEnd -
              1 -
              Math.floor(
                rand() * Math.max(1, lastFrag.byteEnd - lastFrag.byteStart - 1),
              ),
          );
          const tornPlan = recoverJournalAfterCrash({
            snapshot: {
              durableLenBytes: journal.durableLenBytes,
              durableDurationSec: journal.durableDurationSec,
              tier: cfg.tier,
              lastCommittedPtsSec: journal.lastCommittedPtsSec,
              segmentStartedSec: journal.segmentStartedSec,
              committedFragments: journal.committedFragments,
            },
            observedFileBytes: tornOffset,
            captureClockSec: killClockSec,
          });
          expect(tornPlan.corruptBytesRemaining).toBe(0);
          expect(tornPlan.truncateToBytes).toBe(lastFrag.byteStart);
          expect(tornPlan.readyToUploadBytes).toBe(lastFrag.byteStart);
          expect(tornPlan.truncateToBytes).toBeLessThanOrEqual(tornOffset);
        }

        const ledgerCheck = validateSyncLedger(
          ledger,
          SYNC_LEDGER_INTERVAL_SEC + 1,
        );
        expect(ledgerCheck.valid).toBe(true);
      }
    }
  });
});
