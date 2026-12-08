import { toneStepHz } from "./toneWav";

export const AUDIBLE_RMS = 0.05;
export const DOMINANCE = 0.6;

export function frameRms(frame: ArrayLike<number>): number {
  if (frame.length === 0) return 0;
  let sum = 0;
  for (let i = 0; i < frame.length; i += 1) sum += frame[i]! * frame[i]!;
  return Math.sqrt(sum / frame.length);
}

export function goertzelPower(
  frame: ArrayLike<number>,
  sampleRate: number,
  hz: number,
): number {
  const coeff = 2 * Math.cos((2 * Math.PI * hz) / sampleRate);
  let s1 = 0;
  let s2 = 0;
  for (let i = 0; i < frame.length; i += 1) {
    const s0 = frame[i]! + coeff * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  return (s1 * s1 + s2 * s2 - coeff * s1 * s2) / frame.length;
}

export function frameStep(
  frame: ArrayLike<number>,
  sampleRate: number,
  steps: number,
): number | null {
  const rms = frameRms(frame);
  if (rms < AUDIBLE_RMS) return null;
  let best = -1;
  let bestPower = 0;
  for (let step = 0; step < steps; step += 1) {
    const power = goertzelPower(frame, sampleRate, toneStepHz(step));
    if (power > bestPower) {
      bestPower = power;
      best = step;
    }
  }
  if (best < 0) return null;
  const sineEnergy = 2 * rms * rms * frame.length;
  const share = (4 * bestPower) / sineEnergy;
  return share < DOMINANCE ? null : best;
}

export function stepRuns(
  frames: readonly ArrayLike<number>[],
  sampleRate: number,
  steps: number,
): number[] {
  const runs: number[] = [];
  for (const frame of frames) {
    const step = frameStep(frame, sampleRate, steps);
    if (step !== null && runs[runs.length - 1] !== step) runs.push(step);
  }
  return runs;
}

export function loudestRms(frames: readonly ArrayLike<number>[]): number {
  let loudest = 0;
  for (const frame of frames) loudest = Math.max(loudest, frameRms(frame));
  return loudest;
}

export function isAscending(runs: readonly number[]): boolean {
  return runs.every((step, i) => i === 0 || step > runs[i - 1]!);
}

export function isDescending(runs: readonly number[]): boolean {
  return runs.every((step, i) => i === 0 || step < runs[i - 1]!);
}
