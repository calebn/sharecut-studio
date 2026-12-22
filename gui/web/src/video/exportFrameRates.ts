import type { FrameRateResponse } from "../types/api.generated";
import type { OutputRate } from "../types/documentCommands.generated";
import type { ProgramOutputView } from "../types/project.generated";

export type FrameRate = { readonly num: number; readonly den: number };

/** What an aspect exports at until someone picks a rate (`default_fps` of its preset). */
export const DEFAULT_FRAME_RATE: FrameRate = { num: 30, den: 1 };

const COMMON_FRAME_RATES: readonly FrameRate[] = [
  { num: 24000, den: 1001 },
  { num: 24, den: 1 },
  { num: 25, den: 1 },
  { num: 30000, den: 1001 },
  { num: 30, den: 1 },
  { num: 50, den: 1 },
  { num: 60000, den: 1001 },
  { num: 60, den: 1 },
];

const fpsOf = ({ num, den }: FrameRate) => num / den;
const sameRate = (a: FrameRate, b: FrameRate) =>
  a.num * b.den === b.num * a.den;

export function frameRateKey({ num, den }: FrameRate): string {
  return `${num}/${den}`;
}

/** "29.97 fps" */
export function frameRateLabel(rate: FrameRate): string {
  return `${Number(fpsOf(rate).toFixed(3))} fps`;
}

export function savedFrameRate(
  outputs: readonly ProgramOutputView[],
  aspect: OutputRate["aspect"],
): FrameRate {
  const saved = outputs.find((output) => output.aspect === aspect);
  return saved
    ? { num: saved.fps_num, den: saved.fps_den }
    : DEFAULT_FRAME_RATE;
}

export type FrameRateOption = {
  readonly key: string;
  readonly rate: FrameRate;
  readonly label: string;
};

/** The usual rates, slowest first, with the saved and the cameras' own when they are others. */
export function frameRateOptions(
  saved: FrameRate,
  camera: FrameRateResponse | null | undefined,
): FrameRateOption[] {
  const rates = [...COMMON_FRAME_RATES];
  for (const rate of [saved, camera]) {
    if (rate && !rates.some((known) => sameRate(known, rate))) {
      rates.push({ num: rate.num, den: rate.den });
    }
  }
  return rates
    .sort((a, b) => fpsOf(a) - fpsOf(b))
    .map((rate) => ({
      key: frameRateKey(rate),
      rate,
      label:
        camera && sameRate(rate, camera)
          ? `${frameRateLabel(rate)}, like your cameras`
          : frameRateLabel(rate),
    }));
}

export function pickedOption(
  options: readonly FrameRateOption[],
  saved: FrameRate,
): string {
  return (
    options.find((option) => sameRate(option.rate, saved))?.key ??
    frameRateKey(saved)
  );
}
