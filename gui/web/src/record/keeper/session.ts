import type { RecordSnapshot } from "../types";
import { CaptureGap } from "./captureGap";
import { CaptureWindow } from "./captureWindow";
import { ClipRegionTracker, type KeeperClipRegion } from "./clipRegions";
import {
  KEEPER_WAV_HEADER_BYTES,
  type KeeperFileLimits,
  KeeperFiles,
  KeeperStallError,
  type SegmentWriter,
} from "./keeperFiles";
import {
  encodeKeeperPcm,
  KEEPER_FRAME_BYTES,
  KEEPER_SAMPLE_RATE,
  pcmBytes,
  resampleLinear,
} from "./pcm";
import { RoomStart, type RoomWord } from "./roomStart";
import {
  canWriteKeeper,
  emptyKeeperCursor,
  type KeeperGate,
  type OpenSegment,
  planKeeperSegment,
} from "./segments";
import {
  type ByteSink,
  type KeeperMeta,
  keeperMetaPath,
  keeperWavPath,
  parseKeeperMeta,
  removeBestEffort,
} from "./store";

/**
 * Ceiling for PCM waiting on OPFS: five minutes, 28.8 MB. All that a blocked
 * page missed (a browser prompt left open, a long task) arrives at once and is
 * healthy; a write that truly hangs trips the operation limit long before.
 */
export const KEEPER_MAX_QUEUED_SAMPLES = KEEPER_SAMPLE_RATE * 60 * 5;
/** Most PCM in one write (2.9 MB), so a slow disk gets through it in time. */
const KEEPER_WRITE_SAMPLES = KEEPER_SAMPLE_RATE * 30;
const KEEPER_SEGMENT_SAMPLES = KEEPER_SAMPLE_RATE * 60 * 20;
/** What stays (1 ms) of a file that is wholly off the record: the room counts it already. */
const KEEPER_TRACE_SAMPLES = KEEPER_SAMPLE_RATE / 1000;

function asError(error: unknown): Error {
  return error instanceof Error ? error : new Error(String(error));
}

function samplesMs(samples: number): number {
  return (samples * 1000) / KEEPER_SAMPLE_RATE;
}

/** Clipping in the open segment (segment-relative): a region opened, the open one grew by CLIP_REGION_EMIT_STEP_MS, the cap was hit, or the segment closed. */
export type KeeperClipEvent = {
  takeIndex: number;
  segmentIndex: number;
  joinOffsetMs: number;
  regions: KeeperClipRegion[];
  /** The segment hit MAX_CLIP_REGIONS; later clipping was dropped. */
  truncated: boolean;
};

export type KeeperSessionOptions = KeeperFileLimits & {
  onIncomplete?: (take: number) => void;
  onClipping?: (event: KeeperClipEvent) => void;
  /** A segment's first samples are on disk: `segments` with audio so far this take. */
  onSegmentOpen?: (takeIndex: number, segments: number) => void;
  maxQueuedSamples?: number;
  maxSegmentSamples?: number;
};

export class KeeperSession {
  private cursor = emptyKeeperCursor();
  private writing = false;
  private muted = false;
  private segments: SegmentWriter[] = [];
  private discontinuous?: SegmentWriter;
  private tail: SegmentWriter | null = null;
  private readonly unfinished = new Set<SegmentWriter>();
  private finishing: Promise<void> = Promise.resolve();
  private gap = new CaptureGap();
  private readonly boundary: CaptureWindow;
  private readonly onIncomplete?: (take: number) => void;
  private drainCapture?: (until: number) => Promise<void>;
  private disposing = false;
  private disposed: Promise<void> | null = null;
  private room: { snapshot: RecordSnapshot; heardAt: number } | null = null;
  /** What resampling still owes, so that its rounding never adds up to a gap. */
  private owedSamples = 0;
  /** The queue is full: sound is dropped until half of it is written. */
  private dropping = false;
  /** Segments of the takes before the cursor's. */
  private readonly earlierTakes = new Map<number, number>();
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
  private readonly io: KeeperFiles;

  constructor(
    sink: ByteSink,
    onFailure?: (error: Error) => void,
    options: KeeperSessionOptions = {},
  ) {
    this.onIncomplete = options.onIncomplete;
    this.boundary = new CaptureWindow(
      (pcm, rate, at, muted) => this.accept(pcm, rate, at, muted),
      (take) => {
        this.onIncomplete?.(take);
        if (this.tail?.accepted) this.discontinuous = this.tail;
      },
    );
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
    this.io = new KeeperFiles(sink, options);
  }

  get isWriting(): boolean {
    return this.writing;
  }

  /** A file is open or still being finished. */
  get isUnsaved(): boolean {
    return this.unfinished.size > 0;
  }

  get error(): Error | null {
    return this.failure;
  }

  /** Segments opened for `takeIndex` by this participant, including any reserved before a reload. */
  segmentsOpened(takeIndex: number): number {
    return this.cursor.takeIndex === takeIndex
      ? this.cursor.nextSegmentIndex
      : (this.earlierTakes.get(takeIndex) ?? 0);
  }

  async restoreCursor(
    sessionId: string,
    takeIndex: number,
    participantId: string,
  ): Promise<void> {
    await this.lock(async () => {
      let next = await this.io.bounded(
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
      await this.io.bounded(
        this.sink.read(keeperMetaPath(wavPath)),
        "segment scan",
      ),
    );
    if (meta && (meta.complete || meta.samplesWritten !== 0)) {
      return false;
    }
    const wav = await this.io.bounded(
      Promise.resolve(
        this.sink.readBlob
          ? this.sink.readBlob(wavPath)
          : this.sink.read(wavPath),
      ),
      "segment scan",
    );
    const size = wav instanceof Blob ? wav.size : (wav?.byteLength ?? 0);
    if (size > KEEPER_WAV_HEADER_BYTES) {
      return false;
    }
    if (!(await removeBestEffort(this.sink, wavPath))) {
      return false;
    }
    await removeBestEffort(this.sink, keeperMetaPath(wavPath));
    return true;
  }

  /**
   * Settles once the gate is in effect, and when it leaves nothing recording,
   * once every file is finished that does not wait for word from the room. The
   * next gate need not wait for that.
   */
  async apply(
    gate: KeeperGate & { sessionId: string; participantId: string },
    at = this.room?.heardAt ?? -Infinity,
  ): Promise<void> {
    return this.transition(gate, at);
  }

  private async transition(
    gate: KeeperGate & { sessionId: string; participantId: string },
    at: number,
  ) {
    if (this.disposing) return;
    const activate = this.boundary.transition(gate, at);
    const drain = this.drainCapture;
    this.lastGate = gate;
    let finishes: Promise<void>[] = [];
    await this.lock(async () => {
      if (activate && this.writing) await drain?.(at);
      try {
        await this.applyLocked(gate);
      } finally {
        activate?.();
      }
      if (this.writing) return;
      finishes = [...this.unfinished]
        .filter((s) => !s.start)
        .map((s) => s.done);
    });
    await Promise.all(finishes);
  }

  /**
   * A snapshot of the room as the page received it, before the gate it brings: it tells
   * where the files belong and where a pause cuts them, and lets the ones that waited
   * for it finish.
   */
  hear(snapshot: RecordSnapshot, heardAt: number): void {
    if (this.room?.snapshot === snapshot) return;
    this.room = { snapshot, heardAt };
    for (const segment of this.unfinished) {
      if (!segment.start) continue;
      const word = this.wordOn(segment);
      if (word) {
        const soundMs = samplesMs(segment.accepted);
        segment.start.hear(word, soundMs);
        this.placeAtStart(segment);
        this.savePlace(segment);
        // The next chunk starts a file in the right place.
        if (segment === this.tail && segment.start.isLate(soundMs)) {
          segment.ended = true;
        }
      } else segment.start = null;
      this.fixPlace(segment);
    }
    this.startDrain();
  }

  private wordOn({ sessionId, open }: SegmentWriter): RoomWord | null {
    if (this.room?.snapshot.session_id !== sessionId) return null;
    const { snapshot, heardAt } = this.room;
    const take = snapshot.takes?.find((t) => t.take_index === open.takeIndex);
    return take && snapshot.server_time_ns
      ? { take, roomMs: snapshot.server_time_ns / 1e6, heardAt }
      : null;
  }

  /** `capturedAt` is the wall clock in the audio thread, however late the page hands it over. */
  push(pcm: Float32Array, sourceRate: number, capturedAt?: number): void {
    if (capturedAt === undefined)
      this.accept(pcm, sourceRate, capturedAt, this.muted);
    else this.boundary.push(pcm, sourceRate, capturedAt);
  }

  captureGap(from?: number, until?: number) {
    this.boundary.gap(from, until);
  }

  attachDrain(drain?: (until: number) => Promise<void>) {
    this.drainCapture = drain;
  }

  releaseInput(stop: () => void, until: number) {
    if (this.disposed) void this.disposed.then(stop, stop);
    else {
      const gate = this.lastGate;
      const closed =
        gate && this.transition({ ...gate, streamAvailable: false }, until);
      this.drainCapture = undefined;
      if (gate && canWriteKeeper(gate)) this.onIncomplete?.(gate.takeIndex);
      if (closed) void closed.then(stop, stop);
      else stop();
    }
  }

  private accept(
    pcm: Float32Array,
    sourceRate: number,
    capturedAt: number | undefined,
    muted: boolean,
  ) {
    if (!this.writing || !this.tail) return;
    this.owedSamples += (pcm.length * KEEPER_SAMPLE_RATE) / sourceRate;
    const samples = Math.round(this.owedSamples);
    this.owedSamples -= samples;
    if (!this.hasRoom(this.tail, samples)) return;
    const resampled = resampleLinear(
      pcm,
      sourceRate,
      KEEPER_SAMPLE_RATE,
      samples,
    );
    if (capturedAt !== undefined) {
      this.placeChunk(this.tail, capturedAt, resampled.length);
    }
    let at = 0;
    while (at < resampled.length) {
      const previous = this.tail;
      const segment = previous.ended ? this.continueAfter(previous) : previous;
      const count = Math.min(
        resampled.length - at,
        this.maxSegmentSamples - segment.accepted,
      );
      const { pcm: int16, hot } = encodeKeeperPcm(
        resampled.subarray(at, at + count),
        KEEPER_SAMPLE_RATE,
        { muted },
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
      segment.ended = segment.accepted === this.maxSegmentSamples;
      segment.pending.push(int16);
      segment.pendingSamples += count;
      this.pendingSamples += count;
      at += count;
    }
    this.startDrain();
  }

  /** A full queue ends the file. What comes then is dropped until there is room for a new one. */
  private hasRoom(tail: SegmentWriter, samples: number): boolean {
    const queued = this.pendingSamples + this.inFlightSamples;
    const limit = this.maxQueuedSamples;
    if (this.dropping ? queued <= limit / 2 : queued + samples <= limit) {
      this.dropping = false;
      return true;
    }
    if (this.dropping) return false;
    this.dropping = true;
    tail.ended = tail.accepted > 0;
    this.startDrain();
    this.onFailure?.(
      new KeeperStallError(
        `full-quality recording backlog exceeded ${limit} samples`,
      ),
    );
    return false;
  }

  /** Notes where a file starts, and ends it at a gap to start one where the sound came back. */
  private placeChunk(
    tail: SegmentWriter,
    capturedAt: number,
    samples: number,
  ): void {
    const chunkMs = samplesMs(samples);
    if (tail.accepted === 0) {
      this.startAt(tail, capturedAt, chunkMs, false);
      return;
    }
    const cutShort = tail.ended && tail.accepted < this.maxSegmentSamples;
    if (
      this.gap.before(capturedAt, chunkMs) ||
      cutShort ||
      this.discontinuous === tail
    ) {
      if (this.discontinuous !== tail) this.onIncomplete?.(tail.open.takeIndex);
      this.discontinuous = undefined;
      tail.ended = true;
      this.startAt(this.continueAfter(tail), capturedAt, chunkMs, true);
      return;
    }
    const soundMs = samplesMs(tail.accepted);
    const backMs = tail.start?.follow(capturedAt, soundMs);
    if (!backMs) return;
    for (const { start, accepted } of this.unfinished) {
      if (start === tail.start) continue;
      start?.follow(capturedAt - soundMs, samplesMs(accepted), backMs);
    }
  }

  private startAt(
    segment: SegmentWriter,
    capturedAt: number,
    chunkMs: number,
    afterGap: boolean,
  ): void {
    const word = this.wordOn(segment);
    segment.start = word && new RoomStart(capturedAt, word, afterGap);
    this.placeAtStart(segment);
    this.gap = new CaptureGap();
    this.gap.before(capturedAt, chunkMs);
  }

  private placeAtStart(segment: SegmentWriter): void {
    if (!segment.start) return;
    const { joinOffsetMs } = segment.start;
    segment.open = { ...segment.open, joinOffsetMs };
  }

  /** The next file, which starts where this one ended. */
  private continueAfter(previous: SegmentWriter): SegmentWriter {
    const { open, sessionId, participantId, accepted } = previous;
    const next: OpenSegment = {
      takeIndex: open.takeIndex,
      segmentIndex: open.segmentIndex + 1,
      joinOffsetMs: open.joinOffsetMs + samplesMs(accepted),
    };
    this.cursor = {
      ...this.cursor,
      open: next,
      nextSegmentIndex: next.segmentIndex + 1,
    };
    const segment = this.addSegment(next, sessionId, participantId);
    segment.start = previous.start?.after(samplesMs(accepted)) ?? null;
    this.placeAtStart(segment);
    return segment;
  }

  /**
   * Fixes the place of an ended file once no word from the room can better it, and cuts
   * what a pause or Stop left off the record.
   */
  private fixPlace(segment: SegmentWriter, last = false): void {
    const { start, accepted } = segment;
    if (!segment.ended) return;
    if (start) {
      const soundMs = samplesMs(accepted);
      if (!last && !start.settled(soundMs)) return;
      const kept = Math.round(
        (start.onRecordMs(soundMs) * KEEPER_SAMPLE_RATE) / 1000,
      );
      if (kept < accepted) {
        segment.keep = Math.min(accepted, Math.max(KEEPER_TRACE_SAMPLES, kept));
      }
      segment.start = null;
    }
    if (segment.drained) this.finish(segment);
  }

  private addSegment(
    open: OpenSegment,
    sessionId: string,
    participantId: string,
  ): SegmentWriter {
    let settle = () => {};
    const done = new Promise<void>((resolve) => {
      settle = resolve;
    });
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
    this.segments.push(segment);
    this.unfinished.add(segment);
    this.tail = segment;
    return segment;
  }

  async flush(): Promise<void> {
    await this.drain;
  }

  dispose(until = Date.now()): Promise<void> {
    if (this.disposed) return this.disposed;
    this.disposing = true;
    const finishInput =
      this.lastGate &&
      this.boundary.transition(
        { ...this.lastGate, streamAvailable: false },
        until,
      );
    this.disposed = this.lock(async () => {
      if (this.writing) await this.drainCapture?.(until);
      finishInput?.();
      this.drainCapture = undefined;
      this.writing = false;
      try {
        this.endTail();
        for (const segment of this.unfinished) {
          if (segment.start) this.fixPlace(segment, true);
        }
        await this.finishAll();
      } finally {
        // Keep the reserved index, so a reused session never reopens a written path.
        this.cursor = { ...this.cursor, open: null };
      }
    }).finally(() => {
      this.disposed = null;
      this.disposing = false;
    });
    return this.disposed;
  }

  async retry(): Promise<void> {
    await this.lock(async () => {
      if (!this.failure || this.lastGate?.roomState !== "recording") {
        return;
      }
      await this.finishAll();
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

  private startDrain(): void {
    if (this.draining) return;
    this.draining = true;
    this.drain = this.drainPending(this.epoch);
  }

  private async drainPending(epoch: number): Promise<void> {
    try {
      while (epoch === this.epoch) {
        const segment = this.segments[0];
        if (!segment) return;
        if (segment.pendingSamples === 0) {
          if (!segment.ended) return;
          this.segments.shift();
          segment.drained = true;
          this.fixPlace(segment);
          continue;
        }
        if (!segment.stream) await this.openWriter(segment, epoch);
        if (epoch !== this.epoch || !segment.stream) return;
        this.savePlace(segment);
        let taken = 0;
        let count = 0;
        for (const chunk of segment.pending) {
          if (count >= KEEPER_WRITE_SAMPLES) break;
          count += chunk.length;
          taken += 1;
        }
        const chunks = segment.pending.splice(0, taken);
        segment.pendingSamples -= count;
        this.pendingSamples -= count;
        this.inFlightSamples = count;
        const offset =
          KEEPER_WAV_HEADER_BYTES + segment.samples * KEEPER_FRAME_BYTES;
        await this.io.bounded(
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
      }
    } catch (error) {
      if (epoch === this.epoch) this.fail(error);
    } finally {
      if (epoch === this.epoch) this.draining = false;
    }
  }

  /** One file at a time, behind whatever is recorded meanwhile. */
  private finish(segment: SegmentWriter): void {
    const fail = (error: unknown) => this.failFile(segment, error);
    const run = async () => {
      try {
        const result = await this.io.finalize(
          segment,
          () => this.emitClipping(segment),
          fail,
        );
        if (result === "empty") this.giveBack(segment.open);
        else if (result) {
          this.files.push(result);
          this.emitClipping(segment);
        }
      } catch (error) {
        fail(error);
      }
      this.unfinished.delete(segment);
      segment.settle();
    };
    // Nothing to hash: an empty file gives its index back without a wait.
    const finished = segment.accepted === 0 ? run() : this.finishing.then(run);
    this.finishing = Promise.all([this.finishing, finished]).then(
      () => undefined,
    );
  }

  private async openWriter(
    segment: SegmentWriter,
    epoch: number,
  ): Promise<void> {
    segment.openTried = true;
    segment.stream = await this.io.open(segment.wavPath, (error) =>
      this.fail(error),
    );
    if (epoch !== this.epoch) {
      // Another file failed the recording meanwhile.
      this.finish(segment);
      return;
    }
    this.savePlace(segment);
  }

  /** Keeps the place on disk right, for a tab that dies. */
  private savePlace(segment: SegmentWriter): void {
    const { joinOffsetMs } = segment.open;
    if (
      !segment.stream ||
      segment.pendingMetaFailed ||
      segment.metaJoinOffsetMs === joinOffsetMs
    ) {
      return;
    }
    segment.metaJoinOffsetMs = joinOffsetMs;
    segment.pendingMeta = this.writePendingMeta(segment);
  }

  private async writePendingMeta(segment: SegmentWriter): Promise<void> {
    try {
      await segment.pendingMeta;
      await this.io.writeMeta(segment, 0, false);
    } catch (error) {
      segment.pendingMetaFailed = true;
      this.failFile(segment, error);
    }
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
      this.endTail();
      this.cursor = { ...this.cursor, open: null };
    }
    if (plan.close || plan.open) {
      // An empty file gives its index back, which the next one needs.
      const empty = [...this.unfinished].filter((s) => s.accepted === 0);
      await Promise.all(empty.map((s) => s.done));
      if (this.failure) {
        return;
      }
      plan = planKeeperSegment(gate, this.cursor);
    }
    // Reserve the segment before opening the writable. If opening or writing
    // the header fails, retry must advance past this segment rather than
    // reusing its path. Metadata that lands late relies on this.
    if (plan.cursor.takeIndex !== this.cursor.takeIndex) {
      this.earlierTakes.set(
        this.cursor.takeIndex,
        this.cursor.nextSegmentIndex,
      );
    }
    this.cursor = plan.cursor;
    this.muted = plan.muted;
    if (plan.open) {
      const segment = this.addSegment(
        plan.open,
        gate.sessionId,
        gate.participantId,
      );
      await this.openWriter(segment, this.epoch);
    }
    this.writing = plan.write && !this.failure;
  }

  /** The open file takes no more PCM. */
  private endTail(): void {
    const { tail } = this;
    this.tail = null;
    if (!tail || tail.ended) return;
    tail.ended = true;
    this.fixPlace(tail);
    this.startDrain();
  }

  private async finishAll(): Promise<void> {
    await this.drain;
    // A failure on the way closed the rest in a drain of its own.
    await this.drain;
    await this.finishing;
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

  /** Forget a segment that has no file to finish. */
  private drop(segment: SegmentWriter): void {
    this.segments = this.segments.filter((other) => other !== segment);
    this.unfinished.delete(segment);
    segment.settle();
  }

  /** The server owes contiguous indices: the last one goes back if it left no file. */
  private giveBack({ takeIndex, segmentIndex }: OpenSegment): void {
    if (
      this.cursor.takeIndex === takeIndex &&
      this.cursor.nextSegmentIndex === segmentIndex + 1
    ) {
      this.cursor = { ...this.cursor, nextSegmentIndex: segmentIndex };
    }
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

  /** A file behind the one that records now can fail without stopping that. */
  private failFile(segment: SegmentWriter, error: unknown): void {
    if (this.tail && this.tail !== segment) this.onFailure?.(asError(error));
    else this.fail(error);
  }

  private fail(error: unknown): void {
    if (this.failure) {
      return;
    }
    this.failure = asError(error);
    this.writing = false;
    this.cursor = { ...this.cursor, open: null };
    this.resetQueue();
    for (const segment of [...this.segments].reverse()) {
      segment.ended = true;
      if (segment.samples !== segment.accepted) segment.start = null;
      if (!segment.openTried) {
        this.drop(segment);
        this.giveBack(segment.open);
      }
    }
    // Close what is open, behind a write still in flight. A file that lost
    // samples stays incomplete, to be recovered.
    this.tail = null;
    this.draining = true;
    const { epoch } = this;
    this.drain = this.drain.then(() => this.drainPending(epoch));
    this.onFailure?.(this.failure);
  }
}
