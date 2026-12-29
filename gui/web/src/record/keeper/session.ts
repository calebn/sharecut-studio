import { pcmWavHeader } from "../../audio/wavHeader";
import { raceTimeout } from "../../utils/raceTimeout";
import { ClipRegionTracker, type KeeperClipRegion } from "./clipRegions";
import { keeperFileFingerprint } from "./fingerprint";
import {
  encodeKeeperPcm,
  KEEPER_SAMPLE_RATE,
  pcmBytes,
  resampleLinear,
} from "./pcm";
import {
  emptyKeeperCursor,
  type KeeperGate,
  type OpenSegment,
  type PauseCutoff,
  pauseCutoffSamples,
  planKeeperSegment,
  reanchorJoinOffset,
} from "./segments";
import {
  type ByteSink,
  type ByteStream,
  type KeeperMeta,
  keeperMetaPath,
  keeperWavPath,
  parseKeeperMeta,
  removeBestEffort,
  truncateKeeperWav,
  writeKeeperMeta,
} from "./store";

/**
 * Ceiling for PCM waiting on OPFS. It sits well above the per-operation limit,
 * so a burst delivered after a main-thread stall (background tab, GC, long
 * task) does not fail capture while OPFS itself is healthy; a write that truly
 * hangs trips the operation limit first.
 */
export const KEEPER_MAX_QUEUED_SAMPLES = KEEPER_SAMPLE_RATE * 15;
export const KEEPER_OPERATION_TIMEOUT_MS = 5_000;
/**
 * Conservative OPFS commit throughput. The in-place sync-access writer closes
 * in constant time, but the `createWritable()` fallback still commits a swap
 * file on close, so the close deadline keeps growing with segment size instead
 * of failing a long, healthy segment.
 */
export const KEEPER_CLOSE_BYTES_PER_MS = 10_000;
/** Guest-facing reason; the technical detail is kept on `Error.cause`. */
export const KEEPER_STALL_MESSAGE = "this device's storage couldn't keep up.";

const WAV_HEADER_BYTES = 44;
const BYTES_PER_SAMPLE = 2;
const KEEPER_SEGMENT_SAMPLES = KEEPER_SAMPLE_RATE * 60 * 20;

type SegmentWriter = {
  open: OpenSegment;
  readonly sessionId: string;
  readonly participantId: string;
  readonly wavPath: string;
  readonly clipping: ClipRegionTracker;
  accepted: number;
  samples: number;
  pending: Int16Array[];
  pendingSamples: number;
  stream: ByteStream | null;
  pendingMeta: Promise<void> | null;
  pendingMetaFailed: boolean;
  metaJoinOffsetMs: number | null;
};

/** Clipping in the open segment (segment-relative): a region opened, the open one grew by CLIP_REGION_EMIT_STEP_MS, the cap was hit, or the segment closed. */
export type KeeperClipEvent = {
  takeIndex: number;
  segmentIndex: number;
  joinOffsetMs: number;
  regions: KeeperClipRegion[];
  /** The segment hit MAX_CLIP_REGIONS; later clipping was dropped. */
  truncated: boolean;
};

export type KeeperSessionOptions = {
  onClipping?: (event: KeeperClipEvent) => void;
  /** A segment's first samples are on disk: `segments` with audio so far this take. */
  onSegmentOpen?: (takeIndex: number, segments: number) => void;
  maxQueuedSamples?: number;
  maxSegmentSamples?: number;
  operationTimeoutMs?: number;
  closeBytesPerMs?: number;
};

/** OPFS was too slow or stalled; `cause` carries the technical detail. */
export class KeeperStallError extends Error {
  constructor(detail: string) {
    super(KEEPER_STALL_MESSAGE, { cause: new Error(detail) });
    this.name = "KeeperStallError";
  }
}

export class KeeperSession {
  private cursor = emptyKeeperCursor();
  private writing = false;
  private muted = false;
  private segments: SegmentWriter[] = [];
  private tail: SegmentWriter | null = null;
  private sealed: Promise<void> | null = null;
  private pendingSamples = 0;
  private inFlightSamples = 0;
  private draining = false;
  private drain: Promise<void> = Promise.resolve();
  private epoch = 0;
  private failure: Error | null = null;
  private lastGate:
    | (KeeperGate & {
        sessionId: string;
        participantId: string;
      })
    | null = null;
  private readonly onFailure?: (error: Error) => void;
  private mutex: Promise<void> = Promise.resolve();
  private readonly onClipping?: (event: KeeperClipEvent) => void;
  private readonly onSegmentOpen?: (
    takeIndex: number,
    segments: number,
  ) => void;
  readonly files: KeeperMeta[] = [];
  private readonly sink: ByteSink;
  private readonly maxQueuedSamples: number;
  private readonly maxSegmentSamples: number;
  private readonly operationTimeoutMs: number;
  private readonly closeBytesPerMs: number;

  constructor(
    sink: ByteSink,
    onFailure?: (error: Error) => void,
    options: KeeperSessionOptions = {},
  ) {
    this.sink = sink;
    this.onFailure = onFailure;
    this.onClipping = options.onClipping;
    this.onSegmentOpen = options.onSegmentOpen;
    this.maxQueuedSamples =
      options.maxQueuedSamples ?? KEEPER_MAX_QUEUED_SAMPLES;
    this.maxSegmentSamples =
      options.maxSegmentSamples ?? KEEPER_SEGMENT_SAMPLES;
    if (
      !Number.isSafeInteger(this.maxSegmentSamples) ||
      this.maxSegmentSamples <= 0 ||
      this.maxSegmentSamples % (KEEPER_SAMPLE_RATE / 1000) !== 0 ||
      this.maxSegmentSamples > KEEPER_SEGMENT_SAMPLES
    ) {
      throw new RangeError("Invalid keeper segment sample limit");
    }
    this.operationTimeoutMs =
      options.operationTimeoutMs ?? KEEPER_OPERATION_TIMEOUT_MS;
    this.closeBytesPerMs = options.closeBytesPerMs ?? KEEPER_CLOSE_BYTES_PER_MS;
  }

  get isWriting(): boolean {
    return this.writing;
  }

  get error(): Error | null {
    return this.failure;
  }

  /** Segments opened for `takeIndex` by this participant, including any reserved before a reload. */
  segmentsOpened(takeIndex: number): number {
    return this.cursor.takeIndex === takeIndex
      ? this.cursor.nextSegmentIndex
      : 0;
  }

  async restoreCursor(
    sessionId: string,
    takeIndex: number,
    participantId: string,
  ): Promise<void> {
    await this.lock(async () => {
      let next = await this.bounded(
        this.sink.nextSegmentIndex(sessionId, takeIndex, participantId),
        "segment scan",
      );
      if (
        next > 0 &&
        (await this.dropEmptyPending(
          sessionId,
          takeIndex,
          participantId,
          next - 1,
        ))
      ) {
        next -= 1;
      }
      this.cursor = {
        takeIndex,
        nextSegmentIndex: next,
        open: null,
      };
    });
  }

  /** A tab that died within ms of opening leaves a header-only WAV (with or without its pending meta) that was never reported. */
  private async dropEmptyPending(
    sessionId: string,
    takeIndex: number,
    participantId: string,
    segmentIndex: number,
  ): Promise<boolean> {
    const wavPath = keeperWavPath({
      sessionId,
      takeIndex,
      participantId,
      segmentIndex,
    });
    const meta = parseKeeperMeta(
      await this.bounded(
        this.sink.read(keeperMetaPath(wavPath)),
        "segment scan",
      ),
    );
    if (meta && (meta.complete || meta.samplesWritten !== 0)) {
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
    if (size > WAV_HEADER_BYTES) {
      return false;
    }
    if (!(await removeBestEffort(this.sink, wavPath))) {
      return false;
    }
    await removeBestEffort(this.sink, keeperMetaPath(wavPath));
    return true;
  }

  async apply(
    gate: KeeperGate & { sessionId: string; participantId: string },
  ): Promise<void> {
    this.lastGate = gate;
    await this.lock(() => this.applyLocked(gate));
  }

  push(pcm: Float32Array, sourceRate: number, recordingMs?: number): void {
    if (!this.writing || !this.tail) return;
    if (this.tail.accepted === 0 && recordingMs !== undefined) {
      const nextOpen = reanchorJoinOffset(this.tail.open, recordingMs);
      if (nextOpen !== this.tail.open) {
        this.tail.open = nextOpen;
        if (
          this.cursor.open &&
          this.cursor.open.takeIndex === nextOpen.takeIndex &&
          this.cursor.open.segmentIndex === nextOpen.segmentIndex
        ) {
          this.cursor = { ...this.cursor, open: nextOpen };
        }
      }
    }
    const resampled = resampleLinear(pcm, sourceRate, KEEPER_SAMPLE_RATE);
    if (
      this.pendingSamples + this.inFlightSamples + resampled.length >
      this.maxQueuedSamples
    ) {
      this.fail(
        new KeeperStallError(
          `full-quality recording backlog exceeded ${this.maxQueuedSamples} samples`,
        ),
      );
      return;
    }
    let at = 0;
    while (at < resampled.length) {
      const previous = this.tail;
      if (!previous) return;
      let segment = previous;
      if (previous.accepted === this.maxSegmentSamples) {
        const open: OpenSegment = {
          takeIndex: previous.open.takeIndex,
          segmentIndex: previous.open.segmentIndex + 1,
          joinOffsetMs:
            previous.open.joinOffsetMs +
            (this.maxSegmentSamples * 1000) / KEEPER_SAMPLE_RATE,
        };
        segment = this.addSegment(
          open,
          previous.sessionId,
          previous.participantId,
        );
      }
      const count = Math.min(
        resampled.length - at,
        this.maxSegmentSamples - segment.accepted,
      );
      const { pcm: int16, hot } = encodeKeeperPcm(
        resampled.subarray(at, at + count),
        KEEPER_SAMPLE_RATE,
        { muted: this.muted },
      );
      if (
        hot &&
        segment.clipping.observe(
          segment.accepted + hot.first,
          segment.accepted + hot.last,
        )
      ) {
        this.emitClipping(segment);
      }
      segment.accepted += count;
      segment.pending.push(int16);
      segment.pendingSamples += count;
      this.pendingSamples += count;
      at += count;
    }
    if (!this.draining && this.pendingSamples > 0) {
      this.draining = true;
      this.drain = this.drainPending(this.epoch);
    }
  }

  private addSegment(
    open: OpenSegment,
    sessionId: string,
    participantId: string,
  ): SegmentWriter {
    const segment: SegmentWriter = {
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
      stream: null,
      pendingMeta: null,
      pendingMetaFailed: false,
      metaJoinOffsetMs: null,
    };
    this.segments.push(segment);
    this.tail = segment;
    return segment;
  }

  async flush(): Promise<void> {
    await this.drain;
  }

  async dispose(): Promise<void> {
    await this.lock(async () => {
      this.writing = false;
      try {
        await this.finalizeOpen();
      } finally {
        // Release the open segment even when finalize fails, but keep the
        // reserved index so a reused session never reopens a written path.
        this.cursor = { ...this.cursor, open: null };
      }
    });
  }

  async retry(): Promise<void> {
    await this.lock(async () => {
      if (!this.failure || this.lastGate?.roomState !== "recording") {
        return;
      }
      await this.finalizeOpen();
      this.failure = null;
      if (this.lastGate) {
        await this.applyLocked(this.lastGate);
      }
    });
  }

  private async lock(fn: () => Promise<void>): Promise<void> {
    const run = this.mutex.then(fn, fn);
    this.mutex = run.then(
      () => undefined,
      () => undefined,
    );
    await run;
  }

  private async drainPending(epoch: number): Promise<void> {
    try {
      while (epoch === this.epoch) {
        const segment = this.segments[0];
        if (!segment || segment.pendingSamples === 0) return;
        if (!segment.stream) {
          const open = segment.open;
          this.cursor = {
            ...this.cursor,
            open,
            nextSegmentIndex: open.segmentIndex + 1,
          };
          await this.openWriter(segment, epoch);
        }
        if (epoch !== this.epoch || !segment.stream) return;
        if (
          segment.metaJoinOffsetMs !== segment.open.joinOffsetMs &&
          !segment.pendingMetaFailed
        ) {
          segment.metaJoinOffsetMs = segment.open.joinOffsetMs;
          const previousMeta = segment.pendingMeta ?? Promise.resolve();
          segment.pendingMeta = previousMeta
            .then(() => this.writeMeta(segment, 0, false))
            .catch((error: unknown) => {
              segment.pendingMetaFailed = true;
              this.fail(error);
            });
        }
        const chunks = segment.pending;
        const count = segment.pendingSamples;
        segment.pending = [];
        segment.pendingSamples = 0;
        this.pendingSamples -= count;
        this.inFlightSamples = count;
        const offset = WAV_HEADER_BYTES + segment.samples * BYTES_PER_SAMPLE;
        await this.bounded(
          segment.stream.write(pcmBytes(chunks, count), offset),
          "write",
        );
        if (epoch !== this.epoch) return;
        const first = segment.samples === 0;
        segment.samples += count;
        this.inFlightSamples = 0;
        if (first) {
          this.onSegmentOpen?.(
            segment.open.takeIndex,
            segment.open.segmentIndex + 1,
          );
        }
        if (segment.samples === this.maxSegmentSamples) {
          if (this.sealed) await this.sealed;
          if (epoch !== this.epoch) return;
          this.segments.shift();
          this.sealed = this.finalizeWriter(segment, true).catch(
            (error: unknown) => this.fail(error),
          );
        }
      }
    } catch (error) {
      if (epoch === this.epoch) this.fail(error);
    } finally {
      if (epoch === this.epoch) this.draining = false;
    }
  }

  private async openWriter(
    segment: SegmentWriter,
    epoch: number,
  ): Promise<void> {
    let opened: Promise<ByteStream> | null = null;
    try {
      opened = this.sink.open(segment.wavPath);
      segment.stream = await this.bounded(opened, "open");
      if (epoch !== this.epoch) return;
      await this.bounded(
        segment.stream.write(pcmWavHeader(0, KEEPER_SAMPLE_RATE, 1), 0),
        "header write",
      );
    } catch (error) {
      this.fail(error);
      if (segment.stream) {
        await this.closeBounded(segment.stream, 0);
        segment.stream = null;
      } else if (opened) {
        void opened.then(
          (late) => this.closeBounded(late, 0),
          () => undefined,
        );
      }
      throw error;
    }
    if (epoch !== this.epoch) return;
    segment.metaJoinOffsetMs = segment.open.joinOffsetMs;
    segment.pendingMeta = this.writeMeta(segment, 0, false).catch(
      (error: unknown) => {
        segment.pendingMetaFailed = true;
        this.fail(error);
      },
    );
  }

  private async applyLocked(
    gate: KeeperGate & { sessionId: string; participantId: string },
  ): Promise<void> {
    if (this.failure) {
      this.writing = false;
      return;
    }
    let plan = planKeeperSegment(gate, this.cursor);
    this.writing = false;
    if (plan.close) {
      const pauseCutoff =
        gate.roomState === "paused" && gate.pauseCutoffMs !== undefined
          ? { takeIndex: gate.takeIndex, cutoffMs: gate.pauseCutoffMs }
          : undefined;
      await this.finalizeOpen(pauseCutoff);
      if (this.failure) {
        return;
      }
      this.cursor = { ...this.cursor, open: null };
      plan = planKeeperSegment(gate, this.cursor);
    }
    // Reserve the segment before opening the writable. If opening or writing
    // the header fails, retry must advance past this segment rather than
    // reusing its path. finalizeOpen's late-metadata handling relies on this.
    this.cursor = plan.cursor;
    this.muted = plan.muted;
    if (plan.open) {
      const segment = this.addSegment(
        plan.open,
        gate.sessionId,
        gate.participantId,
      );
      try {
        await this.openWriter(segment, this.epoch);
      } catch (error) {
        this.clearOpenSegment();
        throw error;
      }
    }
    this.writing = plan.write && !this.failure;
  }

  private async finalizeOpen(pauseCutoff?: PauseCutoff): Promise<void> {
    await this.flush();
    await this.sealed;
    this.sealed = null;
    const segment = this.segments[0];
    try {
      if (segment?.stream) {
        await this.finalizeWriter(segment, false, pauseCutoff);
      }
    } finally {
      this.clearOpenSegment();
    }
  }

  private async finalizeWriter(
    segment: SegmentWriter,
    full = false,
    pauseCutoff?: PauseCutoff,
  ): Promise<void> {
    const { open, stream, wavPath, samples: samplesWritten } = segment;
    if (!stream) return;
    await segment.pendingMeta;
    segment.pendingMeta = null;
    if (segment.pendingMetaFailed || (!full && this.failure)) {
      await this.closeBounded(stream, samplesWritten);
      return;
    }
    const keptSamples = full
      ? samplesWritten
      : pauseCutoffSamples(
          open,
          samplesWritten,
          KEEPER_SAMPLE_RATE,
          pauseCutoff,
        );
    if (keptSamples === 0) {
      if (segment.clipping.truncateToSamples(0)) {
        this.emitClipping(segment);
      }
      await this.discardEmpty(open, stream, wavPath, samplesWritten);
      return;
    }
    const header = pcmWavHeader(
      keptSamples * BYTES_PER_SAMPLE,
      KEEPER_SAMPLE_RATE,
      1,
    );
    if (keptSamples === samplesWritten) {
      try {
        await this.bounded(stream.write(header, 0), "final header write");
      } catch (error) {
        this.fail(error);
        await this.closeBounded(stream, samplesWritten);
        return;
      }
      if (!(await this.closeStreamOrAbort(stream, samplesWritten))) return;
    } else {
      if (!(await this.closeStreamOrAbort(stream, samplesWritten))) return;
      try {
        await truncateKeeperWav(
          this.sink,
          wavPath,
          header,
          WAV_HEADER_BYTES + keptSamples * BYTES_PER_SAMPLE,
          (op, label, timeoutMs) => this.bounded(op, label, timeoutMs),
          this.hashTimeoutMs(samplesWritten),
          this.closeTimeoutMs(keptSamples),
        );
      } catch (error) {
        this.fail(error);
        return;
      }
      segment.samples = keptSamples;
      if (segment.clipping.truncateToSamples(keptSamples)) {
        this.emitClipping(segment);
      }
    }
    try {
      const fingerprint = await this.bounded(
        keeperFileFingerprint(this.sink, wavPath),
        "final WAV hash",
        this.hashTimeoutMs(keptSamples),
      );
      if (
        !fingerprint ||
        fingerprint.byteLength !==
          WAV_HEADER_BYTES + keptSamples * BYTES_PER_SAMPLE
      ) {
        throw new Error(
          "The finalized full-quality recording changed before its details were saved.",
        );
      }
      await this.writeMeta(segment, keptSamples, true, fingerprint);
    } catch (error) {
      this.fail(error);
      throw error;
    }
  }

  private async closeStreamOrAbort(
    stream: ByteStream,
    samples: number,
  ): Promise<boolean> {
    try {
      await this.bounded(stream.close(), "close", this.closeTimeoutMs(samples));
      return true;
    } catch (error) {
      this.fail(error);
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
    open: OpenSegment,
    stream: ByteStream,
    wavPath: string,
    samplesWritten = 0,
  ): Promise<void> {
    if (!(await this.closeStreamOrAbort(stream, samplesWritten))) return;
    // The WAV goes first: the index scan counts WAVs, so a failed removal must
    // leave the meta that lets a reload recognise and drop the empty pair.
    if (
      (await removeBestEffort(this.sink, wavPath)) &&
      (await removeBestEffort(this.sink, keeperMetaPath(wavPath)))
    ) {
      this.cursor = { ...this.cursor, nextSegmentIndex: open.segmentIndex };
    }
  }

  private async writeMeta(
    segment: SegmentWriter,
    samplesWritten: number,
    complete: boolean,
    fingerprint?: Pick<KeeperMeta, "fileSha256" | "byteLength">,
  ): Promise<void> {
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
      writeKeeperMeta(this.sink, wavPath, meta),
      complete ? "metadata write" : "pending metadata write",
    );
    if (complete) {
      this.files.push(meta);
      this.emitClipping(segment);
    }
  }

  private emitClipping({ open, clipping }: SegmentWriter): void {
    if (!this.onClipping) return;
    this.onClipping({
      takeIndex: open.takeIndex,
      segmentIndex: open.segmentIndex,
      joinOffsetMs: open.joinOffsetMs,
      regions: clipping.regionsMs(),
      truncated: clipping.truncated,
    });
  }

  /** Release a failed writable, waiting no longer than its close deadline. */
  private async closeBounded(
    stream: ByteStream,
    samples: number,
  ): Promise<void> {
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
      Math.ceil((samples * BYTES_PER_SAMPLE) / this.closeBytesPerMs)
    );
  }

  /** Hashing streams the closed file and gets time proportional to its size. */
  private hashTimeoutMs(samples: number): number {
    return (
      Math.max(1_000, this.operationTimeoutMs) +
      Math.ceil((samples * BYTES_PER_SAMPLE) / this.closeBytesPerMs)
    );
  }

  /**
   * Race an OPFS operation against a wall-clock limit. The operation itself is
   * not cancelled; callers rely on `epoch` to ignore its late completion.
   */
  private async bounded<T>(
    operation: Promise<T>,
    label: string,
    timeoutMs = this.operationTimeoutMs,
  ): Promise<T> {
    return raceTimeout(operation, timeoutMs, () => {
      throw new KeeperStallError(
        `full-quality recording ${label} timed out after ${timeoutMs}ms`,
      );
    });
  }

  private clearOpenSegment(): void {
    this.resetQueue();
    this.segments = [];
    this.tail = null;
  }

  private resetQueue(): void {
    this.epoch += 1;
    for (const segment of this.segments) {
      segment.pending = [];
      segment.pendingSamples = 0;
    }
    this.pendingSamples = 0;
    this.inFlightSamples = 0;
    this.draining = false;
  }

  private fail(error: unknown): void {
    if (this.failure) {
      return;
    }
    this.failure = error instanceof Error ? error : new Error(String(error));
    this.writing = false;
    this.cursor = { ...this.cursor, open: null };
    this.resetQueue();
    this.onFailure?.(this.failure);
  }
}
