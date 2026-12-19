import { describe, expect, it } from "vitest";
import {
  computeVideoBacklog,
  evaluateVideoSegmentReclaim,
  sha256DigestsEqual,
  VIDEO_RECLAIM_BLOCKING_REASONS,
  type VideoSegmentReclaimInput,
} from "./videoReclaim";

function digest(n: number): string {
  return n.toString(16).padStart(64, "0");
}

function segment(
  overrides: Partial<VideoSegmentReclaimInput> = {},
): VideoSegmentReclaimInput {
  return {
    segmentIndex: 0,
    byteLength: 1000,
    localSha256: digest(1),
    landedSha256: digest(1),
    fileAckReceived: true,
    landed: true,
    held: false,
    reclaimed: false,
    ...overrides,
  };
}

function reasonsFor(overrides: Partial<VideoSegmentReclaimInput>) {
  return evaluateVideoSegmentReclaim(segment(overrides)).blockingReasons;
}

describe("evaluateVideoSegmentReclaim", () => {
  it("reclaims only when the file is acknowledged, landed and the digests agree", () => {
    expect(evaluateVideoSegmentReclaim(segment())).toEqual({
      segmentIndex: 0,
      reclaimable: true,
      blockingReasons: [],
    });
  });

  it("blocks each gate on its own with a named reason", () => {
    expect(reasonsFor({ fileAckReceived: false })).toEqual([
      "missing_file_ack",
    ]);
    expect(reasonsFor({ landed: false })).toEqual(["not_landed"]);
    expect(reasonsFor({ held: true })).toEqual(["held"]);
    expect(reasonsFor({ landedSha256: digest(2) })).toEqual([
      "sha256_mismatch",
    ]);
    expect(reasonsFor({ localSha256: null })).toEqual(["sha256_missing"]);
    expect(reasonsFor({ landedSha256: null })).toEqual(["sha256_missing"]);
    expect(reasonsFor({ reclaimed: true })).toEqual(["already_reclaimed"]);
  });

  it("never reclaims on one gate alone, even with matching digests", () => {
    const ackOnly = evaluateVideoSegmentReclaim(segment({ landed: false }));
    const landedOnly = evaluateVideoSegmentReclaim(
      segment({ fileAckReceived: false }),
    );
    expect(ackOnly.reclaimable).toBe(false);
    expect(landedOnly.reclaimable).toBe(false);
  });

  it("lists every blocking reason together when several apply", () => {
    const reasons = reasonsFor({
      fileAckReceived: false,
      landed: false,
      held: true,
      landedSha256: null,
    });
    expect(reasons).toEqual([
      "held",
      "missing_file_ack",
      "not_landed",
      "sha256_missing",
    ]);
    for (const reason of reasons) {
      expect(VIDEO_RECLAIM_BLOCKING_REASONS).toContain(reason);
    }
  });

  it("rejects digests that are not 64 lowercase hex characters", () => {
    for (const bad of [
      "ABCDEF".padEnd(64, "A"),
      digest(1).slice(1),
      `${digest(1)}0`,
      "g".repeat(64),
      "",
      7,
      {},
    ]) {
      expect(() =>
        evaluateVideoSegmentReclaim(
          segment({ landedSha256: bad as unknown as string }),
        ),
      ).toThrow(RangeError);
    }
  });

  it("rejects malformed segments", () => {
    const badInputs: unknown[] = [
      null,
      undefined,
      "constructor",
      42,
      [],
      segment({ segmentIndex: -1 }),
      segment({ segmentIndex: 1.5 }),
      segment({ byteLength: Number.NaN }),
      segment({ byteLength: Number.POSITIVE_INFINITY }),
      segment({ byteLength: -5 }),
      segment({ byteLength: Number.MAX_SAFE_INTEGER + 2 }),
      { ...segment(), landed: "yes" },
      { ...segment(), held: undefined },
      segment({ reclaimed: true, landed: false }),
      segment({ reclaimed: true, fileAckReceived: false }),
    ];
    for (const input of badInputs) {
      expect(() =>
        evaluateVideoSegmentReclaim(input as VideoSegmentReclaimInput),
      ).toThrow(RangeError);
    }
  });
});

describe("sha256DigestsEqual", () => {
  it("compares full digests and refuses anything unvalidated", () => {
    expect(sha256DigestsEqual(digest(5), digest(5))).toBe(true);
    expect(sha256DigestsEqual(digest(5), digest(6))).toBe(false);
    const lastCharOff = `${digest(5).slice(0, 63)}f`;
    expect(sha256DigestsEqual(digest(5), lastCharOff)).toBe(false);
    expect(() => sha256DigestsEqual("short", digest(5))).toThrow(RangeError);
    expect(() =>
      sha256DigestsEqual(null as unknown as string, digest(5)),
    ).toThrow(RangeError);
  });
});

describe("computeVideoBacklog", () => {
  it("splits resident bytes into reclaimable, pending and blocked", () => {
    const summary = computeVideoBacklog([
      segment({ segmentIndex: 0, byteLength: 100, reclaimed: true }),
      segment({ segmentIndex: 1, byteLength: 200 }),
      segment({ segmentIndex: 2, byteLength: 300, landed: false }),
      segment({ segmentIndex: 3, byteLength: 400, held: true }),
      segment({ segmentIndex: 4, byteLength: 500, landedSha256: digest(9) }),
      segment({
        segmentIndex: 5,
        byteLength: 600,
        fileAckReceived: false,
        landed: false,
        landedSha256: null,
      }),
    ]);
    expect(summary).toEqual({
      segmentCount: 6,
      totalRecordedBytes: 2100,
      reclaimedBytes: 100,
      deviceResidentBytes: 2000,
      reclaimableNowBytes: 200,
      pendingAckBytes: 900,
      blockedBytes: 900,
      reclaimableSegmentIndexes: [1],
    });
    expect(summary.deviceResidentBytes).toBe(
      summary.totalRecordedBytes - summary.reclaimedBytes,
    );
  });

  it("reports an empty backlog for no segments", () => {
    expect(computeVideoBacklog([]).deviceResidentBytes).toBe(0);
  });

  it("rejects non-arrays, duplicate indexes and byte overflow", () => {
    expect(() =>
      computeVideoBacklog(null as unknown as VideoSegmentReclaimInput[]),
    ).toThrow(RangeError);
    expect(() =>
      computeVideoBacklog([segment(), segment({ byteLength: 5 })]),
    ).toThrow(RangeError);
    expect(() =>
      computeVideoBacklog([
        segment({ segmentIndex: 0, byteLength: Number.MAX_SAFE_INTEGER }),
        segment({ segmentIndex: 1, byteLength: 1 }),
      ]),
    ).toThrow(RangeError);
    expect(() =>
      computeVideoBacklog([{ ...segment(), byteLength: "10" } as never]),
    ).toThrow(RangeError);
  });
});

type SimSegment = {
  -readonly [K in keyof VideoSegmentReclaimInput]: VideoSegmentReclaimInput[K];
};

const SEGMENT_SEC = 300;
const RUNG_BITRATES_BPS = [35_000_000, 15_000_000, 10_000_000];

function segmentBytes(index: number): number {
  const rung = Math.min(2, Math.floor(index / 8));
  return ((RUNG_BITRATES_BPS[rung] ?? 0) / 8) * SEGMENT_SEC;
}

function isOffline(tick: number): boolean {
  return (tick >= 6 && tick <= 9) || (tick >= 15 && tick <= 17);
}

function advanceUploads(segments: SimSegment[], tick: number): void {
  if (isOffline(tick)) return;
  for (const seg of segments) {
    if (seg.fileAckReceived && !seg.landed) {
      seg.landed = true;
      const corrupt = seg.segmentIndex === 3 && tick < 20;
      seg.landedSha256 = corrupt ? digest(999) : seg.localSha256;
    } else if (!seg.fileAckReceived) {
      seg.fileAckReceived = true;
    } else if (seg.landedSha256 !== seg.localSha256 && tick >= 20) {
      seg.landedSha256 = seg.localSha256;
    }
  }
}

describe("two-hour session with network drops and rung changes", () => {
  it("keeps device storage equal to the unacknowledged and unlanded backlog", () => {
    const segments: SimSegment[] = [];
    let peakResident = 0;
    for (let tick = 0; tick < 24 + 6; tick += 1) {
      if (tick < 24) {
        segments.push({
          segmentIndex: tick,
          byteLength: segmentBytes(tick),
          localSha256: digest(tick + 1),
          landedSha256: null,
          fileAckReceived: false,
          landed: false,
          held: false,
          reclaimed: false,
        });
      }
      advanceUploads(segments, tick);
      const held = segments.find((s) => s.segmentIndex === 12);
      if (held) held.held = tick <= 16;

      const reclaimNow =
        computeVideoBacklog(segments).reclaimableSegmentIndexes;
      for (const index of reclaimNow) {
        const seg = segments.find((s) => s.segmentIndex === index);
        if (seg) seg.reclaimed = true;
      }

      const summary = computeVideoBacklog(segments);
      const total = segments.reduce((sum, s) => sum + s.byteLength, 0);
      const unfinished = segments
        .filter((s) => !(s.fileAckReceived && s.landed))
        .reduce((sum, s) => sum + s.byteLength, 0);
      const stuck = segments
        .filter(
          (s) =>
            s.fileAckReceived &&
            s.landed &&
            !s.reclaimed &&
            (s.held || s.landedSha256 !== s.localSha256),
        )
        .reduce((sum, s) => sum + s.byteLength, 0);

      expect(summary.totalRecordedBytes).toBe(total);
      expect(summary.deviceResidentBytes).toBe(
        summary.totalRecordedBytes - summary.reclaimedBytes,
      );
      expect(summary.reclaimableNowBytes).toBe(0);
      expect(summary.pendingAckBytes).toBe(unfinished);
      expect(summary.blockedBytes).toBe(stuck);
      expect(summary.deviceResidentBytes).toBe(unfinished + stuck);
      peakResident = Math.max(peakResident, summary.deviceResidentBytes);
    }

    const final = computeVideoBacklog(segments);
    expect(segments).toHaveLength(24);
    expect(final.deviceResidentBytes).toBe(0);
    expect(final.reclaimedBytes).toBe(final.totalRecordedBytes);
    expect(peakResident).toBeGreaterThan(0);
    expect(peakResident).toBeLessThan(final.totalRecordedBytes);
  });

  it("holds a landed segment with a wrong digest until a matching landing arrives", () => {
    const bad = segment({ landedSha256: digest(999) });
    expect(evaluateVideoSegmentReclaim(bad).reclaimable).toBe(false);
    const fixed = { ...bad, landedSha256: bad.localSha256 };
    expect(evaluateVideoSegmentReclaim(fixed).reclaimable).toBe(true);
  });
});
