import type { TransportPort } from "../audio/proxyEngine";
import type {
  TransportEvents,
  TransportUnavailableError,
} from "../audio/transport/transportNode";
import type {
  CoreState,
  EdgeMsg,
  NeedRange,
} from "../audio/transport/transportProtocol";

export type FakeCall = readonly [op: string, args: readonly unknown[]];

export class FakeSignedRateTransport implements TransportPort {
  readonly events: TransportEvents;
  readonly calls: FakeCall[];
  state: CoreState = "stopped";
  rate = 1;
  time = 0;
  seq = 0;
  disposed = false;
  readonly throwOn = new Set<string>();

  constructor(events: TransportEvents, calls: FakeCall[] = []) {
    this.events = events;
    this.calls = calls;
  }

  get ops(): string[] {
    return this.calls.map(([op]) => op);
  }

  count(op: string): number {
    return this.ops.filter((name) => name === op).length;
  }

  argsOf(op: string, nth = 0): readonly unknown[] | undefined {
    return this.calls.filter(([name]) => name === op)[nth]?.[1];
  }

  clear(): void {
    this.calls.length = 0;
  }

  setLayout(...args: Parameters<TransportPort["setLayout"]>): void {
    this.guard("setLayout");
    this.note("setLayout", args);
  }

  load(...args: Parameters<TransportPort["load"]>): void {
    this.note("load", args);
  }

  setGains(...args: Parameters<TransportPort["setGains"]>): void {
    this.guard("setGains");
    this.note("setGains", args);
  }

  setBounds(...args: Parameters<TransportPort["setBounds"]>): void {
    this.guard("setBounds");
    this.note("setBounds", args);
  }

  seek(sec: number): void {
    this.guard("seek");
    this.note("seek", [sec]);
    this.time = sec;
  }

  setRate(rate: number): void {
    this.guard("setRate");
    this.note("setRate", [rate]);
    this.rate = rate;
  }

  play(): void {
    this.note("play", []);
    this.state = "playing";
  }

  pause(): void {
    this.note("pause", []);
    this.state = "stopping";
  }

  currentTimeSec(): number {
    return this.time;
  }

  dispose(): void {
    this.disposed = true;
    this.calls.push(["dispose", []]);
  }

  need(segmentId: number, dir: 1 | -1 = 1, lo = 0, hi = 1e9): void {
    const ranges: NeedRange[] = [{ segmentId, lo, hi }];
    this.events.onNeed?.({ type: "need", ackSeq: this.seq, dir, ranges });
  }

  edge(side: "start" | "end", ackSeq = this.seq, frame = 0): void {
    const m: EdgeMsg = { type: "edge", ackSeq, side, frame };
    this.events.onEdge?.(m);
  }

  meters(peaks: number[], ids: readonly string[], state?: CoreState): void {
    if (state) this.state = state;
    this.events.onMeters?.(Float32Array.from(peaks), ids);
  }

  starved(trackId: string, frame: number): void {
    this.events.onStarved?.({
      type: "starved",
      ackSeq: this.seq,
      trackIndex: 0,
      trackId,
      frame,
    });
  }

  evicted(): void {
    this.events.onEvicted?.({
      type: "evicted",
      keys: [],
      bytes: 0,
      overBudget: false,
    });
  }

  error(e: TransportUnavailableError): void {
    this.events.onError?.(e);
  }

  private guard(op: string): void {
    if (this.throwOn.has(op)) throw new RangeError(`invalid ${op}`);
  }

  private note(op: string, args: readonly unknown[]): void {
    this.seq += 1;
    this.calls.push([op, args]);
  }
}
