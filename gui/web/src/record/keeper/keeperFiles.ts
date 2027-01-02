import { pcmWavHeader } from "../../audio/wavHeader";
import { raceTimeout } from "../../utils/raceTimeout";
import { ClipRegionTracker } from "./clipRegions";
import { withKeeperDeletion } from "./deletionGuard";
import { reserveExclusion } from "./exclusion";
import { keeperFileFingerprint } from "./fingerprint";
import { KEEPER_FRAME_BYTES, KEEPER_SAMPLE_RATE } from "./pcm";
import { pending, writeWaiting } from "./reconcile";
import type { RoomStart } from "./roomStart";
import type { KeeperCursor, OpenSegment } from "./segments";
import {
  type ByteSink,
  type ByteStream,
  type KeeperMeta,
  keeperMetaMatchesPath,
  keeperMetaPath,
  keeperWavPath,
  parseKeeperMeta,
  removeBestEffort,
  truncateKeeperWav,
  writeKeeperMeta,
} from "./store";

export const KEEPER_WAV_HEADER_BYTES = 44;
const KEEPER_OPERATION_TIMEOUT_MS = 5_000;
/** A limit that ends this late was held up with the whole page, not by the disk. */
const PAGE_STALL_MS = 1_000;
/**
 * Conservative OPFS commit throughput. The in-place sync-access writer closes
 * in constant time, but the `createWritable()` fallback still commits a swap
 * file on close, so the close deadline keeps growing with segment size instead
 * of failing a long, healthy segment.
 */
const KEEPER_CLOSE_BYTES_PER_MS = 10_000;
/** Guest-facing reason; the technical detail is kept on `Error.cause`. */
export const KEEPER_STALL_MESSAGE = "this device's storage couldn't keep up.";

/** OPFS was too slow or stalled; `cause` carries the technical detail. */
export class KeeperStallError extends Error {
  constructor(detail: string) {
    super(KEEPER_STALL_MESSAGE, { cause: new Error(detail) });
    this.name = "KeeperStallError";
  }
}

/** One file of a take, from the moment its index is taken until it is finished. */
export type SegmentWriter = {
  open: OpenSegment;
  readonly sessionId: string;
  readonly participantId: string;
  readonly wavPath: string;
  readonly clipping: ClipRegionTracker;
  accepted: number;
  samples: number;
  pending: Int16Array[];
  pendingSamples: number;
  openTried: boolean;
  stream: ByteStream | null;
  pendingMeta: Promise<void> | null;
  pendingMetaFailed: boolean;
  metaJoinOffsetMs: number | null;
  /** Takes no more PCM: once written it is finished in the background. */
  ended: boolean;
  /** Samples to keep of an ended file when a pause or Stop cuts it; null keeps all. */
  keep: number | null;
  excludedAt?: number;
  endAt?: number;
  wallMs?: number;
  metaWall?: number;
  upperWall?: number | null;
  metaUpper?: number | null;
  waiting?: boolean;
  /** From the first sample until no word from the room can change the file's place or cut. */
  start: RoomStart | null;
  /** All it took is on disk and it takes no more. */
  drained: boolean;
  /** Settles once the file is finished, or left for recovery. */
  readonly done: Promise<void>;
  readonly settle: () => void;
};

export type KeeperFileLimits = {
  operationTimeoutMs?: number;
  closeBytesPerMs?: number;
};

/** Opens and finishes single keeper files, each step within a time limit. */
export class KeeperFiles {
  private readonly operationTimeoutMs: number;
  private readonly closeBytesPerMs: number;
  private readonly sink: ByteSink;

  constructor(sink: ByteSink, limits: KeeperFileLimits) {
    this.sink = sink;
    this.operationTimeoutMs =
      limits.operationTimeoutMs ?? KEEPER_OPERATION_TIMEOUT_MS;
    this.closeBytesPerMs = limits.closeBytesPerMs ?? KEEPER_CLOSE_BYTES_PER_MS;
  }

  create(
    open: OpenSegment,
    sessionId: string,
    participantId: string,
  ): SegmentWriter {
    let settle = () => {};
    const done = new Promise<void>((resolve) => {
      settle = resolve;
    });
    return {
      open,
      sessionId,
      participantId,
      wavPath: keeperWavPath({
        sessionId,
        participantId,
        takeIndex: open.takeIndex,
        segmentIndex: open.segmentIndex,
      }),
      clipping: new ClipRegionTracker(),
      accepted: 0,
      samples: 0,
      pending: [],
      pendingSamples: 0,
      openTried: false,
      stream: null,
      pendingMeta: null,
      pendingMetaFailed: false,
      metaJoinOffsetMs: null,
      ended: false,
      keep: null,
      start: null,
      drained: false,
      done,
      settle,
    };
  }
  async restoreCursor(
    sessionId: string,
    takeIndex: number,
    participantId: string,
    reported = 0,
  ): Promise<KeeperCursor> {
    let next = await this.bounded(
      this.sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      "segment scan",
    );
    if (next > reported) {
      const tail = keeperWavPath({
        sessionId,
        takeIndex,
        participantId,
        segmentIndex: next - 1,
      });
      // An active createWritable stream can look empty until it closes.
      const removed = await withKeeperDeletion(this.sink, () =>
        this.dropEmptyPending(tail),
      );
      if (!removed.held && removed.value) next -= 1;
    }
    return {
      takeIndex,
      nextSegmentIndex: next,
      open: null,
    };
  }

  private async dropEmptyPending(wavPath: string): Promise<boolean> {
    if (
      this.sink.hasKeeperJournal &&
      (await this.bounded(this.sink.hasKeeperJournal(wavPath), "segment scan"))
    )
      return false;
    const bytes = await this.bounded(
      this.sink.read(keeperMetaPath(wavPath)),
      "segment scan",
    );
    if (bytes) {
      const marker = pending(bytes, wavPath) ?? parseKeeperMeta(bytes);
      if (
        !marker ||
        !keeperMetaMatchesPath(marker, wavPath) ||
        marker.samplesWritten !== 0 ||
        marker.fileSha256 ||
        marker.byteLength !== undefined ||
        "parts" in marker ||
        ("complete" in marker && marker.complete)
      )
        return false;
    }
    const wav = await this.bounded(
      Promise.resolve(
        this.sink.readBlob
          ? this.sink.readBlob(wavPath)
          : this.sink.read(wavPath),
      ),
      "segment scan",
    );
    const size = wav instanceof Blob ? wav.size : (wav?.byteLength ?? 0);
    if (size !== 0 && size !== KEEPER_WAV_HEADER_BYTES) {
      return false;
    }
    if (!(await removeBestEffort(this.sink, wavPath))) {
      return false;
    }
    return removeBestEffort(this.sink, keeperMetaPath(wavPath));
  }

  /** A new file that holds an empty WAV header. `fail` hears of an error before the close. */
  async open(
    wavPath: string,
    fail: (error: unknown) => void,
  ): Promise<ByteStream> {
    let stream: ByteStream | null = null;
    let opened: Promise<ByteStream> | null = null;
    try {
      // Opening precedes the first timestamped sample and room evidence.
      opened = this.sink.open(wavPath, true);
      stream = await this.bounded(opened, "open");
      await this.bounded(
        stream.write(pcmWavHeader(0, KEEPER_SAMPLE_RATE, 1), 0),
        "header write",
      );
      return stream;
    } catch (error) {
      fail(error);
      if (stream) {
        await this.close(stream, 0);
      } else if (opened) {
        void opened.then(
          (late) => this.close(late, 0),
          () => undefined,
        );
      }
      throw error;
    }
  }

  /** Its complete metadata; "empty" once its files are gone; null while it is left as it is. */
  async finalize(
    segment: SegmentWriter,
    onCut: () => void,
    fail: (error: unknown) => void,
  ): Promise<KeeperMeta | "empty" | null> {
    const { stream, wavPath, samples: samplesWritten } = segment;
    if (!stream) return null;
    segment.stream = null;
    await segment.pendingMeta;
    segment.pendingMeta = null;
    if (segment.pendingMetaFailed || samplesWritten !== segment.accepted) {
      await this.close(stream, samplesWritten);
      return null;
    }
    if (samplesWritten === 0) return this.discardEmpty(stream, wavPath, fail);
    const keptSamples = segment.keep ?? samplesWritten;
    if (segment.waiting) {
      if (await this.closeWhole(stream, samplesWritten, fail))
        await this.writeMeta(segment, samplesWritten, false);
      return null;
    }
    if (segment.excludedAt !== undefined) {
      if (!(await this.closeWhole(stream, samplesWritten, fail))) return null;
      const { participantId, sessionId, open, excludedAt } = segment;
      await this.bounded(
        reserveExclusion(this.sink, wavPath, {
          ...open,
          sessionId,
          participantId,
          excluded: true,
          start_wall_ms: excludedAt,
          end_wall_ms: Math.ceil(
            excludedAt + (samplesWritten * 1000) / KEEPER_SAMPLE_RATE,
          ),
        }),
        "reserve excluded index",
      );
      if (segment.clipping.truncateToSamples(0)) onCut();
      return null;
    }
    const header = pcmWavHeader(
      keptSamples * KEEPER_FRAME_BYTES,
      KEEPER_SAMPLE_RATE,
      1,
    );
    if (keptSamples === samplesWritten) {
      try {
        await this.bounded(stream.write(header, 0), "final header write");
      } catch (error) {
        fail(error);
        await this.close(stream, samplesWritten);
        return null;
      }
      if (!(await this.closeWhole(stream, samplesWritten, fail))) return null;
    } else {
      if (!(await this.closeWhole(stream, samplesWritten, fail))) return null;
      try {
        await truncateKeeperWav(
          this.sink,
          wavPath,
          header,
          KEEPER_WAV_HEADER_BYTES + keptSamples * KEEPER_FRAME_BYTES,
          (op, label, timeoutMs) => this.bounded(op, label, timeoutMs),
          this.hashTimeoutMs(samplesWritten),
          this.closeTimeoutMs(keptSamples),
        );
      } catch (error) {
        fail(error);
        return null;
      }
      segment.samples = keptSamples;
      if (segment.clipping.truncateToSamples(keptSamples)) {
        onCut();
      }
    }
    const fingerprint = await this.bounded(
      keeperFileFingerprint(this.sink, wavPath),
      "final WAV hash",
      this.hashTimeoutMs(keptSamples),
    );
    if (
      !fingerprint ||
      fingerprint.byteLength !==
        KEEPER_WAV_HEADER_BYTES + keptSamples * KEEPER_FRAME_BYTES
    ) {
      throw new Error(
        "The finalized full-quality recording changed before its details were saved.",
      );
    }
    return this.writeMeta(segment, keptSamples, true, fingerprint);
  }

  private async closeWhole(
    stream: ByteStream,
    samples: number,
    fail: (error: unknown) => void,
  ): Promise<boolean> {
    try {
      await this.bounded(stream.close(), "close", this.closeTimeoutMs(samples));
      return true;
    } catch (error) {
      fail(error);
      void Promise.resolve()
        .then(() => stream.abort?.())
        .catch(() => undefined);
      return false;
    }
  }

  /**
   * A segment that never received audio was never reported, so it leaves no
   * files and gives its index back; the server owes contiguous indices. Only
   * a close that resolved is safe to undo: a late close could recreate the path.
   */
  private async discardEmpty(
    stream: ByteStream,
    wavPath: string,
    fail: (error: unknown) => void,
  ): Promise<"empty" | null> {
    if (!(await this.closeWhole(stream, 0, fail))) return null;
    // The WAV goes first: the index scan counts WAVs, so a failed removal must
    // leave the meta that lets a reload recognise and drop the empty pair.
    const gone =
      (await removeBestEffort(this.sink, wavPath)) &&
      (await removeBestEffort(this.sink, keeperMetaPath(wavPath)));
    return gone ? "empty" : null;
  }

  async writeMeta(
    segment: SegmentWriter,
    samplesWritten: number,
    complete: boolean,
    fingerprint?: Pick<KeeperMeta, "fileSha256" | "byteLength">,
  ): Promise<KeeperMeta> {
    const { open, sessionId, participantId, wavPath, clipping } = segment;
    const meta: KeeperMeta = {
      sessionId,
      takeIndex: open.takeIndex,
      participantId,
      segmentIndex: open.segmentIndex,
      sampleRate: KEEPER_SAMPLE_RATE,
      joinOffsetMs: open.joinOffsetMs,
      samplesWritten,
      complete,
      ...fingerprint,
      ...(complete
        ? {
            clippingRegions: clipping.regionsMs(),
            ...(clipping.truncated ? { clippingTruncated: true } : {}),
          }
        : {}),
    };
    await this.bounded(
      !complete && segment.wallMs !== undefined
        ? writeWaiting(
            this.sink,
            wavPath,
            meta,
            segment.wallMs,
            segment.upperWall,
          )
        : writeKeeperMeta(this.sink, wavPath, meta),
      complete ? "metadata write" : "pending metadata write",
    );
    return meta;
  }

  /** Release a failed writable, waiting no longer than its close deadline. */
  async close(stream: ByteStream, samples: number): Promise<void> {
    try {
      await this.bounded(
        Promise.resolve().then(() => stream.close()),
        "close",
        this.closeTimeoutMs(samples),
      );
    } catch {
      // A faulty or hung sink must not block retry or teardown past the limit;
      // abort releases whatever the stream still holds (an exclusive OPFS handle).
      void Promise.resolve()
        .then(() => stream.abort?.())
        .catch(() => undefined);
    }
  }

  private closeTimeoutMs(samples: number): number {
    return (
      this.operationTimeoutMs +
      Math.ceil((samples * KEEPER_FRAME_BYTES) / this.closeBytesPerMs)
    );
  }

  /** Hashing streams the closed file and gets time proportional to its size. */
  private hashTimeoutMs(samples: number): number {
    return (
      Math.max(1_000, this.operationTimeoutMs) +
      Math.ceil((samples * KEEPER_FRAME_BYTES) / this.closeBytesPerMs)
    );
  }

  /**
   * Race an OPFS operation against a wall-clock limit. The operation itself is
   * not cancelled; callers must ignore its late completion.
   */
  async bounded<T>(
    operation: Promise<T>,
    label: string,
    timeoutMs = this.operationTimeoutMs,
  ): Promise<T> {
    const settled = operation.then((value) => ({ value }));
    for (;;) {
      const dueAt = performance.now() + timeoutMs;
      const result = await raceTimeout(settled, timeoutMs, () => null);
      if (result) return result.value;
      if (performance.now() - dueAt < PAGE_STALL_MS) {
        throw new KeeperStallError(
          `full-quality recording ${label} timed out after ${timeoutMs}ms`,
        );
      }
    }
  }
}
