export const TRANSPORT_PROCESSOR_NAME = "sharecut-transport";
export const DEFAULT_BUDGET_BYTES = 500 * 1024 * 1024;
export const AHEAD_SEC = 120;
export const BEHIND_SEC = 30;
export const NEED_GRID_SEC = 10;
export const REQUEST_TTL_SEC = 2;
export const XFADE_SEC = 0.005;
export const LAYOUT_XFADE_SEC = 0.018;
export const GLIDE_SEC = 0.01;
export const DECLICK_FRAMES = 64;
export const TICK_QUANTA = 8;
export const PRIME_TIMEOUT_SEC = 2;
export const MAX_ABS_RATE = 4;

export type CoreState =
  | "stopped"
  | "priming"
  | "playing"
  | "stopping"
  | "parked";

export interface Segment {
  id: number;
  startFrame: number;
  endFrame: number;
  channels: 1 | 2;
  env: Float64Array;
}

export interface TransportTrack {
  id: string;
  segments: Segment[];
}

export interface LayoutTrack extends TransportTrack {
  gain?: number;
}

export interface TransportLayout {
  tracks: TransportTrack[];
}

export interface PcmWindow {
  segmentId: number;
  startFrame: number;
  channels: Float32Array[];
}

export interface WindowKey {
  segmentId: number;
  startFrame: number;
}

export interface NeedRange {
  segmentId: number;
  lo: number;
  hi: number;
}

export interface EdgeInfo {
  side: "start" | "end";
  frame: number;
}

export interface StarvedInfo {
  trackIndex: number;
  trackId: string;
  frame: number;
}

export interface RenderReport {
  starved: StarvedInfo[];
  edge: EdgeInfo | null;
  evicted: WindowKey[];
}

export type ToProcessor =
  | {
      type: "layout";
      seq: number;
      layout: { tracks: LayoutTrack[] };
      seekFrame?: number;
    }
  | { type: "load"; seq: number; window: PcmWindow }
  | { type: "gains"; seq: number; gains: number[]; master: number }
  | { type: "bounds"; seq: number; startFrame: number; endFrame: number }
  | { type: "seek"; seq: number; frame: number }
  | { type: "rate"; seq: number; rate: number }
  | { type: "play"; seq: number; prime?: boolean }
  | { type: "pause"; seq: number }
  | { type: "config"; seq: number; tickQuanta?: number; budgetBytes?: number }
  | { type: "stop" };

export type TickMsg = {
  type: "tick";
  ackSeq: number;
  layoutSeq: number;
  state: CoreState;
  frame: number;
  rate: number;
  ctxFrame: number;
  peaks: Float32Array;
};
export type NeedMsg = {
  type: "need";
  ackSeq: number;
  dir: 1 | -1;
  ranges: NeedRange[];
};
export type StarvedMsg = {
  type: "starved";
  ackSeq: number;
  trackIndex: number;
  trackId: string;
  frame: number;
};
export type EdgeMsg = {
  type: "edge";
  ackSeq: number;
  side: "start" | "end";
  frame: number;
};
export type EvictedMsg = {
  type: "evicted";
  keys: WindowKey[];
  bytes: number;
  overBudget: boolean;
};
export type FaultMsg = { type: "fault"; message: string };
export type FromProcessor =
  | TickMsg
  | NeedMsg
  | StarvedMsg
  | EdgeMsg
  | EvictedMsg
  | FaultMsg;

const STATES: readonly string[] = [
  "stopped",
  "priming",
  "playing",
  "stopping",
  "parked",
];

function num(x: unknown): x is number {
  return typeof x === "number" && Number.isFinite(x);
}

function isKey(x: unknown): x is WindowKey {
  const k = x as WindowKey | null;
  return (
    typeof k === "object" && k !== null && num(k.segmentId) && num(k.startFrame)
  );
}

function isRange(x: unknown): x is NeedRange {
  const r = x as NeedRange | null;
  return (
    typeof r === "object" &&
    r !== null &&
    num(r.segmentId) &&
    num(r.lo) &&
    num(r.hi)
  );
}

function isEnv(e: unknown): e is Float64Array {
  if (Object.prototype.toString.call(e) !== "[object Float64Array]")
    return false;
  const a = e as Float64Array;
  return (
    a.length % 2 === 0 &&
    a.every((v, i) => num(v) && (i % 2 === 1 || i < 2 || v >= a[i - 2]!))
  );
}

export function isValidSegment(s: Segment): boolean {
  return (
    num(s.id) &&
    num(s.startFrame) &&
    num(s.endFrame) &&
    s.endFrame > s.startFrame &&
    (s.channels === 1 || s.channels === 2) &&
    isEnv(s.env)
  );
}

export function isFromProcessor(x: unknown): x is FromProcessor {
  if (typeof x !== "object" || x === null) return false;
  const m = x as Record<string, unknown>;
  switch (m.type) {
    case "tick":
      return (
        num(m.ackSeq) &&
        num(m.layoutSeq) &&
        typeof m.state === "string" &&
        STATES.includes(m.state) &&
        num(m.frame) &&
        num(m.rate) &&
        num(m.ctxFrame) &&
        m.peaks instanceof Float32Array
      );
    case "need":
      return (
        num(m.ackSeq) &&
        (m.dir === 1 || m.dir === -1) &&
        Array.isArray(m.ranges) &&
        m.ranges.every(isRange)
      );
    case "starved":
      return (
        num(m.ackSeq) &&
        num(m.trackIndex) &&
        typeof m.trackId === "string" &&
        num(m.frame)
      );
    case "edge":
      return (
        num(m.ackSeq) &&
        (m.side === "start" || m.side === "end") &&
        num(m.frame)
      );
    case "evicted":
      return (
        Array.isArray(m.keys) &&
        m.keys.every(isKey) &&
        num(m.bytes) &&
        typeof m.overBudget === "boolean"
      );
    case "fault":
      return typeof m.message === "string";
    default:
      return false;
  }
}
