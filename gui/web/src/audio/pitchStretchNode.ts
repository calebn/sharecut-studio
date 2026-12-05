import pitchStretchProcessorUrl from "./pitchStretchProcessor.js?url";

const PROCESSOR_NAME = "sharecut-pitch-stretch";

const moduleLoads = new WeakMap<AudioContext, Promise<void>>();

function loadPitchStretchModule(ctx: AudioContext): Promise<void> {
  const existing = moduleLoads.get(ctx);
  if (existing) return existing;
  let load: Promise<void>;
  try {
    load = ctx.audioWorklet.addModule(pitchStretchProcessorUrl);
  } catch (error) {
    return Promise.reject(error);
  }
  moduleLoads.set(ctx, load);
  void load.catch(() => {
    if (moduleLoads.get(ctx) === load) moduleLoads.delete(ctx);
  });
  return load;
}

/**
 * Owns the AudioWorklet pitch-preserving time-stretch stage between ProxyEngine's
 * master GainNode and AudioContext.destination. Starts wired directly so 1x playback
 * begins immediately, then inserts the worklet once addModule resolves.
 */
export class ProxyPitchStretch {
  private readonly ctx: AudioContext;
  private readonly sourceNode: AudioNode;
  private readonly onAvailabilityChange?: (available: boolean) => void;
  private node: AudioWorkletNode | null = null;
  private rate = 1;
  private disposed = false;
  private prepared = false;
  private directConnected = false;

  constructor(
    ctx: AudioContext,
    sourceNode: AudioNode,
    onAvailabilityChange?: (available: boolean) => void,
  ) {
    this.ctx = ctx;
    this.sourceNode = sourceNode;
    this.onAvailabilityChange = onAvailabilityChange;
    this.sourceNode.connect(this.ctx.destination);
    this.directConnected = true;
  }

  prepare(): void {
    if (this.disposed || this.prepared) return;
    this.prepared = true;
    if (
      typeof AudioWorkletNode !== "function" ||
      typeof this.ctx.audioWorklet?.addModule !== "function"
    ) {
      this.onAvailabilityChange?.(false);
      return;
    }
    void loadPitchStretchModule(this.ctx)
      .then(() => {
        if (this.disposed) return;
        const node = new AudioWorkletNode(this.ctx, PROCESSOR_NAME, {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          outputChannelCount: [2],
        });
        node.port.postMessage({ type: "rate", rate: this.rate });
        if (this.directConnected) {
          try {
            this.sourceNode.disconnect(this.ctx.destination);
          } catch {
            /* already disconnected */
          }
          this.directConnected = false;
        }
        try {
          this.sourceNode.connect(node);
          node.connect(this.ctx.destination);
        } catch (error) {
          try {
            node.port.postMessage({ type: "stop" });
          } catch {
            /* ignore */
          }
          try {
            this.sourceNode.disconnect(node);
          } catch {
            /* ignore */
          }
          try {
            node.disconnect();
          } catch {
            /* ignore */
          }
          throw error;
        }
        this.node = node;
        this.onAvailabilityChange?.(true);
      })
      .catch(() => {
        if (this.disposed) return;
        if (!this.directConnected && !this.node) {
          try {
            this.sourceNode.connect(this.ctx.destination);
            this.directConnected = true;
          } catch {
            /* context closed */
          }
        }
        this.onAvailabilityChange?.(false);
      });
  }

  setRate(rate: number): void {
    if (!Number.isFinite(rate) || rate <= 0) return;
    this.rate = rate;
    if (this.node && !this.disposed) {
      this.node.port.postMessage({ type: "rate", rate });
    }
  }

  reset(): void {
    if (this.node && !this.disposed) {
      this.node.port.postMessage({ type: "reset" });
    }
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    const node = this.node;
    this.node = null;
    if (node) {
      try {
        node.port.postMessage({ type: "stop" });
      } catch {
        /* port already closed */
      }
      try {
        this.sourceNode.disconnect(node);
      } catch {
        /* already disconnected */
      }
      try {
        node.disconnect();
      } catch {
        /* already disconnected */
      }
    }
    if (this.directConnected) {
      this.directConnected = false;
      try {
        this.sourceNode.disconnect(this.ctx.destination);
      } catch {
        /* already disconnected */
      }
    }
  }
}
