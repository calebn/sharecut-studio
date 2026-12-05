export declare class WsolaPitchShifter {
  readonly sampleRate: number;
  readonly windowSize: number;
  readonly hopSize: number;
  readonly maxSearch: number;
  readonly corrLen: number;
  readonly targetLag: number;

  constructor(sampleRate?: number);
  setRate(rate: number): void;
  reset(): void;
  processBlock(
    inL: Float32Array,
    inR: Float32Array | null,
    outL: Float32Array,
    outR: Float32Array | null,
  ): void;
}
