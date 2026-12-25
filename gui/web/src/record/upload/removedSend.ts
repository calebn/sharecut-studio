/**
 * A removed guest's send of what this device recorded before the removal. The
 * host's status reply says how much of each take it still takes; the files on
 * the device are only read, apart from finishing one a crash left open.
 */
import { isPermanentRejection } from "../../utils/apiError";
import { trimClipRegions } from "../keeper/clipRegions";
import type { ByteSink } from "../keeper/store";
import { keeperPcmParts } from "./chunker";
import { isSegmentRefusal } from "./http";
import { uploadKeeperWav } from "./pump";
import {
  recoverLocalKeepers,
  type ScannedKeeperSegment,
  scanParticipantKeepers,
} from "./recovery";
import {
  ackedBytesForSegment,
  findRemoteRow,
  segmentPcmBytes,
} from "./recoveryRows";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";
import { KEEPER_BYTES_PER_MS, trimKeeperWav } from "./trimKeeperWav";

type Grant = NonNullable<RecordUploadStatus["removed_send"]>;
type Rows = RecordUploadStatus["segments"];

export type RemovedSegment = {
  file: ScannedKeeperSegment;
  joinOffsetMs: number;
  /** PCM bytes of the file to send; the rest was recorded past the cut. */
  keptBytes: number;
};

export type RemovedPlan = {
  send: RemovedSegment[];
  /** Files with audio the host will not take: a take with no grant. */
  refused: number;
};

/**
 * Which files to send and how much of each: up to the take's last recording
 * clock ms, and no more audio in the take than its total. Files the host
 * already holds in full are done.
 */
export function planRemovedSend(
  files: readonly ScannedKeeperSegment[],
  takes: Grant["takes"],
  rows: Rows,
  participantId: string,
): RemovedPlan {
  const budgets = new Map(
    takes.map((take) => [take.take_index, take.total_ms * KEEPER_BYTES_PER_MS]),
  );
  const local = new Set(
    files.map((file) => `${file.takeIndex}:${file.segmentIndex}`),
  );
  for (const row of rows) {
    const budget = budgets.get(row.take_index);
    if (budget === undefined || row.participant_id !== participantId) continue;
    const resent =
      !row.file_ack && local.has(`${row.take_index}:${row.segment_index}`);
    if (resent) continue;
    const held = row.byte_length
      ? segmentPcmBytes(row.byte_length)
      : ackedBytesForSegment(Number.MAX_SAFE_INTEGER, row.acked_parts);
    budgets.set(row.take_index, budget - held);
  }
  const plan: RemovedPlan = { send: [], refused: 0 };
  const inOrder = [...files].sort(
    (a, b) => a.takeIndex - b.takeIndex || a.segmentIndex - b.segmentIndex,
  );
  for (const file of inOrder) {
    const row = findRemoteRow(
      rows,
      file.takeIndex,
      file.segmentIndex,
      participantId,
    );
    if (row?.file_ack) continue;
    const take = takes.find((entry) => entry.take_index === file.takeIndex);
    if (!take) {
      plan.refused += 1;
      continue;
    }
    const joinOffsetMs = file.joinOffsetMs ?? 0;
    const budget = budgets.get(file.takeIndex) ?? 0;
    const roomBytes =
      Math.max(0, Math.floor(take.limit_ms - joinOffsetMs)) *
      KEEPER_BYTES_PER_MS;
    const keptBytes = Math.min(
      segmentPcmBytes(file.byteLength),
      roomBytes,
      Math.max(0, budget - (budget % KEEPER_BYTES_PER_MS)),
    );
    if (keptBytes <= 0) continue;
    budgets.set(file.takeIndex, budget - keptBytes);
    plan.send.push({ file, joinOffsetMs, keptBytes });
  }
  return plan;
}

export type RemovedSendResult =
  /** The host grants nothing, or this device holds no recording. */
  | "none"
  | "saved"
  /** Something here did not reach the host and will not by itself. */
  | "unsent"
  /** Everything was sent; the host has not confirmed every file yet. */
  | "pending";

export type RemovedSendWatch = {
  /** The host granted the send, and this device has recordings. */
  onFiles: (found: { sessionId: string; lastTakeIndex: number }) => void;
  onProgress: (sentBytes: number, totalBytes: number) => void;
};

/** One pass over this device's recordings. Throws when it is worth retrying, or the grant ended. */
export async function sendRemovedAudio(args: {
  sink: ByteSink;
  transport: RecordUploadTransport;
  participantId: string;
  signal: AbortSignal;
  watch: RemovedSendWatch;
}): Promise<RemovedSendResult> {
  const { sink, transport, participantId, signal, watch } = args;
  const remote = await transport.status(signal);
  const grant = remote.removed_send;
  const sessionId = remote.session_id;
  if (!grant || !sessionId) return "none";
  const lastGranted = Math.max(-1, ...grant.takes.map((t) => t.take_index));
  // A file a failed recovery leaves open is counted below as not sent.
  await recoverLocalKeepers(sink, sessionId, participantId, lastGranted).catch(
    () => undefined,
  );
  const scan = await scanParticipantKeepers(
    sink,
    sessionId,
    participantId,
    lastGranted,
  );
  signal.throwIfAborted();
  const withAudio = scan.segments.filter(
    (file) => segmentPcmBytes(file.byteLength) > 0,
  );
  const complete = withAudio.filter((file) => file.state === "complete");
  const stranded = withAudio.filter(
    (file) => file.state === "unrecoverable" || file.state === "recoverable",
  );
  if (complete.length === 0 && stranded.length === 0) return "none";
  watch.onFiles({ sessionId, lastTakeIndex: scan.maxTakeIndex });

  const plan = planRemovedSend(
    complete,
    grant.takes,
    remote.segments,
    participantId,
  );
  let refused = plan.refused + stranded.length;
  const totalBytes = plan.send.reduce((sum, item) => sum + item.keptBytes, 0);
  let doneBytes = 0;
  const sent: RemovedSegment[] = [];
  for (const item of plan.send) {
    signal.throwIfAborted();
    const { file, joinOffsetMs, keptBytes } = item;
    const wav = await sink.read(file.wavPath);
    const keptMs = keptBytes / KEEPER_BYTES_PER_MS;
    const cut = wav && trimKeeperWav(wav, joinOffsetMs, joinOffsetMs + keptMs);
    if (!cut) {
      refused += 1;
      continue;
    }
    const row = findRemoteRow(
      remote.segments,
      file.takeIndex,
      file.segmentIndex,
      participantId,
    );
    // Parts held for the longer file are sent again from the first.
    const recut =
      row?.expected_parts != null &&
      row.expected_parts !== keeperPcmParts(cut).length;
    try {
      await uploadKeeperWav({
        wav: cut,
        takeIndex: file.takeIndex,
        segmentIndex: file.segmentIndex,
        transport,
        ackedParts: recut ? [] : (row?.acked_parts ?? []),
        fileAck: false,
        joinOffsetMs,
        clippingRegions:
          file.clippingRegions &&
          trimClipRegions(file.clippingRegions, Math.ceil(keptMs)),
        clippingTruncated: file.clippingTruncated,
        signal,
        onProgress: (progress) =>
          watch.onProgress(doneBytes + progress.ackedBytes, totalBytes),
      });
      sent.push(item);
    } catch (error) {
      // One refused file does not hold back the others.
      if (!isSegmentRefusal(error)) throw error;
      refused += 1;
    }
    doneBytes += keptBytes;
  }

  if (sent.length > 0) {
    let verified: RecordUploadStatus;
    try {
      verified = await transport.status(signal);
    } catch (error) {
      // A grant that ended between the last part and this read leaves nothing to confirm.
      if (!isPermanentRejection(error)) throw error;
      return "unsent";
    }
    const unconfirmed = sent.some(({ file }) => {
      const row = findRemoteRow(
        verified.segments,
        file.takeIndex,
        file.segmentIndex,
        participantId,
      );
      return !row?.file_ack;
    });
    if (unconfirmed) return "pending";
  }
  return refused > 0 ? "unsent" : "saved";
}
