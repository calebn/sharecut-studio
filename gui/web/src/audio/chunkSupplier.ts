import { ApiError } from "../utils/apiError";
import type { SegmentSource, SegmentTable } from "./proxyLayout";
import type { ImmutableChunkRef } from "./proxyMath";
import type {
  EvictedMsg,
  NeedMsg,
  StarvedMsg,
} from "./transport/transportProtocol";
import { resampleSpan } from "./varispeed";

export interface DecodedChunk {
  readonly length: number;
  readonly numberOfChannels: number;
  getChannelData(channel: number): Float32Array;
}

export interface SupplyPlayhead {
  frame: number;
  rate: number;
  sounding: boolean;
}

export interface ChunkSupplierDeps {
  fetchChunk(ref: ImmutableChunkRef): Promise<ArrayBuffer>;
  decode(bytes: ArrayBuffer): Promise<DecodedChunk>;
  load(segmentId: number, startFrame: number, channels: Float32Array[]): void;
  playhead(): SupplyPlayhead;
  readonly sampleRate: number;
  now?(): number;
  setTimer?(fn: () => void, ms: number): unknown;
  clearTimer?(handle: unknown): void;
  reportError?(error: unknown): void;
}

export interface ChunkSupplierOptions {
  maxConcurrent?: number;
  lruChunks?: number;
  lruBytes?: number;
  backoffSec?: readonly number[];
  giveUpLeadSec?: number;
  padToleranceSec?: number;
}

export type SupplyFailureKind = "fetch" | "decode" | "short" | "load";

export interface SupplyFailure {
  readonly kind: SupplyFailureKind;
  readonly ref: ImmutableChunkRef;
  readonly error: unknown;
  readonly attempts: number;
  readonly segmentIds: readonly number[];
}

export interface SupplyDiagnostic {
  kind: "padded" | "over-budget" | "retry";
  ref?: ImmutableChunkRef;
  frames?: number;
  bytes?: number;
  attempt?: number;
}

export interface ChunkSupplierEvents {
  onFailure(failure: SupplyFailure): void;
  onDiagnostic?(diagnostic: SupplyDiagnostic): void;
}

type Phase = "queue" | "inflight" | "retry";

interface Job {
  readonly key: string;
  readonly ref: ImmutableChunkRef;
  readonly segs: Map<number, number>;
  dir: 1 | -1;
  phase: Phase;
  attempt: number;
  wantedAt: number;
  generation: number;
  error: unknown;
  timer: unknown;
}

const DEFAULTS = {
  maxConcurrent: 3,
  lruChunks: 4,
  lruBytes: 64 * 1024 * 1024,
  backoffSec: [1, 2, 4, 8, 16, 30] as readonly number[],
  giveUpLeadSec: 5,
  padToleranceSec: 0.1,
};
const WINDOW_AHEAD_SEC = 150;
const WINDOW_BEHIND_SEC = 60;
const STALE_WANT_MS = 4000;
const FAR = 1e15;

/** Seconds of a drifting segment resampled per task (#5589). */
const DRIFT_SLICE_SEC = 0.5;

interface DeliverFailure {
  readonly kind: "short" | "load";
  readonly error: unknown;
}

/** Whether a rebuilt table still describes the samples `seg` was resampled for. */
function sameSource(now: SegmentSource | undefined, seg: SegmentSource) {
  return (
    now !== undefined &&
    now.chunkKey === seg.chunkKey &&
    now.startFrame === seg.startFrame &&
    now.endFrame === seg.endFrame &&
    now.drift?.scale === seg.drift?.scale &&
    now.drift?.pcmStartExact === seg.drift?.pcmStartExact
  );
}

function bytesOf(chunk: DecodedChunk): number {
  return chunk.length * Math.min(2, chunk.numberOfChannels) * 4;
}

export class ChunkSupplier {
  private readonly deps: ChunkSupplierDeps;
  private readonly events: ChunkSupplierEvents;
  private readonly opts: typeof DEFAULTS;
  private table: SegmentTable = new Map();
  /** The latest slice run of each drifting segment; a newer delivery replaces it. */
  private driftRuns = new Map<number, number>();
  private driftRun = 0;
  private generation = 0;
  private dir: 1 | -1 = 1;
  private disposed = false;
  private inflight = 0;
  private readonly jobs = new Map<string, Job>();
  private readonly failed = new Set<string>();
  private readonly lru = new Map<string, DecodedChunk>();

  constructor(
    deps: ChunkSupplierDeps,
    events: ChunkSupplierEvents,
    opts: ChunkSupplierOptions = {},
  ) {
    this.deps = deps;
    this.events = events;
    this.opts = {
      maxConcurrent: opts.maxConcurrent ?? DEFAULTS.maxConcurrent,
      lruChunks: opts.lruChunks ?? DEFAULTS.lruChunks,
      lruBytes: opts.lruBytes ?? DEFAULTS.lruBytes,
      backoffSec:
        opts.backoffSec && opts.backoffSec.length > 0
          ? opts.backoffSec
          : DEFAULTS.backoffSec,
      giveUpLeadSec: opts.giveUpLeadSec ?? DEFAULTS.giveUpLeadSec,
      padToleranceSec: opts.padToleranceSec ?? DEFAULTS.padToleranceSec,
    };
  }

  setTable(table: SegmentTable): void {
    if (this.disposed) return;
    this.table = table;
    this.restart();
  }

  reset(): void {
    if (this.disposed) return;
    this.failed.clear();
    this.restart();
  }

  dispose(): void {
    this.disposed = true;
    this.generation += 1;
    for (const job of this.jobs.values()) this.clear(job);
    this.jobs.clear();
    this.lru.clear();
    this.failed.clear();
  }

  onNeed(m: Pick<NeedMsg, "dir" | "ranges">): void {
    if (this.disposed) return;
    this.dir = m.dir;
    const now = this.now();
    for (const range of m.ranges) {
      const seg = this.table.get(range.segmentId);
      if (!seg || this.failed.has(seg.chunkKey)) continue;
      const hit = this.lru.get(seg.chunkKey);
      if (hit) {
        this.touch(seg.chunkKey, hit);
        this.supply(
          seg.chunkKey,
          seg.chunk,
          hit,
          new Map([[seg.segmentId, seg.pcmStartFrame]]),
          1,
        );
        continue;
      }
      let job = this.jobs.get(seg.chunkKey);
      if (!job) {
        job = {
          key: seg.chunkKey,
          ref: seg.chunk,
          segs: new Map(),
          dir: m.dir,
          phase: "queue",
          attempt: 0,
          wantedAt: now,
          generation: this.generation,
          error: null,
          timer: null,
        };
        this.jobs.set(seg.chunkKey, job);
      }
      job.segs.set(seg.segmentId, seg.pcmStartFrame);
      job.dir = m.dir;
      job.wantedAt = now;
      job.generation = this.generation;
    }
    this.pump();
  }

  onStarved(m: Pick<StarvedMsg, "trackId" | "frame">): void {
    if (this.disposed) return;
    for (const job of [...this.jobs.values()]) {
      if (job.attempt === 0) continue;
      for (const id of job.segs.keys()) {
        const seg = this.table.get(id);
        if (
          seg?.trackId === m.trackId &&
          m.frame >= seg.startFrame &&
          m.frame <= seg.endFrame
        ) {
          this.giveUp(job, "fetch", job.error);
          break;
        }
      }
    }
    this.pump();
  }

  onEvicted(m: EvictedMsg): void {
    if (this.disposed) return;
    if (m.overBudget)
      this.emitDiagnostic({ kind: "over-budget", bytes: m.bytes });
  }

  private report(error: unknown): void {
    try {
      if (this.deps.reportError) this.deps.reportError(error);
      else if (typeof globalThis.reportError === "function")
        globalThis.reportError(error);
      else
        setTimeout(() => {
          throw error;
        }, 0);
    } catch {
      return;
    }
  }

  private emitFailure(failure: SupplyFailure): void {
    try {
      this.events.onFailure(failure);
    } catch (error) {
      this.report(error);
    }
  }

  private emitDiagnostic(diagnostic: SupplyDiagnostic): void {
    try {
      this.events.onDiagnostic?.(diagnostic);
    } catch (error) {
      this.report(error);
    }
  }

  private now(): number {
    return this.deps.now ? this.deps.now() : Date.now();
  }

  private restart(): void {
    this.generation += 1;
    for (const [key, job] of this.jobs) {
      for (const id of [...job.segs.keys()]) {
        const seg = this.table.get(id);
        if (
          !seg ||
          seg.chunkKey !== key ||
          seg.pcmStartFrame !== job.segs.get(id)
        )
          job.segs.delete(id);
      }
      if (job.segs.size === 0) {
        this.clear(job);
        this.jobs.delete(key);
      } else {
        job.generation = this.generation;
      }
    }
  }

  private clear(job: Job): void {
    if (job.timer === null) return;
    if (this.deps.clearTimer) this.deps.clearTimer(job.timer);
    else clearTimeout(job.timer as ReturnType<typeof setTimeout>);
    job.timer = null;
  }

  private spanScore(span: SegmentSource, p: number): number {
    if (this.dir >= 0)
      return span.endFrame > p
        ? Math.max(0, span.startFrame - p)
        : FAR + p - span.endFrame;
    return span.startFrame <= p
      ? Math.max(0, p - span.endFrame)
      : FAR + span.startFrame - p;
  }

  private spans(job: Job): SegmentSource[] {
    const out: SegmentSource[] = [];
    for (const id of job.segs.keys()) {
      const seg = this.table.get(id);
      if (seg) out.push(seg);
    }
    return out;
  }

  private outsideWindow(job: Job, p: number): boolean {
    const sr = this.deps.sampleRate;
    const behind = WINDOW_BEHIND_SEC * sr;
    const ahead = WINDOW_AHEAD_SEC * sr;
    const lo = this.dir >= 0 ? p - behind : p - ahead;
    const hi = this.dir >= 0 ? p + ahead : p + behind;
    return this.spans(job).every((s) => s.endFrame <= lo || s.startFrame >= hi);
  }

  private pump(): void {
    if (this.disposed) return;
    while (this.inflight < this.opts.maxConcurrent) {
      const next = this.pickQueued();
      if (!next) return;
      this.start(next);
    }
  }

  private behindPlayhead(job: Job, p: number): boolean {
    return this.spans(job).every((s) =>
      this.dir === -1 ? s.startFrame >= p : s.endFrame <= p,
    );
  }

  private pickQueued(): Job | null {
    const p = this.deps.playhead().frame;
    const now = this.now();
    let best: Job | null = null;
    let bestScore = Number.POSITIVE_INFINITY;
    for (const job of [...this.jobs.values()]) {
      if (job.phase !== "queue") continue;
      if (now - job.wantedAt > STALE_WANT_MS || this.outsideWindow(job, p)) {
        this.jobs.delete(job.key);
        continue;
      }
      if (
        job.attempt === 0 &&
        job.dir !== this.dir &&
        this.behindPlayhead(job, p)
      ) {
        this.jobs.delete(job.key);
        continue;
      }
      const score = Math.min(
        ...this.spans(job).map((s) => this.spanScore(s, p)),
      );
      if (score < bestScore) {
        best = job;
        bestScore = score;
      }
    }
    return best;
  }

  private start(job: Job): void {
    job.phase = "inflight";
    this.inflight += 1;
    this.run(job)
      .catch((error: unknown) => {
        this.report(error);
        if (this.jobs.get(job.key) === job && job.phase === "inflight")
          this.jobs.delete(job.key);
      })
      .finally(() => {
        try {
          this.pump();
        } catch (error) {
          this.report(error);
        }
      });
  }

  private async run(job: Job): Promise<void> {
    let bytes: ArrayBuffer;
    try {
      bytes = await this.deps.fetchChunk(job.ref);
    } catch (error) {
      this.inflight -= 1;
      this.fetchFailed(job, error);
      return;
    }
    let chunk: DecodedChunk;
    try {
      chunk = await this.deps.decode(bytes);
    } catch (error) {
      this.inflight -= 1;
      if (this.live(job)) {
        job.attempt += 1;
        this.giveUp(job, "decode", error);
      } else if (this.jobs.get(job.key) === job) {
        this.jobs.delete(job.key);
      }
      this.pump();
      return;
    }
    this.inflight -= 1;
    if (this.disposed) return;
    this.remember(job.key, chunk);
    if (this.jobs.get(job.key) === job) {
      this.jobs.delete(job.key);
      this.supply(job.key, job.ref, chunk, job.segs, job.attempt + 1);
    }
    this.pump();
  }

  private live(job: Job): boolean {
    return (
      !this.disposed &&
      this.jobs.get(job.key) === job &&
      job.generation === this.generation
    );
  }

  private fetchFailed(job: Job, error: unknown): void {
    if (!this.live(job)) {
      if (this.jobs.get(job.key) === job) this.jobs.delete(job.key);
      this.pump();
      return;
    }
    job.attempt += 1;
    job.error = error;
    const playhead = this.deps.playhead();
    if (!playhead.sounding) {
      this.jobs.delete(job.key);
      this.pump();
      return;
    }
    const lead = this.leadSec(job, playhead);
    if (lead <= this.opts.giveUpLeadSec) {
      this.giveUp(job, "fetch", error);
      this.pump();
      return;
    }
    const { backoffSec } = this.opts;
    const retryAfter =
      error instanceof ApiError ? (error.retryAfterSec ?? 0) : 0;
    const backoff = Math.max(
      backoffSec[Math.min(job.attempt - 1, backoffSec.length - 1)] ?? 1,
      retryAfter,
    );
    const waitSec = Math.min(backoff, lead - this.opts.giveUpLeadSec);
    job.phase = "retry";
    const fire = () => this.wake(job);
    job.timer = this.deps.setTimer
      ? this.deps.setTimer(fire, waitSec * 1000)
      : setTimeout(fire, waitSec * 1000);
    this.emitDiagnostic({
      kind: "retry",
      ref: job.ref,
      attempt: job.attempt,
    });
    this.pump();
  }

  private wake(job: Job): void {
    job.timer = null;
    if (!this.live(job)) return;
    if (
      !this.deps.playhead().sounding ||
      this.now() - job.wantedAt > STALE_WANT_MS
    ) {
      this.jobs.delete(job.key);
      return;
    }
    job.phase = "queue";
    this.pump();
  }

  private leadSec(job: Job, playhead: SupplyPlayhead): number {
    const { frame: p, rate } = playhead;
    if (!playhead.sounding || rate === 0 || !Number.isFinite(rate))
      return Number.POSITIVE_INFINITY;
    const perSec = Math.abs(rate) * this.deps.sampleRate;
    let lead = Number.POSITIVE_INFINITY;
    for (const s of this.spans(job)) {
      if (rate > 0) {
        if (s.endFrame <= p) continue;
        lead = Math.min(lead, Math.max(0, s.startFrame - p) / perSec);
      } else {
        if (s.startFrame >= p) continue;
        lead = Math.min(lead, Math.max(0, p - s.endFrame) / perSec);
      }
    }
    return lead;
  }

  private giveUp(job: Job, kind: SupplyFailureKind, error: unknown): void {
    this.clear(job);
    if (this.jobs.get(job.key) === job) this.jobs.delete(job.key);
    this.failed.add(job.key);
    this.emitFailure({
      kind,
      ref: job.ref,
      error,
      attempts: job.attempt,
      segmentIds: [...job.segs.keys()],
    });
  }

  private remember(key: string, chunk: DecodedChunk): void {
    this.touch(key, chunk);
    let bytes = 0;
    for (const c of this.lru.values()) bytes += bytesOf(c);
    for (const oldest of this.lru.keys()) {
      if (this.lru.size <= 1) break;
      if (this.lru.size <= this.opts.lruChunks && bytes <= this.opts.lruBytes)
        break;
      const gone = this.lru.get(oldest);
      this.lru.delete(oldest);
      if (gone) bytes -= bytesOf(gone);
    }
  }

  private touch(key: string, chunk: DecodedChunk): void {
    this.lru.delete(key);
    this.lru.set(key, chunk);
  }

  private supply(
    key: string,
    ref: ImmutableChunkRef,
    chunk: DecodedChunk,
    wanted: ReadonlyMap<number, number>,
    attempts: number,
  ): void {
    const failing: number[] = [];
    let first: DeliverFailure | null = null;
    for (const [id, pcmStart] of wanted) {
      const seg = this.table.get(id);
      if (!seg || seg.chunkKey !== key || seg.pcmStartFrame !== pcmStart)
        continue;
      const failure = this.deliver(seg, chunk, ref);
      if (!failure) continue;
      first ??= failure;
      failing.push(id);
    }
    if (!first) return;
    this.failed.add(key);
    this.lru.delete(key);
    this.emitFailure({
      kind: first.kind,
      ref,
      error: first.error,
      attempts,
      segmentIds: failing,
    });
  }

  private deliver(
    seg: SegmentSource,
    chunk: DecodedChunk,
    ref: ImmutableChunkRef,
  ): DeliverFailure | null {
    if (seg.drift) return this.deliverDrifting(seg, seg.drift, chunk, ref);
    const from = seg.startFrame - seg.pcmStartFrame;
    const want = seg.endFrame - seg.startFrame;
    const have = Math.min(want, chunk.length - from);
    const shortfall = want - have;
    const tolerance = this.opts.padToleranceSec * this.deps.sampleRate;
    const count = Math.min(2, chunk.numberOfChannels);
    if (from < 0 || have <= 0 || count === 0 || shortfall > tolerance)
      return {
        kind: "short",
        error: new Error("decoded chunk is shorter than its segment"),
      };
    try {
      const channels: Float32Array[] = [];
      for (let c = 0; c < count; c++) {
        const part = chunk.getChannelData(c).slice(from, from + have);
        if (shortfall === 0) {
          channels.push(part);
          continue;
        }
        const padded = new Float32Array(want);
        padded.set(part);
        channels.push(padded);
      }
      this.deps.load(seg.segmentId, seg.startFrame, channels);
    } catch (error) {
      return { kind: "load", error };
    }
    if (shortfall > 0)
      this.emitDiagnostic({ kind: "padded", ref, frames: shortfall });
    return null;
  }

  /**
   * A drifting clip's chunk, resampled onto its timeline frames (#5589). The
   * resample costs about 10 ms per second of stereo audio, so it runs in
   * slices: the one under the playhead (or the segment's first) loads now, and
   * the rest follow one per task, nearest the playhead first, so a long chunk
   * never blocks the page. A slice whose segment left the table is dropped.
   */
  private deliverDrifting(
    seg: SegmentSource,
    drift: NonNullable<SegmentSource["drift"]>,
    chunk: DecodedChunk,
    ref: ImmutableChunkRef,
  ): DeliverFailure | null {
    const step = 1 / drift.scale;
    const pos0 = (seg.startFrame - drift.pcmStartExact) * step;
    const want = seg.endFrame - seg.startFrame;
    // Frames whose read lands inside the decoded chunk; the rest load as silence.
    const have = Math.max(
      0,
      Math.min(want, Math.floor((chunk.length - 1 - pos0) / step) + 1),
    );
    const shortfall = want - have;
    const tolerance = this.opts.padToleranceSec * this.deps.sampleRate;
    const count = Math.min(2, chunk.numberOfChannels);
    if (pos0 < -0.5 || have <= 0 || count === 0 || shortfall > tolerance)
      return {
        kind: "short",
        error: new Error("decoded chunk is shorter than its segment"),
      };
    const inputs = Array.from({ length: count }, (_, c) =>
      chunk.getChannelData(c),
    );
    const slice = Math.max(
      1,
      Math.round(DRIFT_SLICE_SEC * this.deps.sampleRate),
    );
    const at = this.deps.playhead().frame;
    const from = at > seg.startFrame && at < seg.endFrame ? at : seg.startFrame;
    const spans: [number, number][] = [];
    for (let a = from; a < seg.endFrame; a += slice)
      spans.push([a, Math.min(seg.endFrame, a + slice)]);
    for (let b = from; b > seg.startFrame; b -= slice)
      spans.push([Math.max(seg.startFrame, b - slice), b]);
    const loadSlice = ([start, end]: [number, number]) => {
      const offset = start - seg.startFrame;
      const read = Math.max(0, Math.min(end - start, have - offset));
      const parts = resampleSpan(inputs, pos0 + offset * step, step, read);
      const channels = parts.map((part) => {
        if (read === end - start) return part;
        const padded = new Float32Array(end - start);
        padded.set(part);
        return padded;
      });
      this.deps.load(seg.segmentId, start, channels);
    };
    try {
      loadSlice(spans[0] as [number, number]);
    } catch (error) {
      return { kind: "load", error };
    }
    if (shortfall > 0)
      this.emitDiagnostic({ kind: "padded", ref, frames: shortfall });
    let next = 1;
    const run = ++this.driftRun;
    this.driftRuns.set(seg.segmentId, run);
    const more = () => {
      if (this.disposed || next >= spans.length) return;
      if (this.driftRuns.get(seg.segmentId) !== run) return;
      if (!sameSource(this.table.get(seg.segmentId), seg)) return;
      try {
        loadSlice(spans[next++] as [number, number]);
      } catch (error) {
        this.emitFailure({
          kind: "load",
          ref,
          error,
          attempts: 1,
          segmentIds: [seg.segmentId],
        });
        return;
      }
      schedule();
    };
    const schedule = () => {
      if (next >= spans.length) {
        this.driftRuns.delete(seg.segmentId);
        return;
      }
      if (this.deps.setTimer) this.deps.setTimer(more, 0);
      else setTimeout(more, 0);
    };
    schedule();
    return null;
  }
}
