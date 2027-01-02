/**
 * A removed guest's send of what this device recorded before the removal: the
 * audio, then the video. The host's status reply says how much of each take it
 * still takes; the files on the device are only read, apart from reconciling
 * pending audio and finishing files a crash left open.
 */
import { isPermanentRejection } from "../../utils/apiError";
import { sliceClipRegions } from "../keeper/clipRegions";
import { reconcileInventory } from "../keeper/reconcile";
import type { ByteSink } from "../keeper/store";
import { videoSendKey } from "../keeper/videoSendQueue";
import { keeperPcmParts } from "./chunker";
import { isRemovedRefusal, isSegmentRefusal } from "./http";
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
import type { RemovedVideo } from "./removedVideo";
import type { RecordUploadStatus, RecordUploadTransport } from "./transport";
import {
  KEEPER_BYTES_PER_MS,
  type KeeperPiece,
  recordedPieces,
  sliceKeeperWav,
} from "./trimKeeperWav";

type Grant = NonNullable<RecordUploadStatus["removed_send"]>;
type Rows = RecordUploadStatus["segments"];

export type RemovedSegment = KeeperPiece & {
  file: ScannedKeeperSegment;
  /** The file's own index, or a free one for a stretch after a missed pause. */
  segmentIndex: number;
  bytes: number;
};

export type RemovedPlan = {
  send: RemovedSegment[];
  /** Files with audio the host will not take: a take with no grant. */
  refused: number;
};

/**
 * Which stretches of which files to send: up to the take's last recording clock
 * ms, without the pauses this page missed, and no more audio in the take than
 * its total. What the host already holds in full is done.
 */
export function planRemovedSend(
  scanned: readonly ScannedKeeperSegment[],
  grant: Pick<Grant, "takes" | "discarded_takes">,
  rows: Rows,
  participantId: string,
): RemovedPlan {
  const plan: RemovedPlan = { send: [], refused: 0 };
  const inOrder = [...scanned].sort(
    (a, b) => a.takeIndex - b.takeIndex || a.segmentIndex - b.segmentIndex,
  );
  const nextFree = new Map<number, number>();
  for (const file of inOrder) {
    nextFree.set(file.takeIndex, file.segmentIndex + 1);
  }
  const rowOf = (takeIndex: number, segmentIndex: number) =>
    findRemoteRow(rows, takeIndex, segmentIndex, participantId);
  const pieces: RemovedSegment[] = [];
  for (const file of inOrder) {
    const { takeIndex } = file;
    const pcmBytes = segmentPcmBytes(file.byteLength);
    const lost = file.state === "recoverable" || file.state === "unrecoverable";
    if (pcmBytes <= 0 || !(lost || file.state === "complete")) continue;
    if (grant.discarded_takes.includes(takeIndex)) continue;
    const row = rowOf(takeIndex, file.segmentIndex);
    const take = grant.takes.find((entry) => entry.take_index === takeIndex);
    if (lost || !take) {
      if (lost || !row?.file_ack) plan.refused += 1;
      continue;
    }
    const cut = recordedPieces(
      file.joinOffsetMs ?? 0,
      pcmBytes / KEEPER_BYTES_PER_MS,
      take.limit_ms,
      take.pauses,
    ).map((piece, at) => {
      const free = nextFree.get(takeIndex) ?? 0;
      if (at > 0) nextFree.set(takeIndex, free + 1);
      return {
        ...piece,
        file,
        segmentIndex: at > 0 ? free : file.segmentIndex,
        bytes: Math.round((piece.endMs - piece.startMs) * KEEPER_BYTES_PER_MS),
      };
    });
    const heldWhole =
      row?.file_ack &&
      (row.byte_length == null || row.byte_length >= file.byteLength);
    if (!heldWhole) pieces.push(...cut);
  }
  const unfinished = new Set(
    pieces.map((piece) => `${piece.file.takeIndex}:${piece.segmentIndex}`),
  );
  const budgets = new Map(
    grant.takes.map((take) => [
      take.take_index,
      take.total_ms * KEEPER_BYTES_PER_MS,
    ]),
  );
  for (const row of rows) {
    const budget = budgets.get(row.take_index);
    if (budget === undefined || row.participant_id !== participantId) continue;
    const resent =
      !row.file_ack && unfinished.has(`${row.take_index}:${row.segment_index}`);
    if (resent) continue;
    const held = row.byte_length
      ? segmentPcmBytes(row.byte_length)
      : ackedBytesForSegment(Number.MAX_SAFE_INTEGER, row.acked_parts);
    budgets.set(row.take_index, budget - held);
  }
  for (const piece of pieces) {
    const { takeIndex } = piece.file;
    if (rowOf(takeIndex, piece.segmentIndex)?.file_ack) continue;
    const budget = Math.max(0, budgets.get(takeIndex) ?? 0);
    const bytes = Math.min(
      piece.bytes,
      budget - (budget % KEEPER_BYTES_PER_MS),
    );
    if (bytes <= 0) continue;
    budgets.set(takeIndex, budget - bytes);
    const endMs = piece.startMs + bytes / KEEPER_BYTES_PER_MS;
    plan.send.push({ ...piece, bytes, endMs });
  }
  return plan;
}

type VideoOutcome = {
  /** Segments the host holds whole. */
  videoHeld: ReadonlySet<string>;
};

export type RemovedSendResult =
  /** The host grants nothing, or this device holds no recording. */
  | { kind: "none" }
  /** `videoCutShort`: the end of the video before the removal stayed behind. */
  | ({ kind: "saved"; videoCutShort: boolean } & VideoOutcome)
  /**
   * Something here did not reach the host and will not by itself. `audio`:
   * this device holds audio of theirs, so a saved copy has something in it.
   */
  | ({ kind: "unsent"; videoUnsent: boolean; audio: boolean } & VideoOutcome)
  /** Everything was sent; the host has not confirmed every file yet. */
  | { kind: "pending" };

export type RemovedSendWatch = {
  /**
   * The host granted the send, and this device has recordings. Called for the
   * audio at once, and again when the video has been read.
   */
  onFiles: (found: {
    sessionId: string;
    lastTakeIndex: number;
    hasVideo: boolean;
    hasAudio: boolean;
  }) => void;
  onProgress: (sentBytes: number, totalBytes: number) => void;
};

/** One pass over this device's recordings. Throws when it is worth retrying, or the grant ended. */
export async function sendRemovedRecording(args: {
  video: RemovedVideo;
  sink: ByteSink;
  transport: RecordUploadTransport;
  participantId: string;
  signal: AbortSignal;
  watch: RemovedSendWatch;
}): Promise<RemovedSendResult> {
  const { video, sink, transport, participantId, signal, watch } = args;
  const remote = await transport.status(signal);
  const grant = remote.removed_send;
  const sessionId = remote.session_id;
  if (!grant || !sessionId) return { kind: "none" };
  const lastGranted = Math.max(-1, ...grant.takes.map((t) => t.take_index));
  signal.throwIfAborted();
  await reconcileInventory(
    sink,
    sessionId,
    participantId,
    grant.takes.flatMap(({ take_index, timing }) =>
      timing?.consent_windows?.[participantId]?.length &&
      !grant.discarded_takes.includes(take_index)
        ? [{ ...timing, take_index }]
        : [],
    ),
  );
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
  const onDevice = scan.segments.some(
    (file) =>
      segmentPcmBytes(file.byteLength) > 0 &&
      file.state !== "pruned" &&
      file.state !== "reclaimed",
  );
  if (onDevice) {
    watch.onFiles({
      sessionId,
      lastTakeIndex: scan.maxTakeIndex,
      hasVideo: false,
      hasAudio: true,
    });
  }
  const plan = planRemovedSend(
    scan.segments,
    grant,
    remote.segments,
    participantId,
  );
  let refused = plan.refused;
  let totalBytes = plan.send.reduce((sum, item) => sum + item.bytes, 0);
  let doneBytes = 0;
  const videoPlanned = video.plan(sessionId, grant, signal).then((found) => {
    for (const source of found.send) totalBytes += source.segment.bytes;
    if (found.lastTakeIndex >= 0) {
      watch.onFiles({
        sessionId,
        lastTakeIndex: Math.max(scan.maxTakeIndex, found.lastTakeIndex),
        hasVideo: true,
        hasAudio: onDevice,
      });
    }
    return found;
  });
  videoPlanned.catch(() => undefined);
  if (!onDevice && (await videoPlanned).lastTakeIndex < 0) {
    return { kind: "none" };
  }
  const sent: RemovedSegment[] = [];
  for (const item of plan.send) {
    signal.throwIfAborted();
    const { file, segmentIndex, startMs, endMs, joinOffsetMs, bytes } = item;
    const wav = await sink.read(file.wavPath);
    if (!wav) {
      refused += 1;
      continue;
    }
    const cut = sliceKeeperWav(wav, startMs, endMs);
    const row = findRemoteRow(
      remote.segments,
      file.takeIndex,
      segmentIndex,
      participantId,
    );
    const recut =
      row?.expected_parts != null &&
      row.expected_parts !== keeperPcmParts(cut).length;
    try {
      await uploadKeeperWav({
        wav: cut,
        takeIndex: file.takeIndex,
        segmentIndex,
        transport,
        ackedParts: recut ? [] : (row?.acked_parts ?? []),
        fileAck: false,
        joinOffsetMs,
        clippingRegions:
          file.clippingRegions &&
          sliceClipRegions(file.clippingRegions, startMs, Math.ceil(endMs)),
        clippingTruncated: file.clippingTruncated,
        signal,
        onProgress: (progress) =>
          watch.onProgress(doneBytes + progress.ackedBytes, totalBytes),
      });
      sent.push(item);
    } catch (error) {
      if (!isSegmentRefusal(error)) throw error;
      refused += 1;
    }
    doneBytes += bytes;
  }

  const videoPlan = await videoPlanned;
  const videoHeld = new Set(videoPlan.held);
  let videoSent = videoHeld.size;
  let videoUnsent = videoPlan.unsent;
  let videoTurnedDown = false;
  for (const source of videoPlan.send) {
    signal.throwIfAborted();
    const taken = await video.send(source, signal, (stored) =>
      watch.onProgress(doneBytes + stored, totalBytes),
    );
    if (taken) {
      videoSent += 1;
      const key = videoSendKey(source.segment.take, source.segment.segment);
      if (videoPlan.whole.has(key)) videoHeld.add(key);
    } else {
      videoUnsent += 1;
      videoTurnedDown = true;
    }
    doneBytes += source.segment.bytes;
  }
  const cutWithNothingSent = videoPlan.cutShort && videoSent === 0;
  if (cutWithNothingSent) videoUnsent += 1;
  const unsent = (): RemovedSendResult => ({
    kind: "unsent",
    videoUnsent: videoUnsent > 0,
    videoHeld,
    audio: onDevice,
  });

  if (sent.length > 0) {
    let verified: RecordUploadStatus;
    try {
      verified = await transport.status(signal);
    } catch (error) {
      if (!isPermanentRejection(error) || isRemovedRefusal(error)) throw error;
      return unsent();
    }
    const unconfirmed = sent.some(({ file, segmentIndex }) => {
      const row = findRemoteRow(
        verified.segments,
        file.takeIndex,
        segmentIndex,
        participantId,
      );
      return !row?.file_ack;
    });
    if (unconfirmed) return { kind: "pending" };
  } else if (videoTurnedDown) {
    // A video refusal says only no; the status says whether it was the host's.
    await transport.status(signal).catch((error: unknown) => {
      if (isRemovedRefusal(error)) throw error;
    });
  }
  return refused > 0 || videoUnsent > 0
    ? unsent()
    : { kind: "saved", videoCutShort: videoPlan.cutShort, videoHeld };
}
