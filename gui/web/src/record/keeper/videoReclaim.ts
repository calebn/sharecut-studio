/**
 * Pure two-gate video segment reclaim and device backlog accounting
 * (`VID-14` Slice 2, `#6041`; `VID-13` `#6040`).
 *
 * A recorded 5-minute video segment may be deleted from the device only when
 * BOTH gates are open: the host acknowledged the file (`file_ack`) AND the
 * segment landed, and the landed SHA-256 equals the digest recorded on the
 * device while capturing. A hold flag (an archive reading the file) or an
 * earlier reclaim also blocks. No I/O happens here; callers own deletion.
 */

export const VIDEO_RECLAIM_BLOCKING_REASONS = [
  "already_reclaimed",
  "held",
  "missing_file_ack",
  "not_landed",
  "sha256_missing",
  "sha256_mismatch",
] as const;

export type VideoReclaimBlockingReason =
  (typeof VIDEO_RECLAIM_BLOCKING_REASONS)[number];

export type VideoSegmentReclaimInput = {
  readonly segmentIndex: number;
  readonly byteLength: number;
  /** Digest recorded on the device when the segment sealed. */
  readonly localSha256: string | null;
  /** Digest the host reports for the landed file. */
  readonly landedSha256: string | null;
  readonly fileAckReceived: boolean;
  readonly landed: boolean;
  /** True while an archive or export still reads the local file. */
  readonly held: boolean;
  /** True once the local file has been deleted. */
  readonly reclaimed: boolean;
};

export type VideoSegmentReclaimDecision = {
  readonly segmentIndex: number;
  readonly reclaimable: boolean;
  readonly blockingReasons: readonly VideoReclaimBlockingReason[];
};

export type VideoBacklogSummary = {
  readonly segmentCount: number;
  readonly totalRecordedBytes: number;
  readonly reclaimedBytes: number;
  /** Always `totalRecordedBytes - reclaimedBytes`. */
  readonly deviceResidentBytes: number;
  readonly reclaimableNowBytes: number;
  /** Bytes still waiting for a file acknowledgement or for landing. */
  readonly pendingAckBytes: number;
  /** Acknowledged and landed, but held or failing the digest check. */
  readonly blockedBytes: number;
  readonly reclaimableSegmentIndexes: readonly number[];
};

const SHA256_HEX = /^[0-9a-f]{64}$/;

function fail(message: string): never {
  throw new RangeError(message);
}

function asObject(value: unknown, label: string): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : fail(`${label} must be an object`);
}

function asBool(value: unknown, label: string): boolean {
  return typeof value === "boolean" ? value : fail(`${label} must be boolean`);
}

function asSafeInt(value: unknown, label: string): number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value || 0
    : fail(`${label} must be a non-negative safe integer`);
}

function asDigest(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null;
  return typeof value === "string" && SHA256_HEX.test(value)
    ? value
    : fail(`${label} must be 64 lowercase hex characters`);
}

/** Compares two validated digests without exiting at the first difference. */
export function sha256DigestsEqual(a: string, b: string): boolean {
  const left = asDigest(a, "digest a");
  const right = asDigest(b, "digest b");
  if (left === null || right === null) return fail("digests are required");
  let diff = 0;
  for (let i = 0; i < 64; i += 1) {
    diff |= left.charCodeAt(i) ^ right.charCodeAt(i);
  }
  return diff === 0;
}

function parseSegment(raw: unknown, label: string): VideoSegmentReclaimInput {
  const r = asObject(raw, label);
  const segment: VideoSegmentReclaimInput = {
    segmentIndex: asSafeInt(r.segmentIndex, `${label}.segmentIndex`),
    byteLength: asSafeInt(r.byteLength, `${label}.byteLength`),
    localSha256: asDigest(r.localSha256, `${label}.localSha256`),
    landedSha256: asDigest(r.landedSha256, `${label}.landedSha256`),
    fileAckReceived: asBool(r.fileAckReceived, `${label}.fileAckReceived`),
    landed: asBool(r.landed, `${label}.landed`),
    held: asBool(r.held, `${label}.held`),
    reclaimed: asBool(r.reclaimed, `${label}.reclaimed`),
  };
  if (segment.reclaimed && !(segment.fileAckReceived && segment.landed)) {
    fail(`${label} was reclaimed without a file acknowledgement and landing`);
  }
  return segment;
}

function blockingReasons(
  segment: VideoSegmentReclaimInput,
): VideoReclaimBlockingReason[] {
  if (segment.reclaimed) return ["already_reclaimed"];
  const reasons: VideoReclaimBlockingReason[] = [];
  if (segment.held) reasons.push("held");
  if (!segment.fileAckReceived) reasons.push("missing_file_ack");
  if (!segment.landed) reasons.push("not_landed");
  if (segment.localSha256 === null || segment.landedSha256 === null) {
    reasons.push("sha256_missing");
  } else if (!sha256DigestsEqual(segment.localSha256, segment.landedSha256)) {
    reasons.push("sha256_mismatch");
  }
  return reasons;
}

/**
 * Decide whether one segment's local file may be deleted. Reclaimable means
 * file acknowledged, landed, digests equal, not held, and not yet reclaimed.
 */
export function evaluateVideoSegmentReclaim(
  segment: VideoSegmentReclaimInput,
): VideoSegmentReclaimDecision {
  const parsed = parseSegment(segment, "segment");
  const reasons = blockingReasons(parsed);
  return {
    segmentIndex: parsed.segmentIndex,
    reclaimable: reasons.length === 0,
    blockingReasons: reasons,
  };
}

function addBytes(total: number, bytes: number, label: string): number {
  const next = total + bytes;
  return Number.isSafeInteger(next) ? next : fail(`${label} overflow`);
}

/**
 * Account for what is recorded, what is already reclaimed and what the device
 * still holds. `deviceResidentBytes` is exactly `totalRecordedBytes -
 * reclaimedBytes`, and equals the sum of reclaimable, pending and blocked
 * bytes.
 */
export function computeVideoBacklog(
  segments: readonly VideoSegmentReclaimInput[],
): VideoBacklogSummary {
  if (!Array.isArray(segments)) return fail("segments must be an array");
  const seen = new Set<number>();
  let total = 0;
  let reclaimed = 0;
  let reclaimableNow = 0;
  let pendingAck = 0;
  let blocked = 0;
  const reclaimableIndexes: number[] = [];
  segments.forEach((raw, i) => {
    const segment = parseSegment(raw, `segments[${String(i)}]`);
    if (seen.has(segment.segmentIndex)) {
      fail(`duplicate segmentIndex ${String(segment.segmentIndex)}`);
    }
    seen.add(segment.segmentIndex);
    total = addBytes(total, segment.byteLength, "totalRecordedBytes");
    if (segment.reclaimed) {
      reclaimed += segment.byteLength;
    } else if (blockingReasons(segment).length === 0) {
      reclaimableNow += segment.byteLength;
      reclaimableIndexes.push(segment.segmentIndex);
    } else if (!segment.fileAckReceived || !segment.landed) {
      pendingAck += segment.byteLength;
    } else {
      blocked += segment.byteLength;
    }
  });
  return {
    segmentCount: segments.length,
    totalRecordedBytes: total,
    reclaimedBytes: reclaimed,
    deviceResidentBytes: total - reclaimed,
    reclaimableNowBytes: reclaimableNow,
    pendingAckBytes: pendingAck,
    blockedBytes: blocked,
    reclaimableSegmentIndexes: reclaimableIndexes,
  };
}
