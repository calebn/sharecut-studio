/** Bluetooth stays well under this; a bigger figure is a browser's mistake. */
const MAX_DELAY_SEC = 1;

type OutputTiming = {
  readonly baseLatency?: number;
  /** Missing in browsers that cannot tell, such as older Safari. */
  readonly outputLatency?: number;
};

function secondsOr0(value: number | undefined): number {
  return value !== undefined && Number.isFinite(value) && value > 0 ? value : 0;
}

/** How long after `ctx.currentTime` a sound leaves the speakers, as far as the browser knows. */
export function outputDelaySec(ctx: OutputTiming | null | undefined): number {
  const sec = secondsOr0(ctx?.baseLatency) + secondsOr0(ctx?.outputLatency);
  return Math.min(sec, MAX_DELAY_SEC);
}
