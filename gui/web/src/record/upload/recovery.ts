import {
  PCM_WAV_HEADER_BYTES,
  parseWavHeader,
  pcmWavHeader,
  type WavHeader,
} from "../../audio/wavHeader";
import { errorMessage } from "../../utils/apiError";
import { plural } from "../../utils/format";
import type { KeeperClipRegion } from "../keeper/clipRegions";
import { exclusionAt } from "../keeper/exclusion";
import { sha256Hex } from "../keeper/fingerprint";
import { KEEPER_OPFS_ROOT, keeperSegmentIndex } from "../keeper/opfsPath";
import {
  isKeeperPcmFormat,
  KEEPER_CHANNELS,
  KEEPER_FRAME_BYTES,
  KEEPER_SAMPLE_RATE,
} from "../keeper/pcm";
import { holdKeeperReclaim } from "../keeper/reclaim";
import {
  type ByteSink,
  copyBuffer,
  keeperMetaMatchesPath,
  keeperMetaPath,
  keeperSegmentPaths,
  keeperSessionTakeIndices,
  keeperWavPath,
  MAX_KEEPER_SEGMENTS,
  MAX_KEEPER_TAKES,
  missingKeeperWavState,
  type PendingKeeperMeta,
  parseKeeperMeta,
  prunedKeeperMarker,
  roomToneWavPath,
  writeKeeperMeta,
} from "../keeper/store";
import { type Span, spansFromMetas } from "../takeCoverage";
import { KEEPER_ALL_RECLAIMED_COPY } from "../types";
import {
  downloadEvidence,
  downloadNotice,
  waitingCopy,
} from "./downloadEvidence";

export { keeperDownloadAvailability } from "./downloadEvidence";

import { makeKeeperArchive } from "./archive";

/** Enough bytes to parse the RIFF/fmt/data chunk headers of a keeper WAV. */
const HEADER_PROBE_BYTES = 4096;
const knownPrunedAbsent = new WeakMap<ByteSink, Set<string>>();

/** Everything a recovery rewrite needs, gathered by one header-only probe. */
export type KeeperRecoveryPlan = {
  meta: PendingKeeperMeta;
  /** Whole PCM frames that will be kept. */
  pcmBytes: number;
  /** Trailing bytes of an incomplete final frame that will be dropped. */
  trimmedBytes: number;
};

export type KeeperRecoveryStatus =
  | {
      kind: "complete";
      samplesWritten: number;
      joinOffsetMs: number;
      clippingRegions?: KeeperClipRegion[];
      clippingTruncated?: boolean;
    }
  | { kind: "pruned" }
  /** Not finalized, and not inspected because capture may still be open. */
  | { kind: "pending" }
  | { kind: "recoverable"; plan: KeeperRecoveryPlan }
  | { kind: "unrecoverable"; reason: string };

type HeaderProbe = { size: number; header: WavHeader | null };

/** Read only the WAV header and file size, without copying the PCM. */
async function probeKeeperWav(
  sink: ByteSink,
  wavPath: string,
): Promise<HeaderProbe | null> {
  let size: number;
  let head: ArrayBuffer;
  if (sink.readBlob) {
    const blob = await sink.readBlob(wavPath);
    if (!blob) return null;
    size = blob.size;
    head = await blob.slice(0, HEADER_PROBE_BYTES).arrayBuffer();
  } else {
    const bytes = await sink.read(wavPath);
    if (!bytes) return null;
    size = bytes.byteLength;
    head = copyBuffer(bytes.subarray(0, HEADER_PROBE_BYTES));
  }
  try {
    return { size, header: parseWavHeader(head) };
  } catch {
    return { size, header: null };
  }
}

const NO_PCM_REASON =
  "The interrupted full-quality recording has no saved audio; download the copy kept on this device.";

/**
 * Classify one keeper segment. Complete segments are recognized from metadata
 * alone; pending ones are only probed (header bytes, never the PCM) when
 * `inspectPending` is true, i.e. once capture can no longer be writing them.
 */
export async function inspectKeeperRecovery(
  sink: ByteSink,
  wavPath: string,
  options: { inspectPending?: boolean } = {},
): Promise<KeeperRecoveryStatus> {
  const metaBytes = await sink.read(keeperMetaPath(wavPath));
  if (prunedKeeperMarker(metaBytes, wavPath)) {
    // A failed remove can leave the WAV alongside its marker; keep it visible.
    if (knownPrunedAbsent.get(sink)?.has(wavPath)) return { kind: "pruned" };
    if (await probeKeeperWav(sink, wavPath)) {
      return {
        kind: "unrecoverable",
        reason: "This device's copy has no readable recovery information.",
      };
    }
    let absent = knownPrunedAbsent.get(sink);
    if (!absent) {
      absent = new Set();
      knownPrunedAbsent.set(sink, absent);
    }
    absent.add(wavPath);
    return { kind: "pruned" };
  }
  const meta = parseKeeperMeta(metaBytes);
  if (!meta) {
    return {
      kind: "unrecoverable",
      reason: "This device's copy has no readable recovery information.",
    };
  }
  if (!keeperMetaMatchesPath(meta, wavPath)) {
    return {
      kind: "unrecoverable",
      reason:
        "This device's copy has invalid placement information; download it before leaving.",
    };
  }
  if (meta.complete === true) {
    return {
      kind: "complete",
      samplesWritten: meta.samplesWritten,
      joinOffsetMs: meta.joinOffsetMs,
      clippingRegions: meta.clippingRegions,
      clippingTruncated: meta.clippingTruncated,
    };
  }
  if (options.inspectPending === false) {
    return { kind: "pending" };
  }
  const probe = await probeKeeperWav(sink, wavPath);
  if (!probe || probe.size <= PCM_WAV_HEADER_BYTES) {
    return { kind: "unrecoverable", reason: NO_PCM_REASON };
  }
  const header = probe.header;
  if (
    !header ||
    !isKeeperPcmFormat(header) ||
    header.dataOffset !== PCM_WAV_HEADER_BYTES
  ) {
    return {
      kind: "unrecoverable",
      reason:
        "The interrupted full-quality recording is not a readable WAV; download the copy kept on this device.",
    };
  }
  const available = probe.size - header.dataOffset;
  const pcmBytes = available - (available % KEEPER_FRAME_BYTES);
  if (pcmBytes === 0) {
    return { kind: "unrecoverable", reason: NO_PCM_REASON };
  }
  return {
    kind: "recoverable",
    plan: { meta, pcmBytes, trimmedBytes: available - pcmBytes },
  };
}

/**
 * Finalize one inspected segment in place: patch its header (dropping any
 * incomplete trailing frame), then mark its metadata complete. Both writes are
 * atomic, and repeating them after a partial failure is idempotent.
 */
export async function recoverKeeperSegment(
  sink: ByteSink,
  wavPath: string,
  plan: KeeperRecoveryPlan,
): Promise<void> {
  const byteLength = PCM_WAV_HEADER_BYTES + plan.pcmBytes;
  const header = pcmWavHeader(
    plan.pcmBytes,
    KEEPER_SAMPLE_RATE,
    KEEPER_CHANNELS,
  );
  if (sink.rewriteHeader) {
    await sink.rewriteHeader(wavPath, header, byteLength);
  } else {
    const wav = await sink.read(wavPath);
    if (!wav || wav.byteLength < byteLength) {
      throw new Error(
        "The full-quality recording kept on this device changed during recovery.",
      );
    }
    const recovered = wav.slice(0, byteLength);
    recovered.set(header, 0);
    await sink.write(wavPath, recovered);
  }
  const finalized = await sink.read(wavPath);
  if (!finalized || finalized.byteLength !== byteLength) {
    throw new Error(
      "The full-quality recording kept on this device changed during recovery.",
    );
  }
  await writeKeeperMeta(sink, wavPath, {
    ...plan.meta,
    samplesWritten: plan.pcmBytes / KEEPER_FRAME_BYTES,
    complete: true,
    fileSha256: await sha256Hex(finalized),
    byteLength,
  });
}

export type KeeperRecoveryResult = {
  recovered: number;
  /** Segments whose incomplete trailing sample was dropped. */
  trimmed: number;
};

/**
 * Recover every readable pending segment. `canRecover` is re-checked before
 * each segment so a take that resumed mid-run is never touched. One failing
 * segment does not stop the others; all failures are reported together.
 */
export async function recoverLocalKeepers(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  lastTakeIndex: number,
  canRecover: () => boolean = () => true,
): Promise<KeeperRecoveryResult> {
  const result: KeeperRecoveryResult = { recovered: 0, trimmed: 0 };
  const failures: string[] = [];
  for await (const { takeIndex, segmentIndex, wavPath } of keeperSegmentPaths(
    sink,
    sessionId,
    participantId,
    lastTakeIndex,
  )) {
    if (!canRecover()) {
      failures.push(
        "Recording resumed before recovery finished; recover again after the take stops.",
      );
      break;
    }
    try {
      const status = await inspectKeeperRecovery(sink, wavPath);
      if (status.kind !== "recoverable") continue;
      await recoverKeeperSegment(sink, wavPath, status.plan);
      result.recovered += 1;
      if (status.plan.trimmedBytes > 0) result.trimmed += 1;
    } catch (error) {
      failures.push(
        `Take ${takeIndex + 1}, segment ${segmentIndex + 1}: ${errorMessage(error)}`,
      );
    }
  }
  if (failures.length > 0) {
    throw new Error(
      `Recovered ${result.recovered} partial ${result.recovered === 1 ? "segment" : "segments"}. ${failures.join(" ")}`,
    );
  }
  return result;
}

async function keeperBlob(sink: ByteSink, path: string): Promise<Blob | null> {
  if (sink.readBlob) return sink.readBlob(path);
  const bytes = await sink.read(path);
  if (!bytes) return null;
  return new Blob([copyBuffer(bytes)], { type: "audio/wav" });
}

/** Copy the room-tone bed into memory, or drop it. Never throws. */
async function readRoomTone(
  sink: ByteSink,
  path: string,
): Promise<Blob | null> {
  try {
    const bed = await keeperBlob(sink, path);
    if (!bed) return null;
    const bytes = await bed.arrayBuffer();
    if (bytes.byteLength === 0) return null;
    return new Blob([bytes], { type: "audio/wav" });
  } catch {
    return null;
  }
}

/**
 * Keeper reclaim stays paused this long after a recovery download is handed
 * to the browser: the archive references OPFS `File`s that are read lazily
 * while the download is written, so deleting one would fail the ZIP.
 */
export const RECOVERY_RECLAIM_GRACE_MS = 5 * 60_000;

async function withReclaimHeld<T>(
  sink: ByteSink,
  run: () => Promise<T>,
): Promise<T> {
  const release = await holdKeeperReclaim(sink);
  try {
    return await run();
  } finally {
    window.setTimeout(release, RECOVERY_RECLAIM_GRACE_MS);
  }
}

function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

export async function downloadLocalKeeper(
  sink: ByteSink,
  path: string,
  filename: string,
): Promise<boolean> {
  return withReclaimHeld(sink, async () => {
    const item = await downloadEvidence(sink, path);
    if (item.kind !== "available") return false;
    downloadBlob(
      item.complete ? item.blob : await playableWavBlob(item.blob),
      filename,
    );
    return true;
  });
}

export type ScannedKeeperSegment = {
  waiting?: boolean;
  unavailable?: boolean;
  takeIndex: number;
  segmentIndex: number;
  wavPath: string;
  state: "complete" | "recoverable" | "unrecoverable" | "pruned" | "reclaimed";
  byteLength: number;
  fileSha256?: string;
  joinOffsetMs?: number;
  clippingRegions?: KeeperClipRegion[];
  clippingTruncated?: boolean;
  plan?: KeeperRecoveryPlan;
  reason?: string;
};

export type ParticipantKeeperScan = {
  segments: ScannedKeeperSegment[];
  maxTakeIndex: number;
};

/**
 * Scan every take in OPFS for `(sessionId, participantId)` and classify each
 * segment with its byte size and SHA-256 fingerprint.
 */
export async function scanParticipantKeepers(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  minLastTakeIndex = -1,
): Promise<ParticipantKeeperScan> {
  const takes = await keeperSessionTakeIndices(
    sink,
    sessionId,
    minLastTakeIndex,
  );
  const segments: ScannedKeeperSegment[] = [];
  let maxTakeIndex = minLastTakeIndex;
  for (const takeIndex of takes) {
    const count = Math.min(
      await sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      MAX_KEEPER_SEGMENTS,
    );
    if (count > 0 && takeIndex > maxTakeIndex) {
      maxTakeIndex = takeIndex;
    }
    for (let segmentIndex = 0; segmentIndex < count; segmentIndex += 1) {
      const wavPath = keeperWavPath({
        sessionId,
        takeIndex,
        participantId,
        segmentIndex,
      });
      if (await exclusionAt(sink, wavPath)) continue;
      const status = await inspectKeeperRecovery(sink, wavPath, {
        inspectPending: true,
      });
      if (status.kind === "pruned") {
        segments.push({
          takeIndex,
          segmentIndex,
          wavPath,
          state: "pruned",
          byteLength: 0,
        });
        continue;
      }
      if (status.kind === "complete") {
        const meta = parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)));
        const blob = await keeperBlob(sink, wavPath);
        if (!blob) {
          segments.push({
            takeIndex,
            segmentIndex,
            wavPath,
            state: "reclaimed",
            byteLength: meta?.byteLength ?? 0,
            fileSha256: meta?.fileSha256,
            joinOffsetMs: status.joinOffsetMs,
          });
          continue;
        }
        segments.push({
          takeIndex,
          segmentIndex,
          wavPath,
          state: "complete",
          byteLength: blob.size,
          fileSha256: meta?.fileSha256,
          joinOffsetMs: status.joinOffsetMs,
          clippingRegions: status.clippingRegions,
          clippingTruncated: status.clippingTruncated,
        });
        continue;
      }
      if (status.kind === "recoverable") {
        segments.push({
          takeIndex,
          segmentIndex,
          wavPath,
          state: "recoverable",
          byteLength: PCM_WAV_HEADER_BYTES + status.plan.pcmBytes,
          plan: status.plan,
        });
        continue;
      }
      if (status.kind === "unrecoverable") {
        const item = await downloadEvidence(sink, wavPath);
        segments.push({
          takeIndex,
          segmentIndex,
          wavPath,
          state: "unrecoverable",
          byteLength:
            "size" in item
              ? item.size
              : item.kind === "available"
                ? item.blob.size
                : 0,
          ...(item.kind === "waiting"
            ? { waiting: true, reason: waitingCopy }
            : {
                reason: status.reason,
                ...(item.kind === "unavailable" ? { unavailable: true } : {}),
              }),
        });
      }
    }
  }
  return { segments, maxTakeIndex };
}

export type UnsentOriginKeeperFile = {
  waiting?: boolean;
  unavailable?: boolean;
  sessionId: string;
  takeIndex: number;
  participantId: string;
  segmentIndex: number;
  wavPath: string;
  byteLength: number;
  complete: boolean;
};

function readFourcc(view: DataView, offset: number): string {
  return String.fromCharCode(
    view.getUint8(offset),
    view.getUint8(offset + 1),
    view.getUint8(offset + 2),
    view.getUint8(offset + 3),
  );
}

/**
 * Return a playable WAV Blob without copying PCM or mutating OPFS. If an
 * interrupted keeper WAV still has zeroed or mismatched RIFF/data sizes in its
 * 44-byte PCM header, prepend a patched header over `blob.slice(44, ...)`.
 */
export async function playableWavBlob(blob: Blob): Promise<Blob> {
  if (blob.size <= PCM_WAV_HEADER_BYTES) return blob;
  let headBuf: ArrayBuffer;
  try {
    headBuf = await blob.slice(0, PCM_WAV_HEADER_BYTES).arrayBuffer();
  } catch {
    return blob;
  }
  if (headBuf.byteLength < PCM_WAV_HEADER_BYTES) return blob;
  const view = new DataView(headBuf);
  if (
    readFourcc(view, 0) !== "RIFF" ||
    readFourcc(view, 8) !== "WAVE" ||
    readFourcc(view, 12) !== "fmt " ||
    readFourcc(view, 36) !== "data"
  ) {
    return blob;
  }
  const audioFormat = view.getUint16(20, true);
  if (audioFormat !== 1) return blob;
  const channels = view.getUint16(22, true);
  const sampleRate = view.getUint32(24, true);
  const bitsPerSample = view.getUint16(34, true);
  const blockAlign =
    view.getUint16(32, true) || Math.floor((channels * bitsPerSample) / 8);
  if (
    channels <= 0 ||
    sampleRate <= 0 ||
    bitsPerSample <= 0 ||
    blockAlign <= 0
  ) {
    return blob;
  }
  const rawPcm = blob.size - PCM_WAV_HEADER_BYTES;
  const alignedPcm = rawPcm - (rawPcm % blockAlign);
  if (alignedPcm <= 0) return blob;
  const riffSize = view.getUint32(4, true);
  const dataSize = view.getUint32(40, true);
  if (dataSize === alignedPcm && riffSize === 36 + alignedPcm) {
    return blob;
  }
  const patched = new Uint8Array(PCM_WAV_HEADER_BYTES);
  patched.set(new Uint8Array(headBuf, 0, PCM_WAV_HEADER_BYTES));
  const out = new DataView(patched.buffer);
  out.setUint32(4, 36 + alignedPcm, true);
  out.setUint32(28, sampleRate * blockAlign, true);
  out.setUint16(32, blockAlign, true);
  out.setUint32(40, alignedPcm, true);
  return new Blob(
    [
      patched,
      blob.slice(PCM_WAV_HEADER_BYTES, PCM_WAV_HEADER_BYTES + alignedPcm),
    ],
    { type: "audio/wav" },
  );
}

/**
 * Scan every session directory under OPFS `Sharecut Recordings/` for any local
 * unsent `.wav` files (used when an expired/ended `/rec/<token>` link opens
 * without a live session snapshot).
 */
export async function scanAllOriginKeepers(
  sink: ByteSink,
): Promise<UnsentOriginKeeperFile[]> {
  if (!sink.entries) return [];
  const files: UnsentOriginKeeperFile[] = [];
  for await (const sessionEntry of sink.entries(KEEPER_OPFS_ROOT)) {
    if (
      sessionEntry.kind !== "directory" ||
      sessionEntry.name.startsWith(".")
    ) {
      continue;
    }
    const sessionId = sessionEntry.name;
    const sessionPath = `${KEEPER_OPFS_ROOT}/${sessionId}`;
    for await (const takeEntry of sink.entries(sessionPath)) {
      if (takeEntry.kind !== "directory" || !/^\d+$/.test(takeEntry.name)) {
        continue;
      }
      const takeIndex = Number(takeEntry.name);
      if (takeIndex < 0 || takeIndex >= MAX_KEEPER_TAKES) continue;
      const takePath = `${sessionPath}/${takeEntry.name}`;
      for await (const participantEntry of sink.entries(takePath)) {
        if (participantEntry.kind !== "directory") continue;
        const participantId = participantEntry.name;
        const participantPath = `${takePath}/${participantId}`;
        for await (const entry of sink.entries(participantPath)) {
          if (entry.kind !== "file" || !/^\d+\.wav$/i.test(entry.name)) {
            continue;
          }
          const segmentIndex = keeperSegmentIndex(entry.name);
          if (
            segmentIndex === null ||
            segmentIndex < 0 ||
            segmentIndex >= MAX_KEEPER_SEGMENTS
          ) {
            continue;
          }
          const wavPath = `${participantPath}/${entry.name}`;
          const item = await downloadEvidence(sink, wavPath);
          if (item.kind !== "available" && !("size" in item)) continue;
          const byteLength = "size" in item ? item.size : item.blob.size;
          if (byteLength > 0 && byteLength <= PCM_WAV_HEADER_BYTES) continue;
          files.push({
            ...(item.kind === "waiting"
              ? { waiting: true }
              : item.kind === "unavailable"
                ? { unavailable: true }
                : {}),
            sessionId,
            takeIndex,
            participantId,
            segmentIndex,
            wavPath,
            byteLength,
            complete: item.kind === "available" && item.complete,
          });
        }
      }
    }
  }
  return files.sort(
    (a, b) =>
      a.sessionId.localeCompare(b.sessionId) ||
      a.takeIndex - b.takeIndex ||
      a.participantId.localeCompare(b.participantId) ||
      a.segmentIndex - b.segmentIndex,
  );
}

/** Export any unsent local WAVs discovered across sessions on this origin. */
export async function downloadOriginKeepers(
  sink: ByteSink,
  files: readonly UnsentOriginKeeperFile[],
): Promise<void> {
  return withReclaimHeld(sink, async () => {
    const entries: Array<{ filename: string; data: Blob }> = [];
    let waiting = false;
    let unavailable = false;
    for (const file of files) {
      const item = await downloadEvidence(sink, file.wavPath);
      if (item.kind === "unavailable") {
        unavailable = true;
        continue;
      }
      if (item.kind === "waiting") {
        waiting = true;
        continue;
      }
      if (item.kind !== "available") continue;
      const suffix = item.complete ? "" : "-partial";
      const data = item.complete ? item.blob : await playableWavBlob(item.blob);
      entries.push({
        filename: `full-quality-take-${file.takeIndex + 1}-segment-${file.segmentIndex + 1}${suffix}.wav`,
        data,
      });
    }
    if (entries.length === 0) {
      downloadNotice(false, waiting, unavailable);
      throw new Error("No full-quality recording is available to download.");
    }
    if (entries.length === 1 && entries[0]) {
      downloadBlob(entries[0].data, entries[0].filename);
      downloadNotice(true, waiting, unavailable);
      return;
    }
    const archive = await makeKeeperArchive(entries);
    downloadBlob(archive, "full-quality-recordings.zip");
    downloadNotice(true, waiting, unavailable);
  });
}

/**
 * Whether a finalized segment still holds the audio its metadata promises.
 * `wavBytes` is null once the WAV was reclaimed after landing. A WAV cut short
 * of its finalized length is a lost segment, for the scan and the upload pass
 * alike, so the two can never disagree about whether a take has audio.
 */
export function finalizedSegmentHoldsAudio(
  samplesWritten: number,
  wavBytes: number | null,
): boolean {
  if (samplesWritten <= 0) return false;
  return (
    wavBytes === null ||
    wavBytes >= PCM_WAV_HEADER_BYTES + samplesWritten * KEEPER_FRAME_BYTES
  );
}

/**
 * What one take left on the device. `segments` counts only segments that hold
 * audio: a header-only WAV, or a finished segment with no samples, is lost and
 * adds nothing. `unsent` is true while any of those still has its WAV.
 */
export type LocalTake = {
  segments: number;
  spans: readonly Span[];
  unsent: boolean;
};

/** Per take with audio on this device, from each segment's metadata read once. */
export async function scanLocalTakes(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  lastTakeIndex: number,
): Promise<ReadonlyMap<number, LocalTake>> {
  const takes = new Map<number, LocalTake>();
  for await (const { takeIndex, wavPath } of keeperSegmentPaths(
    sink,
    sessionId,
    participantId,
    lastTakeIndex,
  )) {
    if (await exclusionAt(sink, wavPath)) continue;
    const meta = parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)));
    const blob = await keeperBlob(sink, wavPath);
    const holdsAudio = meta?.complete
      ? finalizedSegmentHoldsAudio(meta.samplesWritten, blob?.size ?? null)
      : blob !== null && blob.size > PCM_WAV_HEADER_BYTES;
    if (!holdsAudio) continue;
    const take = takes.get(takeIndex) ?? {
      segments: 0,
      spans: [],
      unsent: false,
    };
    const span: Span[] =
      meta?.complete === true
        ? spansFromMetas([meta])
        : [
            {
              startMs: meta?.joinOffsetMs ?? 0,
              durationMs: ((blob?.size ?? 0) - PCM_WAV_HEADER_BYTES) / 96,
            },
          ];
    takes.set(takeIndex, {
      segments: take.segments + 1,
      spans: [...take.spans, ...span],
      unsent: take.unsent || blob !== null,
    });
  }
  return takes;
}

export async function downloadLocalKeepers(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  lastTakeIndex: number,
): Promise<void> {
  return withReclaimHeld(sink, async () => {
    let waiting = false;
    let unavailable = false;
    let downloaded = 0;
    let missing = 0;
    let reclaimed = 0;
    let pruned = 0;
    const entries: Array<{ filename: string; data: Blob }> = [];
    for await (const { takeIndex, segmentIndex, wavPath } of keeperSegmentPaths(
      sink,
      sessionId,
      participantId,
      lastTakeIndex,
    )) {
      const item = await downloadEvidence(sink, wavPath);
      if (item.kind === "excluded") continue;
      if (item.kind === "unavailable") {
        unavailable = true;
        continue;
      }
      if (item.kind === "waiting") {
        waiting = true;
        continue;
      }
      if (item.kind === "available") {
        const { complete, blob } = item;
        const suffix = complete ? "" : "-partial";
        const data = complete ? blob : await playableWavBlob(blob);
        entries.push({
          filename: `full-quality-take-${takeIndex + 1}-segment-${segmentIndex + 1}${suffix}.wav`,
          data,
        });
        downloaded += 1;
      } else {
        const state = await missingKeeperWavState(sink, wavPath);
        if (state === "reclaimed") {
          // Landed safely on the host and cleared locally; not lost audio.
          reclaimed += 1;
        } else if (state === "missing") {
          missing += 1;
        } else {
          pruned += 1;
        }
      }
    }
    if (!downloaded) downloadNotice(false, waiting, unavailable);
    if (downloaded === 0 && missing === 0 && pruned === 0 && reclaimed > 0) {
      throw new Error(KEEPER_ALL_RECLAIMED_COPY);
    }
    if (downloaded === 0) {
      throw new Error(
        pruned > 0
          ? `${pruned} ${plural(pruned, "segment")} of your full-quality recording expired after seven days; no copy is available to download.`
          : "No full-quality recording is available to download.",
      );
    }
    // The room-tone bed is its own file beside the takes; add it when the browser still
    // holds it. It is not a recording, so it never counts toward the totals above and its
    // absence (skipped, too loud, or already landed and cleared) is not an error.
    // An unreadable bed is left out: it must never cost the person their recordings.
    // It is copied into memory so neither the CRC pass nor the later download read
    // touches an OPFS file that can change underneath it.
    const roomTone = await readRoomTone(
      sink,
      roomToneWavPath(sessionId, participantId),
    );
    if (roomTone) {
      entries.push({ filename: "room-tone.wav", data: roomTone });
    }
    const archive = await makeKeeperArchive(entries);
    downloadBlob(archive, `full-quality-recordings-${participantId}.zip`);
    if (!missing && !pruned) downloadNotice(true, waiting, unavailable);
    if (missing > 0 || pruned > 0) {
      const losses = [
        waiting
          ? "More audio is saved on this device, waiting for room confirmation."
          : null,
        unavailable ? "Some recording details could not be read." : null,
        missing > 0
          ? `${missing} missing ${plural(missing, "segment")} could not be exported`
          : null,
        pruned > 0
          ? `${pruned} ${plural(pruned, "segment")} expired after seven days`
          : null,
      ].filter(Boolean);
      throw new Error(
        `Downloaded ${downloaded} full-quality ${plural(downloaded, "recording")}; ${losses.join("; ")}.`,
      );
    }
  });
}
