import type { SegmentAckRow } from "../saveStatus";
import {
  RECORD_UPLOAD_PART_PCM_BYTES,
  RECORD_UPLOAD_WAV_HEADER,
} from "./chunker";

/** Pure reads of a recovery link's upload rows, shared by `useRecoveryUpload`. */
export function segmentPcmBytes(byteLength: number): number {
  return Math.max(0, byteLength - RECORD_UPLOAD_WAV_HEADER);
}

export function ackedBytesForSegment(
  pcmBytes: number,
  ackedParts: readonly number[],
): number {
  if (pcmBytes <= 0 || ackedParts.length === 0) return 0;
  const partCount = Math.ceil(pcmBytes / RECORD_UPLOAD_PART_PCM_BYTES);
  const unique = new Set(ackedParts);
  let bytes = 0;
  for (const seq of unique) {
    if (!Number.isInteger(seq) || seq < 0 || seq >= partCount) continue;
    bytes +=
      seq < partCount - 1
        ? RECORD_UPLOAD_PART_PCM_BYTES
        : pcmBytes - seq * RECORD_UPLOAD_PART_PCM_BYTES;
  }
  return Math.min(bytes, pcmBytes);
}

export function allRemoteTakesAcked(
  takes: readonly { take_index: number; owed_segments?: number }[],
  remoteSegments: readonly SegmentAckRow[],
  participantId: string,
): boolean {
  if (takes.length === 0) return false;
  return takes.every((take) => {
    const expectedCount = Math.max(1, take.owed_segments ?? 1);
    const rows = remoteSegments.filter(
      (row) =>
        row.take_index === take.take_index &&
        row.participant_id === participantId,
    );
    if (rows.length === 0 || !rows.every((row) => row.file_ack === true)) {
      return false;
    }
    const ackedIndices = new Set(rows.map((row) => row.segment_index));
    for (let segIdx = 0; segIdx < expectedCount; segIdx += 1) {
      if (!ackedIndices.has(segIdx)) return false;
    }
    return true;
  });
}

export function findRemoteRow(
  segments: readonly SegmentAckRow[],
  takeIndex: number,
  segmentIndex: number,
  participantId: string,
): SegmentAckRow | undefined {
  return segments.find(
    (row) =>
      row.take_index === takeIndex &&
      row.segment_index === segmentIndex &&
      row.participant_id === participantId,
  );
}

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
