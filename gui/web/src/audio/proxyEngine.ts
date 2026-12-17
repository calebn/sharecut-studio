import { NETWORK_ERROR_CODE } from "../api";
import type { ClipRow } from "../types/project";
import { ApiError } from "../utils/apiError";
import {
  ChunkSupplier,
  type ChunkSupplierOptions,
  type DecodedChunk,
  type SupplyFailure,
} from "./chunkSupplier";
import type { VolumePoint } from "./gainCurve";
import { ProxyPitchStretch } from "./pitchStretchNode";
import {
  enterPlaybackSession,
  leavePlaybackSession,
  releasePlaybackSession,
} from "./playbackSession";
import {
  buildProxyLayout,
  type ProxyLayout,
  proxyBounds,
  proxyTrackGains,
  SegmentIdInterner,
} from "./proxyLayout";
import type { ImmutableChunkRef, ProxyManifest } from "./proxyMath";
import {
  SignedRateTransport,
  type TransportCreateOptions,
  type TransportEvents,
  TransportUnavailableError,
} from "./transport/transportNode";
import { type EdgeMsg, MAX_ABS_RATE } from "./transport/transportProtocol";

export interface TrackInfo {
  id: string;
  gain_db: number;
  fader_db?: number;
  muted: boolean;
}

export interface ProxySnapshotOptions {
  readonly seekSec?: number;
}

export interface ProxyPlaybackSnapshot {
  readonly manifest: ProxyManifest;
  readonly clipsByTrack: Readonly<Record<string, readonly ClipRow[]>>;
  readonly tracks: readonly TrackInfo[];
  readonly volumeByTrack?: Readonly<Record<string, readonly VolumePoint[]>>;
  readonly durationSec: number;
  readonly playUntilSec: number | null;
}

export interface ChunkIo {
  readonly signal: AbortSignal;
  progress: () => void;
}

export type FetchChunk = (
  ref: ImmutableChunkRef,
  io: ChunkIo,
) => Promise<ArrayBuffer>;

export type TransportPort = Pick<
  SignedRateTransport,
  | "setLayout"
  | "load"
  | "setGains"
  | "setBounds"
  | "seek"
  | "setRate"
  | "play"
  | "pause"
  | "currentTimeSec"
  | "dispose"
  | "state"
  | "rate"
  | "seq"
>;

export interface ProxyEngineOptions {
  createTransport?: (
    ctx: AudioContext,
    events: TransportEvents,
    options: TransportCreateOptions,
  ) => Promise<TransportPort>;
  decode?: (bytes: ArrayBuffer) => Promise<DecodedChunk>;
  supplier?: ChunkSupplierOptions;
  now?: () => number;
  stallMs?: number;
  suspendFallbackMs?: number;
}

export interface ProxyEngineEvents {
  onFailure: (error: unknown, ref: ImmutableChunkRef | null) => void;
  onEnded: (atSec: number, edge: "start" | "end") => void;
  onSinkStopped: () => void;
  onSystemPlay: () => void;
  onPitchStretchAvailability?: (available: boolean) => void;
}

type Phase = "creating" | "ready" | "failed" | "disposed";

const STALL_MS = 15_000;
const SUSPEND_FALLBACK_MS = 100;
const STALL_MESSAGE =
  "Couldn't reach the server. Check your connection and try again.";

function noop(): void {}

function stretchRateOf(rate: number): number {
  return rate > 1 ? rate : 1;
}

export class ProxyEngine {
  readonly ready: Promise<boolean>;
  private readonly ctx: AudioContext;
  private readonly fetchChunk: FetchChunk;
  private readonly events: ProxyEngineEvents;
  private readonly master: GainNode;
  private readonly pitchStretch: ProxyPitchStretch;
  private readonly supplier: ChunkSupplier;
  private readonly ids = new SegmentIdInterner();
  private readonly fetches = new Map<
    AbortController,
    (reason: unknown) => void
  >();
  private readonly stallMs: number;
  private readonly suspendFallbackMs: number;
  private readonly sessionEvents = {
    onSystemPause: () => this.events.onSinkStopped(),
    onSystemPlay: () => this.events.onSystemPlay(),
  };
  private phase: Phase = "creating";
  private transport: TransportPort | null = null;
  private failure: unknown = null;
  private snapshot: ProxyPlaybackSnapshot | null = null;
  private keyInputs: readonly unknown[] = [];
  private layoutKey = "";
  private boundsEndSec = 0;
  private built: ProxyLayout | null = null;
  private reportedMissingKey: string | null = null;
  private solo: Record<string, boolean> = {};
  private listenMute: Record<string, boolean> = {};
  private gains: Record<string, number> | null = null;
  private gainsKey = "";
  private rate = 1;
  private playing = false;
  private originSec = 0;
  private playSeq = 0;
  private sinkRunning = false;
  private playToken = 0;
  private suspendToken = 0;
  private suspendTimer: ReturnType<typeof setTimeout> | null = null;
  private peaks: Float32Array | null = null;
  private peakIds: readonly string[] = [];
  private peakIndex = new Map<string, number>();
  private readonly meterOut = new Map<string, Float32Array>();

  constructor(
    ctx: AudioContext,
    fetchChunk: FetchChunk,
    events: ProxyEngineEvents,
    opts: ProxyEngineOptions = {},
  ) {
    this.ctx = ctx;
    this.fetchChunk = fetchChunk;
    this.events = events;
    this.stallMs = opts.stallMs ?? STALL_MS;
    this.suspendFallbackMs = opts.suspendFallbackMs ?? SUSPEND_FALLBACK_MS;
    ctx.addEventListener("statechange", this.onContextStateChange);
    this.master = ctx.createGain();
    this.pitchStretch = new ProxyPitchStretch(
      ctx,
      this.master,
      events.onPitchStretchAvailability,
    );
    this.pitchStretch.prepare();
    const decode =
      opts.decode ?? ((bytes: ArrayBuffer) => ctx.decodeAudioData(bytes));
    this.supplier = new ChunkSupplier(
      {
        fetchChunk: (ref) => this.guarded(ref),
        decode,
        load: (id, frame, channels) =>
          this.transport?.load(id, frame, channels),
        playhead: () => this.playhead(),
        sampleRate: ctx.sampleRate,
        ...(opts.now ? { now: opts.now } : {}),
      },
      { onFailure: (failure) => this.onSupplyFailure(failure) },
      opts.supplier,
    );
    const create =
      opts.createTransport ??
      ((c, e, o) => SignedRateTransport.create(c, e, o));
    this.ready = create(ctx, this.transportEvents(), {
      destination: this.master,
    })
      .then(
        (transport) => this.adopt(transport),
        (error: unknown) => this.unavailable(error),
      )
      .catch(() => false);
  }

  setSnapshot(
    snapshot: ProxyPlaybackSnapshot,
    opts?: ProxySnapshotOptions,
  ): void {
    if (this.phase === "disposed") return;
    const seekSec =
      opts?.seekSec !== undefined && Number.isFinite(opts.seekSec)
        ? opts.seekSec
        : undefined;
    this.snapshot = snapshot;
    const boundsEnd = proxyBounds(
      snapshot.durationSec,
      snapshot.playUntilSec,
      snapshot.clipsByTrack,
    ).endSec;
    const { key, inputs } = this.keyOf(snapshot);
    if (key === this.layoutKey && this.built) {
      this.keyInputs = inputs;
      this.refreshGains(false);
      if (boundsEnd !== this.boundsEndSec) {
        this.boundsEndSec = boundsEnd;
        this.originSec = this.clampToBounds(this.originSec);
        this.command((t) => t.setBounds(0, boundsEnd));
      }
      if (seekSec !== undefined) this.seek(seekSec);
      return;
    }
    let built: ProxyLayout;
    try {
      built = buildProxyLayout(
        {
          manifest: snapshot.manifest,
          clipsByTrack: snapshot.clipsByTrack,
          tracks: snapshot.tracks,
          volumeByTrack: snapshot.volumeByTrack ?? {},
          durationSec: snapshot.durationSec,
          playUntilSec: snapshot.playUntilSec,
        },
        this.ctx.sampleRate,
        this.ids,
      );
    } catch (error) {
      this.layoutKey = "";
      this.keyInputs = [];
      this.fail(error);
      return;
    }
    this.layoutKey = key;
    this.keyInputs = inputs;
    this.built = built;
    this.boundsEndSec = built.bounds.endSec;
    this.originSec = this.clampToBounds(seekSec ?? this.originSec);
    this.supplier.setTable(built.table);
    this.refreshGains(true);
    if (seekSec !== undefined) {
      const ok = this.command((t) => {
        t.setBounds(0, built.bounds.endSec);
        t.setLayout(built.layout, { seekSec });
        if (this.playing) t.play();
        this.playSeq = t.seq;
      });
      if (ok && !this.playing) this.pitchStretch.reset();
      return;
    }
    this.command((t) => {
      t.setBounds(0, built.bounds.endSec);
      t.setLayout(built.layout);
    });
  }

  setSolo(soloTracks: Record<string, boolean>): void {
    this.solo = { ...soloTracks };
    this.refreshGains(false);
  }

  setListenMute(listenMute: Record<string, boolean>): void {
    this.listenMute = { ...listenMute };
    this.refreshGains(false);
  }

  play(fromSec: number): void {
    if (this.phase === "disposed") return;
    if (this.phase === "failed") {
      this.reportLater(this.failure);
      return;
    }
    const episodeEnd = this.built?.episodeEndSec ?? Number.POSITIVE_INFINITY;
    if (this.rate > 0 && fromSec >= episodeEnd - 0.5 / this.ctx.sampleRate)
      fromSec = 0;
    this.originSec = this.clampToBounds(fromSec);
    this.peaks = null;
    this.supplier.reset();
    this.cancelSuspend();
    this.pitchStretch.setRate(stretchRateOf(this.rate));
    this.pitchStretch.reset();
    enterPlaybackSession(this.sessionEvents);
    this.sinkRunning = false;
    const token = ++this.playToken;
    this.ctx
      .resume()
      .then(() => {
        if (
          this.playing &&
          token === this.playToken &&
          this.ctx.state === "running"
        )
          this.sinkRunning = true;
      })
      .catch((error: unknown) => {
        if (this.playing && token === this.playToken) this.fail(error);
      });
    if (
      this.live() &&
      !this.command((t) => {
        t.seek(fromSec);
        t.play();
        this.playSeq = t.seq;
      })
    )
      return;
    this.playing = true;
    const missing = this.built?.missing ?? null;
    if (missing && this.reportedMissingKey !== this.layoutKey) {
      this.reportedMissingKey = this.layoutKey;
      queueMicrotask(() => {
        if (this.phase === "disposed") return;
        this.pause();
        this.report(missing, null);
      });
    }
  }

  pause(): number {
    const live = this.live();
    const wasPlaying = this.playing;
    const at = wasPlaying && live ? live.currentTimeSec() : this.originSec;
    this.playing = false;
    this.originSec = at;
    this.peaks = null;
    this.sinkRunning = false;
    if (wasPlaying) live?.pause();
    leavePlaybackSession(this.sessionEvents);
    this.scheduleSuspend();
    return at;
  }

  seek(sec: number): void {
    if (this.phase === "disposed") return;
    this.originSec = this.clampToBounds(sec);
    if (!this.live()) return;
    const ok = this.command((t) => {
      t.seek(sec);
      if (this.playing) t.play();
      this.playSeq = t.seq;
    });
    if (ok) this.pitchStretch.reset();
  }

  setPlaybackRate(requested: number): void {
    if (this.phase === "disposed") return;
    if (!Number.isFinite(requested) || requested === 0) return;
    const rate = Math.max(-MAX_ABS_RATE, Math.min(MAX_ABS_RATE, requested));
    if (rate === this.rate) return;
    const flipped = Math.sign(rate) !== Math.sign(this.rate);
    this.rate = rate;
    this.pitchStretch.setRate(stretchRateOf(rate));
    if (flipped) this.pitchStretch.reset();
    this.command((t) => {
      t.setRate(rate);
      if (this.playing) t.play();
      this.playSeq = t.seq;
    });
  }

  currentTimeSec(): number {
    const live = this.live();
    return this.playing && live ? live.currentTimeSec() : this.originSec;
  }

  readTrackFrame(trackId: string): ArrayLike<number> | null {
    const peaks = this.peaks;
    if (this.ctx.state !== "running" || !this.playing || !this.live() || !peaks)
      return null;
    const index = this.peakIndex.get(trackId);
    if (index === undefined || peaks.length < 2 * index + 2) return null;
    let out = this.meterOut.get(trackId);
    if (!out) {
      out = new Float32Array(2);
      this.meterOut.set(trackId, out);
    }
    out[0] = peaks[2 * index] as number;
    out[1] = peaks[2 * index + 1] as number;
    return out;
  }

  dispose(): void {
    if (this.phase === "disposed") return;
    this.phase = "disposed";
    this.ctx.removeEventListener("statechange", this.onContextStateChange);
    this.pause();
    this.cancelSuspend();
    releasePlaybackSession(this.sessionEvents);
    this.abortFetches();
    this.supplier.dispose();
    this.transport?.dispose();
    this.pitchStretch.dispose();
    this.master.disconnect();
    this.suspendContext();
  }

  private clampToBounds(sec: number): number {
    if (!this.built) return sec;
    return Math.min(this.boundsEndSec, Math.max(0, sec));
  }

  private live(): TransportPort | null {
    return this.phase === "ready" ? this.transport : null;
  }

  private command(fn: (t: TransportPort) => void): boolean {
    const live = this.live();
    if (!live) return false;
    try {
      fn(live);
      return true;
    } catch (error) {
      this.fail(error);
      return false;
    }
  }

  private suspendContext(): void {
    this.ctx.suspend().catch(noop);
  }

  private report(error: unknown, ref: ImmutableChunkRef | null): void {
    try {
      this.events.onFailure(error, ref);
    } catch (thrown) {
      globalThis.reportError?.(thrown);
    }
  }

  private transportEvents(): TransportEvents {
    return {
      onNeed: (m) => this.supplier.onNeed(m),
      onStarved: (m) => this.supplier.onStarved(m),
      onEvicted: (m) => this.supplier.onEvicted(m),
      onEdge: (m) => this.onEdge(m),
      onMeters: (peaks, ids) => this.onMeters(peaks, ids),
      onError: (error) => this.fail(error),
    };
  }

  private adopt(transport: TransportPort): boolean {
    if (this.phase === "disposed") {
      transport.dispose();
      return false;
    }
    this.transport = transport;
    this.phase = "ready";
    try {
      const { built, gains } = this;
      if (built && gains) {
        transport.setGains(gains);
        transport.setBounds(0, this.boundsEndSec);
        transport.setLayout(built.layout);
      }
      transport.setRate(this.rate);
      transport.seek(this.originSec);
      if (this.playing) transport.play();
      this.playSeq = transport.seq;
    } catch (error) {
      this.fail(error);
      return false;
    }
    return true;
  }

  private unavailable(error: unknown): boolean {
    this.fail(error);
    return false;
  }

  private fail(error: unknown): void {
    if (this.phase === "disposed" || this.phase === "failed") return;
    const transport = this.transport;
    if (this.playing && transport) this.originSec = transport.currentTimeSec();
    const failure =
      error instanceof TransportUnavailableError
        ? error
        : new TransportUnavailableError("processor-fault", { cause: error });
    this.phase = "failed";
    this.failure = failure;
    this.playing = false;
    this.sinkRunning = false;
    this.abortFetches();
    this.supplier.dispose();
    leavePlaybackSession(this.sessionEvents);
    this.cancelSuspend();
    this.suspendContext();
    transport?.dispose();
    this.report(failure, null);
  }

  private reportLater(error: unknown): void {
    queueMicrotask(() => {
      if (this.phase !== "disposed") this.report(error, null);
    });
  }

  private keyOf(snapshot: ProxyPlaybackSnapshot): {
    key: string;
    inputs: readonly unknown[];
  } {
    const { manifest } = snapshot;
    const inputs = [
      manifest.tracks,
      manifest.artifacts,
      manifest.occurrences,
      snapshot.clipsByTrack,
      snapshot.volumeByTrack,
      snapshot.tracks,
      snapshot.durationSec,
    ];
    const same =
      this.layoutKey !== "" &&
      inputs.every((input, i) => Object.is(input, this.keyInputs[i]));
    if (same) return { key: this.layoutKey, inputs };
    return {
      key: JSON.stringify([
        manifest.tracks,
        manifest.artifacts,
        manifest.occurrences,
        snapshot.clipsByTrack,
        snapshot.volumeByTrack,
        snapshot.tracks.map((track) => track.id),
        Number.isFinite(snapshot.durationSec) ? snapshot.durationSec : null,
      ]),
      inputs,
    };
  }

  private refreshGains(force: boolean): void {
    const snapshot = this.snapshot;
    if (!snapshot) return;
    const gains = proxyTrackGains(snapshot.tracks, this.listenMute, this.solo);
    const key = JSON.stringify(gains);
    const changed = key !== this.gainsKey;
    this.gains = gains;
    this.gainsKey = key;
    if (changed || force) this.command((t) => t.setGains(gains));
  }

  private guarded(ref: ImmutableChunkRef): Promise<ArrayBuffer> {
    const controller = new AbortController();
    return new Promise<ArrayBuffer>((resolve, reject) => {
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | null = null;
      const settle = () => {
        settled = true;
        if (timer !== null) clearTimeout(timer);
        this.fetches.delete(controller);
      };
      this.fetches.set(controller, (reason) => {
        if (settled) return;
        settle();
        reject(reason);
      });
      const arm = () => {
        if (timer !== null) clearTimeout(timer);
        timer = setTimeout(() => {
          if (settled) return;
          settle();
          controller.abort();
          reject(new ApiError(STALL_MESSAGE, NETWORK_ERROR_CODE));
        }, this.stallMs);
      };
      arm();
      try {
        this.fetchChunk(ref, {
          signal: controller.signal,
          progress: () => {
            if (!settled) arm();
          },
        }).then(
          (bytes) => {
            if (settled) return;
            settle();
            resolve(bytes);
          },
          (error: unknown) => {
            if (settled) return;
            settle();
            reject(error);
          },
        );
      } catch (error) {
        if (!settled) {
          settle();
          reject(error);
        }
      }
    });
  }

  private abortFetches(): void {
    const reason = new DOMException("The operation was aborted.", "AbortError");
    for (const [controller, cancel] of [...this.fetches]) {
      cancel(reason);
      controller.abort(reason);
    }
    this.fetches.clear();
  }

  private playhead() {
    const live = this.live();
    const sampleRate = this.ctx.sampleRate;
    if (!live)
      return {
        frame: this.originSec * sampleRate,
        rate: this.rate,
        sounding: false,
      };
    return {
      frame: live.currentTimeSec() * sampleRate,
      rate: live.rate,
      sounding: this.playing && live.state !== "stopped",
    };
  }

  private onSupplyFailure(failure: SupplyFailure): void {
    if (!this.playing) return;
    this.pause();
    this.report(failure.error, failure.ref);
  }

  private onEdge(m: EdgeMsg): void {
    if (!this.playing || m.ackSeq < this.playSeq) return;
    this.pause();
    const at = this.clampToBounds(m.frame / this.ctx.sampleRate);
    this.originSec = at;
    this.events.onEnded(at, m.side);
  }

  private onMeters(peaks: Float32Array, ids: readonly string[]): void {
    if (this.phase !== "ready") return;
    this.peaks = peaks;
    if (ids !== this.peakIds) {
      this.peakIds = ids;
      this.peakIndex = new Map(ids.map((id, i) => [id, i]));
    }
    if (this.suspendTimer !== null && this.transportIdle()) this.suspendNow();
  }

  private transportIdle(): boolean {
    const state = this.transport?.state;
    return state === "stopped" || state === "parked";
  }

  private scheduleSuspend(): void {
    this.cancelSuspend();
    if (this.phase === "disposed") return;
    if (!this.live() || this.transportIdle()) {
      this.suspendNow();
      return;
    }
    const token = this.suspendToken;
    this.suspendTimer = setTimeout(() => {
      if (token === this.suspendToken) this.suspendNow();
    }, this.suspendFallbackMs);
  }

  private cancelSuspend(): void {
    this.suspendToken += 1;
    if (this.suspendTimer !== null) clearTimeout(this.suspendTimer);
    this.suspendTimer = null;
  }

  private suspendNow(): void {
    this.cancelSuspend();
    if (this.playing || this.phase === "disposed") return;
    this.suspendContext();
  }

  private onContextStateChange = (): void => {
    if (!this.playing || !this.sinkRunning || this.ctx.state === "running")
      return;
    this.sinkRunning = false;
    this.events.onSinkStopped();
  };
}
