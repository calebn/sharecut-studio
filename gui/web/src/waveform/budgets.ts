import { WaveformFetchError } from "../api";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { ShellBreakpoint } from "../state/types";
import { listenerSet } from "./listenerSet";
import {
  getWaveformQualityTier,
  onWaveformQualityTierChange,
  type WaveformQualityTier,
} from "./qualityTier";

const MB = 1024 * 1024;

/** Client budgets (S8). The phone shell gets the smaller caches. */
export const WAVEFORM_BUDGETS = {
  desktop: { bitmapBytes: 128 * MB, tileBytes: 64 * MB, pcmBytes: 32 * MB },
  phone: { bitmapBytes: 48 * MB, tileBytes: 32 * MB, pcmBytes: 32 * MB },
} as const;

export type WaveformBudget = (typeof WAVEFORM_BUDGETS)["desktop"];

/** Budget for the shell and quality tier, read at call time (evictions are rare). */
export function waveformBudget(
  shell: ShellBreakpoint = useDawStore.getState().shellBreakpoint,
  tier: WaveformQualityTier = getWaveformQualityTier(),
): WaveformBudget {
  return shell === "phone" || tier === "lite"
    ? WAVEFORM_BUDGETS.phone
    : WAVEFORM_BUDGETS.desktop;
}

const shellTrimmed = new Set<{ trim(): void }>();

function trimAllRegisteredCaches(): void {
  for (const cache of shellTrimmed) {
    cache.trim();
  }
}

/** Re-apply `cache`'s budget whenever the shell breakpoint or quality tier changes; returns an unregister. */
export function trimOnShellChange(cache: { trim(): void }): () => void {
  shellTrimmed.add(cache);
  return () => {
    shellTrimmed.delete(cache);
  };
}

useDawStore.subscribe((state, prev) => {
  if (state.shellBreakpoint !== prev.shellBreakpoint) {
    trimAllRegisteredCaches();
  }
});

onWaveformQualityTierChange(trimAllRegisteredCaches);

/** Waveform fetches in flight: 4 against the host, 3 through a share, 2 in `"lite"` mode. */
export const FETCH_LIMIT_LITE = 2;

export function fetchLimit(
  projectPath: string,
  tier: WaveformQualityTier = getWaveformQualityTier(),
): number {
  if (tier === "lite") {
    return FETCH_LIMIT_LITE;
  }
  return isShareProjectKey(projectPath) ? 3 : 4;
}

/** Raster jobs outstanding in the worker. */
export const RASTER_JOBS_OUTSTANDING = 4;
export const RASTER_JOBS_OUTSTANDING_LITE = 2;

/** Raster jobs outstanding in the worker: 4 in `"standard"`, 2 in `"lite"`. */
export function rasterJobsLimit(
  tier: WaveformQualityTier = getWaveformQualityTier(),
): number {
  return tier === "lite"
    ? RASTER_JOBS_OUTSTANDING_LITE
    : RASTER_JOBS_OUTSTANDING;
}

/** Raster worker restarts after a crash before backend `none` (re-armed by RASTER_RESTART_REARM_TILES). */
export const RASTER_WORKER_RESTARTS = 2;

/**
 * Finished tiles after a crash that re-arm the restart budget and forget the
 * crash charges on keys not yet retired, so crashes spread over a long
 * session neither add up to backend `none` nor retire an innocent tile.
 */
export const RASTER_RESTART_REARM_TILES = 64;

/**
 * Times a tile key that failed (an `error` reply, a `postMessage` that threw,
 * or in flight at an `onerror` crash) is reported for a re-request. Its next
 * failure retires the key until reload, so a poison tile cannot loop.
 */
export const RASTER_JOB_RETRIES = 1;

/**
 * One counter of waveform fetches in flight, shared by tiles and PCM so
 * together they stay within {@link fetchLimit}.
 */
export class FetchGate {
  private inflight = 0;
  private readonly inflightByKind = new Map<string, number>();
  private readonly queuedByKind = new Map<string, number>();
  private readonly waiters = listenerSet();

  get active(): number {
    return this.inflight;
  }

  /** Take a slot if one is free under `limit`. */
  /** Keep one slot available for PCM if tile work is already saturating the gate. */
  setQueued(kind: "tiles" | "pcm", count: number): void {
    if (count > 0) {
      this.queuedByKind.set(kind, count);
    } else {
      this.queuedByKind.delete(kind);
    }
  }

  tryAcquire(
    limit: number,
    kind: "tiles" | "pcm" | "other" = "other",
  ): boolean {
    if (this.inflight >= limit) {
      return false;
    }
    if (
      kind === "tiles" &&
      (this.queuedByKind.get("pcm") ?? 0) > 0 &&
      (this.inflightByKind.get("pcm") ?? 0) === 0 &&
      this.inflight >= limit - 1
    ) {
      return false;
    }
    this.inflight += 1;
    this.inflightByKind.set(kind, (this.inflightByKind.get(kind) ?? 0) + 1);
    return true;
  }

  release(kind: "tiles" | "pcm" | "other" = "other"): void {
    this.inflight = Math.max(0, this.inflight - 1);
    const active = this.inflightByKind.get(kind) ?? 0;
    if (active <= 1) {
      this.inflightByKind.delete(kind);
    } else {
      this.inflightByKind.set(kind, active - 1);
    }
    this.waiters.emit();
  }

  /** Called whenever a slot frees; returns an unsubscribe. A waiter that throws does not stop the others. */
  onRelease(wake: () => void): () => void {
    return this.waiters.subscribe(wake);
  }
}

export const waveformFetchGate = new FetchGate();

/**
 * Least-recently-used map with a byte budget. `onEvict` runs for every value
 * pushed out (bitmaps are closed there).
 */
export class ByteLru<V> {
  private readonly map = new Map<string, { value: V; bytes: number }>();
  private total = 0;
  private readonly budget: () => number;
  private readonly onEvict: (key: string, value: V) => void;

  constructor(
    budget: () => number,
    onEvict: (key: string, value: V) => void = () => {},
  ) {
    this.budget = budget;
    this.onEvict = onEvict;
  }

  get bytes(): number {
    return this.total;
  }

  get size(): number {
    return this.map.size;
  }

  has(key: string): boolean {
    return this.map.has(key);
  }

  /** The value, marked most recently used. */
  get(key: string): V | undefined {
    const hit = this.map.get(key);
    if (!hit) {
      return undefined;
    }
    this.map.delete(key);
    this.map.set(key, hit);
    return hit.value;
  }

  /** The value without touching recency. */
  peek(key: string): V | undefined {
    return this.map.get(key)?.value;
  }

  set(key: string, value: V, bytes: number): void {
    this.delete(key);
    this.map.set(key, { value, bytes });
    this.total += bytes;
    this.trim();
  }

  delete(key: string): boolean {
    const hit = this.map.get(key);
    if (!hit) {
      return false;
    }
    this.map.delete(key);
    this.total -= hit.bytes;
    this.onEvict(key, hit.value);
    return true;
  }

  /** Oldest first. */
  keys(): IterableIterator<string> {
    return this.map.keys();
  }

  entries(): IterableIterator<[string, V]> {
    const it = this.map.entries();
    return (function* () {
      for (const [k, v] of it) {
        yield [k, v.value] as [string, V];
      }
    })();
  }

  /** Evict least recently used values until the budget holds. */
  trim(): void {
    const budget = this.budget();
    for (const key of this.map.keys()) {
      if (this.total <= budget) {
        return;
      }
      this.delete(key);
    }
  }

  clear(): void {
    for (const key of [...this.map.keys()]) {
      this.delete(key);
    }
  }
}

/** How long a failed fetch (other than a retry or 404) is held back before a request may try it again. */
export const FAILED_FETCH_BACKOFF_MS = 5000;

/** How long a tile that 404'd or came back short is skipped when its key does not become ready again. */
export const MISSING_TILE_RETRY_MS = 30_000;

/** How to treat a failed waveform fetch. */
export type FetchFailure =
  | { kind: "retry"; afterMs: number }
  | { kind: "missing" }
  | { kind: "stale" }
  | { kind: "drop" };

/**
 * 429, or a 503 that carries `Retry-After` (the host's busy PCM decoder),
 * re-queues after `Retry-After` (1 s for a 429 without one); a 503 without it
 * is dropped like any other failure. 404 means the key or ref is gone; 409
 * means the PCM key is stale; anything else is dropped: the data is held
 * back for `FAILED_FETCH_BACKOFF_MS`, then the next request tries again.
 */
export function classifyFetchFailure(err: unknown): FetchFailure {
  if (!(err instanceof WaveformFetchError)) {
    return { kind: "drop" };
  }
  if (
    err.status === 429 ||
    (err.status === 503 && err.retryAfterSec !== null)
  ) {
    return { kind: "retry", afterMs: (err.retryAfterSec ?? 1) * 1000 };
  }
  if (err.status === 404) {
    return { kind: "missing" };
  }
  if (err.status === 409) {
    return { kind: "stale" };
  }
  return { kind: "drop" };
}

/** How long to hold a failed fetch back: a retry's Retry-After (429, or a busy 503), otherwise FAILED_FETCH_BACKOFF_MS. */
export function holdBackMs(failure: FetchFailure): number {
  return failure.kind === "retry" ? failure.afterMs : FAILED_FETCH_BACKOFF_MS;
}
