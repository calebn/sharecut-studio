import type {
  CoreState,
  LayoutTrack,
  NeedRange,
  PcmWindow,
  RenderReport,
  WindowKey,
} from "./transportProtocol";

export declare const MAX_ABS_RATE: number;
export declare const CORE_DEFAULTS: Readonly<{
  budgetBytes: number;
  aheadSec: number;
  behindSec: number;
  needGridSec: number;
  requestTtlSec: number;
  xfadeSec: number;
  layoutXfadeSec: number;
  glideSec: number;
  declickFrames: number;
  tickQuanta: number;
  primeTimeoutSec: number;
}>;

export interface CoreOptions {
  sampleRate: number;
  budgetBytes?: number;
  xfadeFrames?: number;
  layoutXfadeFrames?: number;
  glideFrames?: number;
  aheadFrames?: number;
  behindFrames?: number;
  gridFrames?: number;
  primeTimeoutFrames?: number;
  requestTtlFrames?: number;
}

export declare function readCubic(
  y0: number,
  y1: number,
  y2: number,
  y3: number,
  t: number,
): number;

export declare function planWindow(
  pos: number,
  dir: number,
  aheadFrames: number,
  behindFrames: number,
  gridFrames: number,
): { lo: number; hi: number };

export interface SetLayoutOptions {
  seekFrame?: number;
}

export declare class SignedRateCore {
  constructor(opts: CoreOptions);
  setLayout(layout: { tracks: LayoutTrack[] }, opts?: SetLayoutOptions): void;
  load(w: PcmWindow): { evicted: WindowKey[]; overBudget: boolean };
  setGains(gains: ArrayLike<number>, master: number): void;
  setBounds(startFrame: number, endFrame: number): void;
  seek(frame: number): void;
  setRate(rate: number): void;
  play(opts?: { prime?: boolean }): void;
  pause(): void;
  render(outL: Float32Array, outR: Float32Array): RenderReport;
  missing(): NeedRange[];
  pendingNeeds(nowFrame: number): NeedRange[];
  readonly position: number;
  readonly rate: number;
  readonly pending: boolean;
  readonly dir: 1 | -1;
  readonly state: CoreState;
  readonly quantumPeaks: Float32Array;
  readonly bytes: number;
  readonly budgetBytes: number;
}
