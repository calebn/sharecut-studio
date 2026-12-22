/** When to try again: one clock, one backoff table, one gate for early wakes. */

export type Clock = {
  now(): number;
  setTimeout(run: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
};

export const systemClock: Clock = {
  now: () => Date.now(),
  setTimeout: (run, ms) => globalThis.setTimeout(run, ms),
  clearTimeout: (handle) => globalThis.clearTimeout(handle as number),
};

/** `[base, cap, jittered]` in milliseconds. */
const DELAYS = {
  unreachable: [1000, 60_000, true],
  temporary: [1000, 60_000, true],
  paused: [60_000, 900_000, false],
  poll: [30_000, 300_000, false],
} as const;
export type DelayKind = keyof typeof DELAYS;

export function backoffMs(
  kind: DelayKind,
  step: number,
  random: () => number,
  retryAfterMs: number | null = null,
): number {
  const [base, cap, jittered] = DELAYS[kind];
  const ceiling = Math.min(cap, base * 2 ** step);
  const delay = jittered ? Math.floor(random() * ceiling) : ceiling;
  return Math.max(delay, retryAfterMs ?? 0);
}

export const WAKE_MIN_GAP_MS = 5000;

/** True at most once per gap. */
export function createWakeGate(clock: Clock): () => boolean {
  let openAt = 0;
  return () => {
    if (clock.now() < openAt) return false;
    openAt = clock.now() + WAKE_MIN_GAP_MS;
    return true;
  };
}

export type WakeSources = { subscribe(wake: () => void): () => void };

export function browserWakeSources(
  view: EventTarget = window,
  page: EventTarget & { visibilityState: string } = document,
): WakeSources {
  return {
    subscribe(wake) {
      const visible = () => {
        if (page.visibilityState === "visible") wake();
      };
      view.addEventListener("online", wake);
      view.addEventListener("pageshow", wake);
      page.addEventListener("visibilitychange", visible);
      return () => {
        view.removeEventListener("online", wake);
        view.removeEventListener("pageshow", wake);
        page.removeEventListener("visibilitychange", visible);
      };
    },
  };
}
