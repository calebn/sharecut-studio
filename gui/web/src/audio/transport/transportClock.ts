import type { CoreState, TickMsg } from "./transportProtocol";

export function validBounds(start: number, end: number): boolean {
  return Number.isFinite(start) && Number.isFinite(end) && end >= start;
}

export class TransportClockModel {
  readonly sampleRate: number;
  private lastSeq = Number.NEGATIVE_INFINITY;
  private pendingSeek: number | null = null;
  private frame = 0;
  private ctxFrame = 0;
  private lo = Number.NEGATIVE_INFINITY;
  private hi = Number.POSITIVE_INFINITY;
  private currentState: CoreState = "stopped";
  private currentRate = 1;

  constructor(sampleRate: number) {
    this.sampleRate = sampleRate;
  }

  get state(): CoreState {
    return this.currentState;
  }

  get rate(): number {
    return this.currentRate;
  }

  noteCommand(
    seq: number,
    kind: "seek" | "rate" | "play" | "pause",
    value?: number,
  ): void {
    this.lastSeq = Math.max(this.lastSeq, seq);
    if (kind === "seek" && value !== undefined && Number.isFinite(value))
      this.pendingSeek = value;
  }

  accept(tick: TickMsg): boolean {
    if (tick.ackSeq < this.lastSeq) return false;
    this.frame = tick.frame;
    this.ctxFrame = tick.ctxFrame;
    this.currentRate = tick.rate;
    this.currentState = tick.state;
    this.pendingSeek = null;
    return true;
  }

  setBounds(startFrame: number, endFrame: number): void {
    if (!validBounds(startFrame, endFrame))
      throw new RangeError(`invalid bounds [${startFrame}, ${endFrame}]`);
    this.lo = startFrame;
    this.hi = endFrame;
  }

  positionFrameAt(ctxFrameNow: number): number {
    const moving =
      this.currentState === "playing" || this.currentState === "stopping";
    const raw =
      this.pendingSeek ??
      this.frame +
        (moving ? (ctxFrameNow - this.ctxFrame) * this.currentRate : 0);
    return Math.min(this.hi, Math.max(this.lo, raw));
  }
}
