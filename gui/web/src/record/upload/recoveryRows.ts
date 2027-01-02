import type { RecordRecoveryTake } from "../recordBootstrap";
import { type SegmentAckRow, segmentCoverage } from "../saveStatus";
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

/** An excluded index settles inventory without contributing a file ACK. */
export function remoteSavePhase(
  takes: readonly RecordRecoveryTake[],
  remoteSegments: readonly SegmentAckRow[],
  participantId: string,
): "saved" | "no-takes" | null {
  if (takes.length === 0) return null;
  let hasAudio = false;
  for (const take of takes) {
    const rows = remoteSegments.filter(
      (row) =>
        row.take_index === take.take_index &&
        row.participant_id === participantId,
    );
    const coverage = segmentCoverage(
      rows,
      Math.max(1, take.owed_segments ?? 1),
      take.owed_segments ? take.excluded_segments : undefined,
    );
    if (!coverage.complete || (rows.length && !coverage.fileAck)) return null;
    hasAudio ||= coverage.fileAck;
  }
  return hasAudio ? "saved" : "no-takes";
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
