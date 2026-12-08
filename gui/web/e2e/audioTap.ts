import type { Page } from "@playwright/test";

export interface TapDrain {
  sampleRate: number;
  frames: number[][];
}

interface TapState {
  sampleRate: number;
  pending: number[][];
}

const FRAME_SIZE = 2048;
const POLL_MS = 20;
const MAX_PENDING = 600;

export async function installAudioTap(page: Page): Promise<void> {
  await page.addInitScript(
    (config) => {
      const state: TapState = { sampleRate: 0, pending: [] };
      (window as Window & { audioTap?: TapState }).audioTap = state;
      const buses = new Map<BaseAudioContext, GainNode>();
      const analysers = new Map<BaseAudioContext, AnalyserNode>();
      const originalConnect = AudioNode.prototype.connect as (
        ...a: unknown[]
      ) => unknown;
      const originalDisconnect = AudioNode.prototype.disconnect as (
        ...a: unknown[]
      ) => unknown;
      const busFor = (ctx: BaseAudioContext, destination: AudioNode) => {
        let bus = buses.get(ctx);
        if (!bus) {
          bus = new GainNode(ctx);
          const analyser = new AnalyserNode(ctx, {
            fftSize: config.frameSize,
            smoothingTimeConstant: 0,
          });
          originalConnect.call(bus, destination);
          originalConnect.call(bus, analyser);
          buses.set(ctx, bus);
          analysers.set(ctx, analyser);
        }
        return bus;
      };
      AudioNode.prototype.connect = function (
        this: AudioNode,
        ...args: unknown[]
      ) {
        const target = args[0];
        if (target instanceof AudioDestinationNode) {
          const bus = busFor(target.context, target);
          originalConnect.call(this, bus, ...args.slice(1));
          return target;
        }
        return originalConnect.apply(this, args);
      } as typeof AudioNode.prototype.connect;
      AudioNode.prototype.disconnect = function (
        this: AudioNode,
        ...args: unknown[]
      ) {
        const target = args[0];
        if (target instanceof AudioDestinationNode) {
          const bus = buses.get(target.context);
          if (bus) return originalDisconnect.call(this, bus, ...args.slice(1));
        }
        return originalDisconnect.apply(this, args);
      } as typeof AudioNode.prototype.disconnect;
      const buffer = new Float32Array(config.frameSize);
      setInterval(() => {
        for (const [ctx, analyser] of analysers) {
          if (ctx.state === "closed") continue;
          state.sampleRate = ctx.sampleRate;
          if (ctx.state === "running") {
            analyser.getFloatTimeDomainData(buffer);
            state.pending.push(Array.from(buffer));
          } else {
            state.pending.push(new Array<number>(config.frameSize).fill(0));
          }
        }
        if (state.pending.length > config.maxPending)
          state.pending.splice(0, state.pending.length - config.maxPending);
      }, config.pollMs);
    },
    { frameSize: FRAME_SIZE, pollMs: POLL_MS, maxPending: MAX_PENDING },
  );
}

export async function drainAudioTap(page: Page): Promise<TapDrain> {
  return page.evaluate(() => {
    const state = (window as Window & { audioTap?: TapState }).audioTap;
    if (!state) return { sampleRate: 0, frames: [] };
    const frames = state.pending;
    state.pending = [];
    return { sampleRate: state.sampleRate, frames };
  });
}

export class TapRecorder {
  sampleRate = 0;
  frames: number[][] = [];

  private readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  async pull(): Promise<this> {
    const drained = await drainAudioTap(this.page);
    if (drained.sampleRate > 0) this.sampleRate = drained.sampleRate;
    this.frames.push(...drained.frames);
    return this;
  }

  async restart(): Promise<void> {
    await drainAudioTap(this.page);
    this.frames = [];
  }
}
