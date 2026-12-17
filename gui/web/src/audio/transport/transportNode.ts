import { TransportClockModel, validBounds } from "./transportClock";
import { secToFrame } from "./transportPlan";
import transportProcessorUrl from "./transportProcessor.js?url";
import {
  type CoreState,
  DEFAULT_BUDGET_BYTES,
  type EdgeMsg,
  type EvictedMsg,
  isFromProcessor,
  isValidSegment,
  MAX_ABS_RATE,
  type NeedMsg,
  type StarvedMsg,
  TICK_QUANTA,
  type TickMsg,
  type ToProcessor,
  TRANSPORT_PROCESSOR_NAME,
  type TransportLayout,
} from "./transportProtocol";
import { loadWorkletModule } from "./workletModule";

export type TransportUnavailableReason =
  | "unsupported"
  | "module-load-failed"
  | "node-construct-failed"
  | "processor-error"
  | "processor-fault";

export class TransportUnavailableError extends Error {
  readonly reason: TransportUnavailableReason;

  constructor(
    reason: TransportUnavailableReason,
    options?: { cause?: unknown },
  ) {
    super(`Signed-rate transport unavailable: ${reason}`, options);
    this.name = "TransportUnavailableError";
    this.reason = reason;
  }
}

export interface TransportEvents {
  onNeed?(m: NeedMsg): void;
  onEdge?(m: EdgeMsg): void;
  onStarved?(m: StarvedMsg): void;
  onEvicted?(m: EvictedMsg): void;
  onMeters?(peaks: Float32Array, trackIds: readonly string[]): void;
  onError?(e: TransportUnavailableError): void;
}

export interface TransportCreateOptions {
  destination?: AudioNode;
  budgetBytes?: number;
  tickQuanta?: number;
}

function owned(a: Float32Array, transfer: ArrayBuffer[]): Float32Array {
  const buf = a.buffer;
  const exact =
    buf instanceof ArrayBuffer &&
    a.byteOffset === 0 &&
    a.byteLength === buf.byteLength &&
    !transfer.includes(buf);
  const out = exact ? a : a.slice();
  transfer.push(out.buffer as ArrayBuffer);
  return out;
}

function check(ok: boolean, what: string): void {
  if (!ok) throw new RangeError(`invalid ${what}`);
}

function attempt(fn: () => void): boolean {
  try {
    fn();
    return true;
  } catch {
    return false;
  }
}

export class SignedRateTransport {
  private readonly ctx: BaseAudioContext;
  private readonly node: AudioWorkletNode;
  private readonly events: TransportEvents;
  private readonly clock: TransportClockModel;
  private readonly sampleRate: number;
  private lastSeq = 0;
  private inert = false;
  private disposed = false;
  private hasFailed = false;
  private lastSec = 0;
  private requestedRate = 1;
  private trackIds: readonly string[] = [];
  private gainById: Readonly<Record<string, number>> | null = null;
  private layouts: { seq: number; ids: readonly string[] }[] = [
    { seq: 0, ids: [] },
  ];

  private constructor(
    ctx: BaseAudioContext,
    node: AudioWorkletNode,
    events: TransportEvents,
  ) {
    this.ctx = ctx;
    this.node = node;
    this.events = events;
    this.sampleRate = ctx.sampleRate;
    this.clock = new TransportClockModel(ctx.sampleRate);
    node.port.onmessage = (e: MessageEvent<unknown>) => this.receive(e.data);
    node.onprocessorerror = () => this.fail("processor-error");
  }

  static async create(
    ctx: BaseAudioContext,
    events: TransportEvents = {},
    opts: TransportCreateOptions = {},
  ): Promise<SignedRateTransport> {
    if (
      typeof AudioWorkletNode !== "function" ||
      typeof ctx.audioWorklet?.addModule !== "function"
    )
      throw new TransportUnavailableError("unsupported");
    try {
      await loadWorkletModule(ctx, transportProcessorUrl);
    } catch (cause) {
      throw new TransportUnavailableError("module-load-failed", { cause });
    }
    let node: AudioWorkletNode;
    try {
      node = new AudioWorkletNode(ctx, TRANSPORT_PROCESSOR_NAME, {
        numberOfInputs: 0,
        numberOfOutputs: 1,
        outputChannelCount: [2],
        processorOptions: {
          budgetBytes: opts.budgetBytes ?? DEFAULT_BUDGET_BYTES,
          tickQuanta: opts.tickQuanta ?? TICK_QUANTA,
        },
      });
      node.connect(opts.destination ?? ctx.destination);
    } catch (cause) {
      throw new TransportUnavailableError("node-construct-failed", { cause });
    }
    return new SignedRateTransport(ctx, node, events);
  }

  get state(): CoreState {
    return this.inert ? "stopped" : this.clock.state;
  }

  get rate(): number {
    return this.requestedRate;
  }

  get seq(): number {
    return this.lastSeq;
  }

  get failed(): boolean {
    return this.hasFailed;
  }

  setLayout(layout: TransportLayout, opts?: { seekSec?: number }): void {
    const ok = layout.tracks.every((t) => t.segments.every(isValidSegment));
    check(ok, "layout segment");
    const hasSeek = opts?.seekSec !== undefined;
    const seekFrame = hasSeek ? secToFrame(opts.seekSec!, this.sampleRate) : 0;
    if (hasSeek) check(Number.isFinite(seekFrame), "seek");
    if (this.inert) return;
    const { gainById } = this;
    const tracks = layout.tracks.map((t) => {
      const segments = t.segments.map((s) => ({ ...s, env: s.env.slice() }));
      if (gainById === null) return { id: t.id, segments };
      const v = gainById[t.id];
      return { id: t.id, segments, gain: Number.isFinite(v) ? v : 0 };
    });
    const ids = tracks.map((t) => t.id);
    this.trackIds = ids;
    const seq = ++this.lastSeq;
    this.layouts.push({ seq, ids });
    if (this.layouts.length > 16) this.layouts.shift();
    if (hasSeek) {
      this.clock.noteCommand(seq, "seek", seekFrame);
      this.post({ type: "layout", seq, layout: { tracks }, seekFrame });
    } else {
      this.post({ type: "layout", seq, layout: { tracks } });
    }
  }

  load(segmentId: number, startFrame: number, channels: Float32Array[]): void {
    const n = channels[0]?.length ?? 0;
    const same = channels.every((c) => c.length === n);
    const whole = Number.isFinite(segmentId) && Number.isInteger(startFrame);
    check(whole && n > 0 && same, "load window");
    if (this.inert) return;
    const transfer: ArrayBuffer[] = [];
    const own = channels.map((c) => owned(c, transfer));
    const window = { segmentId, startFrame, channels: own };
    this.post({ type: "load", seq: ++this.lastSeq, window }, transfer);
  }

  setGains(byTrackId: Readonly<Record<string, number>>, master = 1): void {
    const gains = this.trackIds.map((id) => byTrackId[id] ?? 0);
    check([...gains, master].every(Number.isFinite), "gains");
    this.gainById = { ...byTrackId };
    if (this.inert) return;
    this.post({ type: "gains", seq: ++this.lastSeq, gains, master });
  }

  setBounds(startSec: number, endSec: number): void {
    check(validBounds(startSec, endSec), "bounds");
    if (this.inert) return;
    const startFrame = secToFrame(startSec, this.sampleRate);
    const endFrame = secToFrame(endSec, this.sampleRate);
    this.clock.setBounds(startFrame, endFrame);
    this.post({ type: "bounds", seq: ++this.lastSeq, startFrame, endFrame });
  }

  seek(sec: number): void {
    const frame = secToFrame(sec, this.sampleRate);
    check(Number.isFinite(frame), "seek");
    if (this.inert) return;
    const seq = ++this.lastSeq;
    this.clock.noteCommand(seq, "seek", frame);
    this.post({ type: "seek", seq, frame });
  }

  setRate(rate: number): void {
    if (!Number.isFinite(rate))
      throw new RangeError(`playback rate must be finite, got ${rate}`);
    if (this.inert) return;
    const r = Math.min(MAX_ABS_RATE, Math.max(-MAX_ABS_RATE, rate));
    this.requestedRate = r;
    const seq = ++this.lastSeq;
    this.clock.noteCommand(seq, "rate", r);
    this.post({ type: "rate", seq, rate: r });
  }

  play(opts?: { prime?: boolean }): void {
    if (this.inert) return;
    const seq = ++this.lastSeq;
    this.clock.noteCommand(seq, "play");
    const prime = opts?.prime;
    this.post(
      prime === undefined
        ? { type: "play", seq }
        : { type: "play", seq, prime },
    );
  }

  pause(): void {
    if (this.inert) return;
    const seq = ++this.lastSeq;
    this.clock.noteCommand(seq, "pause");
    this.post({ type: "pause", seq });
  }

  currentTimeSec(): number {
    if (this.inert) return this.lastSec;
    const now = this.ctx.currentTime * this.sampleRate;
    return this.clock.positionFrameAt(now) / this.sampleRate;
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.goInert();
    const port = this.node.port;
    attempt(() => port.postMessage({ type: "stop" } satisfies ToProcessor));
    attempt(() => this.node.disconnect());
    port.onmessage = null;
  }

  private post(msg: ToProcessor, transfer: ArrayBuffer[] = []): void {
    if (transfer.length > 0) this.node.port.postMessage(msg, transfer);
    else this.node.port.postMessage(msg);
  }

  private goInert(): void {
    if (this.inert) return;
    this.lastSec = this.currentTimeSec();
    this.inert = true;
  }

  private fail(reason: TransportUnavailableReason, cause?: unknown): void {
    if (this.inert) return;
    this.goInert();
    this.hasFailed = true;
    this.events.onError?.(new TransportUnavailableError(reason, { cause }));
  }

  private meters(data: TickMsg): void {
    const ls = this.layouts;
    while (ls.length > 1 && ls[1]!.seq <= data.layoutSeq) ls.shift();
    if (ls[0]!.seq > data.layoutSeq) return;
    this.events.onMeters?.(data.peaks, ls[0]!.ids);
  }

  private receive(data: unknown): void {
    if (this.inert || !isFromProcessor(data)) return;
    switch (data.type) {
      case "tick":
        this.clock.accept(data);
        this.meters(data);
        return;
      case "need":
        this.events.onNeed?.(data);
        return;
      case "edge":
        this.events.onEdge?.(data);
        return;
      case "starved":
        this.events.onStarved?.(data);
        return;
      case "evicted":
        this.events.onEvicted?.(data);
        return;
      case "fault":
        this.fail("processor-fault", new Error(data.message));
        return;
    }
  }
}
