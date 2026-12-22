/** Time: the clock, backoff, deadlines, the wake gate and the browser signals. */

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

export const MAX_WAIT_MS = 15 * 60_000;

/** `[base, cap, jittered]` in milliseconds. */
const DELAYS = {
  unreachable: [1000, 60_000, true],
  temporary: [1000, 60_000, true],
  withdraw: [1000, MAX_WAIT_MS, true],
  stalled: [1000, MAX_WAIT_MS, true],
  paused: [60_000, MAX_WAIT_MS, false],
  poll: [30_000, 300_000, false],
  slowPoll: [MAX_WAIT_MS, MAX_WAIT_MS, false],
} as const;
export type DelayKind = keyof typeof DELAYS;

/** Jitter runs from half of the ceiling to all of it. */
export function backoffMs(
  kind: DelayKind,
  step: number,
  random: () => number,
  retryAfterMs: number | null = null,
): number {
  const [base, cap, jittered] = DELAYS[kind];
  const ceiling = Math.min(cap, base * 2 ** step);
  const delay = jittered ? Math.floor(ceiling * (1 + random()) * 0.5) : ceiling;
  return Math.max(delay, retryAfterMs ?? 0);
}

/** `cap` is the longest this wait could have been set for. */
export type Deadline = { at: number; cap: number };

export function deadline(
  clock: Clock,
  kind: DelayKind,
  step: number,
  random: () => number,
  retryAfterMs: number | null = null,
): Deadline {
  const delay = backoffMs(kind, step, random, retryAfterMs);
  const cap = Math.max(delay, DELAYS[kind][1]);
  return { at: clock.now() + delay, cap };
}

/** Further off than it could have been set means the clock moved back. */
export function isDue(wait: Deadline | null, nowMs: number): boolean {
  return wait === null || nowMs >= wait.at || wait.at - nowMs > wait.cap;
}

export const WAKE_MIN_GAP_MS = 5000;

/** Lets one request through per gap. A later one runs at the end of the gap. */
export function createWakeGate(clock: Clock, run: () => void) {
  let openAt = 0;
  let waiting = false;
  const open = (): boolean =>
    clock.now() >= openAt || openAt - clock.now() > WAKE_MIN_GAP_MS;
  const fire = (): void => {
    openAt = clock.now() + WAKE_MIN_GAP_MS;
    waiting = false;
    run();
  };
  return {
    request(): void {
      if (open()) fire();
      else waiting = true;
    },
    /** Runs a waiting request once the gap is over. */
    check(): void {
      if (waiting && open()) fire();
    },
    /** When the waiting request can run, or null. */
    pendingAt: (): number | null => (waiting ? openAt : null),
  };
}

/** A fact the page can change, and a way to hear that it did. */
export type Signal = {
  get(): boolean;
  subscribe(changed: () => void): () => void;
};

export type Subscribable = Pick<Signal, "subscribe">;

function listen(
  get: () => boolean,
  events: readonly (readonly [EventTarget, string])[],
): Signal {
  return {
    get,
    subscribe(changed) {
      for (const [target, name] of events) {
        target.addEventListener(name, changed);
      }
      return () => {
        for (const [target, name] of events) {
          target.removeEventListener(name, changed);
        }
      };
    },
  };
}

/** The two signals the browser itself knows. */
export function browserSignals(
  view: EventTarget & { navigator: { onLine: boolean } } = window,
  page: EventTarget & { visibilityState: string } = document,
): { online: Signal; visible: Signal } {
  return {
    online: listen(
      () => view.navigator.onLine,
      [
        [view, "online"],
        [view, "offline"],
      ],
    ),
    visible: listen(
      () => page.visibilityState === "visible",
      [
        [page, "visibilitychange"],
        [view, "pageshow"],
      ],
    ),
  };
}
