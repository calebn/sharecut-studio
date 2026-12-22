import { withAbortTimeout } from "../../utils/abortTimeout";
import type { KeeperClipRegion } from "../keeper/clipRegions";
import { UPLOAD_NO_ANSWER_COPY } from "../types";
import { keeperPcmParts, sha256Hex } from "./chunker";
import type { RecordUploadTransport } from "./transport";

const PART_TIMEOUT_FLOOR_MS = 60_000;
const PART_MIN_BYTES_PER_SECOND = 8 * 1024;

function partTimeoutMs(bytes: number): number {
  return PART_TIMEOUT_FLOOR_MS + (bytes / PART_MIN_BYTES_PER_SECOND) * 1000;
}

/**
 * Upload a finalized full-quality recording WAV. Pending (still-open or abandoned) segments are
 * never uploaded; they must be finalized or recovered first.
 */
export async function uploadKeeperWav(args: {
  wav: Uint8Array;
  takeIndex: number;
  segmentIndex: number;
  transport: RecordUploadTransport;
  ackedParts: number[];
  fileAck: boolean;
  landed?: boolean;
  landFailed?: boolean;
  joinOffsetMs?: number;
  clippingRegions?: KeeperClipRegion[];
  clippingTruncated?: boolean;
  kind?: string;
  inputDevice?: string;
  signal?: AbortSignal;
  /** Called when the part total is known and after each part is acknowledged. */
  onProgress?: (progress: {
    acked: number;
    total: number;
    ackedBytes: number;
    totalBytes: number;
  }) => void;
}): Promise<{
  acked: number;
  total: number;
  fileAck: boolean;
  landed: boolean;
  landFailed: boolean;
  landConflictReason: string | null;
}> {
  if (args.fileAck) {
    const total = Math.max(args.ackedParts.length, 1);
    return {
      acked: total,
      total,
      fileAck: true,
      landed: args.landed === true,
      landFailed: args.landFailed === true,
      landConflictReason: null,
    };
  }
  const parts = keeperPcmParts(args.wav);
  if (parts.length === 0) {
    throw new Error(
      "No audio was captured for this take. Resume saving, or download your full-quality recording.",
    );
  }
  const acked = new Set(args.ackedParts);
  const totalBytes = parts.reduce((sum, part) => sum + part.byteLength, 0);
  const ackedBytes = () => {
    let bytes = 0;
    for (const seq of acked) {
      bytes += parts[seq]?.byteLength ?? 0;
    }
    return bytes;
  };
  let fileAck = false;
  let landed = false;
  let landFailed = false;
  let landConflictReason: string | null = null;
  const fileSha = await sha256Hex(args.wav);
  args.onProgress?.({
    acked: acked.size,
    total: parts.length,
    ackedBytes: ackedBytes(),
    totalBytes,
  });
  for (let partSeq = 0; partSeq < parts.length; partSeq += 1) {
    args.signal?.throwIfAborted?.();
    const data = parts[partSeq];
    if (!data) {
      continue;
    }
    const final = partSeq === parts.length - 1;
    if (acked.has(partSeq) && !final) {
      continue;
    }
    const digest = await sha256Hex(data);
    // Hashing yields; a cancel that landed meanwhile must not still send the part.
    args.signal?.throwIfAborted?.();
    const result = await withAbortTimeout(
      partTimeoutMs(data.byteLength),
      UPLOAD_NO_ANSWER_COPY,
      (signal) =>
        args.transport.put({
          takeIndex: args.takeIndex,
          segmentIndex: args.segmentIndex,
          partSeq,
          data,
          digest,
          fileSha256: final ? fileSha : undefined,
          final,
          joinOffsetMs: args.joinOffsetMs,
          clippingRegions: final ? args.clippingRegions : undefined,
          clippingTruncated: final ? args.clippingTruncated : undefined,
          kind: args.kind,
          inputDevice: final ? args.inputDevice : undefined,
          expectedParts: parts.length,
          signal,
        }),
      args.signal,
    );
    acked.add(partSeq);
    args.onProgress?.({
      acked: acked.size,
      total: parts.length,
      ackedBytes: ackedBytes(),
      totalBytes,
    });
    fileAck = result.file_ack;
    landed = Boolean(result.landed);
    landFailed = Boolean(result.land_failed);
    landConflictReason = result.land_conflict_reason ?? null;
  }
  return {
    acked: acked.size,
    total: parts.length,
    fileAck,
    landed,
    landFailed,
    landConflictReason,
  };
}
