import { useSyncExternalStore } from "react";
import { listenerSet } from "./listenerSet";

export type WaveformQualityTier = "standard" | "lite";

export const HARDWARE_FLOOR_CORES = 4;
export const HARDWARE_FLOOR_MEMORY_GB = 8;

export const LONG_TASK_MIN_DURATION_MS = 50;
export const PRESSURE_WINDOW_MS = 5_000;
export const PRESSURE_MIN_TASKS = 4;
export const PRESSURE_MIN_TOTAL_MS = 600;
export const PRESSURE_COOLDOWN_MS = 30_000;

export type HardwareEnvironment = {
  hardwareConcurrency?: number | null;
  deviceMemory?: number | null;
};

type NavigatorWithMemory = Navigator & { deviceMemory?: unknown };

function isPositiveFinite(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

/** Read hardware hints exposed by the active browser environment. */
export function readBrowserHardwareEnvironment(): HardwareEnvironment {
  if (typeof navigator === "undefined") {
    return {};
  }
  const nav = navigator as NavigatorWithMemory;
  return {
    hardwareConcurrency:
      typeof nav.hardwareConcurrency === "number"
        ? nav.hardwareConcurrency
        : undefined,
    deviceMemory:
      typeof nav.deviceMemory === "number" ? nav.deviceMemory : undefined,
  };
}

/**
 * True when the host falls below #4461's 4-core CPU / 8 GB RAM floor.
 * Absent or unknown values do not trigger `"lite"` mode on their own.
 */
export function isBelowHardwareFloor(
  env: HardwareEnvironment = readBrowserHardwareEnvironment(),
): boolean {
  if (
    isPositiveFinite(env.hardwareConcurrency) &&
    env.hardwareConcurrency < HARDWARE_FLOOR_CORES
  ) {
    return true;
  }
  if (
    isPositiveFinite(env.deviceMemory) &&
    env.deviceMemory < HARDWARE_FLOOR_MEMORY_GB
  ) {
    return true;
  }
  return false;
}

type LongTaskSample = {
  atMs: number;
  durationMs: number;
};

export type LongTaskPressureOptions = {
  belowHardwareFloor?: boolean;
};

/**
 * Sliding-window main-thread long-task tracker with cool-down hysteresis.
 * Escalates to `"lite"` when at least 4 long tasks (>= 50 ms each) accumulate
 * >= 600 ms within a 5,000 ms window, and holds `"lite"` for at least
 * 30,000 ms without new long tasks before stepping back down to `"standard"`.
 */
export class LongTaskPressureTracker {
  private readonly samples: LongTaskSample[] = [];
  private belowFloor: boolean;
  private pressureLite = false;
  private lastLongTaskAtMs: number | null = null;

  constructor(options: LongTaskPressureOptions = {}) {
    this.belowFloor = options.belowHardwareFloor ?? false;
  }

  get tier(): WaveformQualityTier {
    return this.belowFloor || this.pressureLite ? "lite" : "standard";
  }

  get isBelowFloor(): boolean {
    return this.belowFloor;
  }

  get isPressureElevated(): boolean {
    return this.pressureLite;
  }

  /** Remaining ms until pressure cool-down completes (0 when inactive). */
  cooldownRemainingMs(nowMs: number): number {
    if (!this.pressureLite || this.lastLongTaskAtMs === null) {
      return 0;
    }
    return Math.max(0, this.lastLongTaskAtMs + PRESSURE_COOLDOWN_MS - nowMs);
  }

  setBelowHardwareFloor(below: boolean): WaveformQualityTier {
    this.belowFloor = below;
    return this.tier;
  }

  /** Step down from pressure-induced `"lite"` once the quiet cool-down passes. */
  advance(nowMs: number): WaveformQualityTier {
    if (!Number.isFinite(nowMs)) {
      return this.tier;
    }
    if (
      this.pressureLite &&
      this.lastLongTaskAtMs !== null &&
      nowMs - this.lastLongTaskAtMs >= PRESSURE_COOLDOWN_MS
    ) {
      this.pressureLite = false;
      this.prune(nowMs);
    }
    return this.tier;
  }

  /** Record a task observed at `atMs`; tasks under 50 ms are ignored. */
  record(durationMs: number, atMs: number): WaveformQualityTier {
    if (
      !Number.isFinite(durationMs) ||
      !Number.isFinite(atMs) ||
      durationMs < LONG_TASK_MIN_DURATION_MS
    ) {
      return this.tier;
    }
    this.advance(atMs);

    this.lastLongTaskAtMs =
      this.lastLongTaskAtMs === null
        ? atMs
        : Math.max(this.lastLongTaskAtMs, atMs);

    this.samples.push({ atMs, durationMs });
    this.prune(this.lastLongTaskAtMs);

    if (!this.pressureLite && this.samples.length >= PRESSURE_MIN_TASKS) {
      let totalMs = 0;
      for (const sample of this.samples) {
        totalMs += sample.durationMs;
      }
      if (totalMs >= PRESSURE_MIN_TOTAL_MS) {
        this.pressureLite = true;
      }
    }
    return this.tier;
  }

  reset(belowHardwareFloor = this.belowFloor): void {
    this.samples.length = 0;
    this.pressureLite = false;
    this.lastLongTaskAtMs = null;
    this.belowFloor = belowHardwareFloor;
  }

  private prune(nowMs: number): void {
    const cutoff = nowMs - PRESSURE_WINDOW_MS;
    let keep = 0;
    for (let i = 0; i < this.samples.length; i += 1) {
      const sample = this.samples[i];
      if (sample !== undefined && sample.atMs >= cutoff) {
        this.samples[keep] = sample;
        keep += 1;
      }
    }
    this.samples.length = keep;
  }
}

let hardwareOverride: HardwareEnvironment | null = null;
const tracker = new LongTaskPressureTracker();
const listeners = listenerSet();
const passiveListeners = listenerSet();
let observer: PerformanceObserver | null = null;
let cooldownTimer: ReturnType<typeof setTimeout> | null = null;

function nowMs(): number {
  return typeof performance !== "undefined" &&
    typeof performance.now === "function"
    ? performance.now()
    : Date.now();
}

let cachedNavFloor: {
  concurrency: unknown;
  memory: unknown;
  belowFloor: boolean;
} | null = null;

function currentBelowFloor(): boolean {
  if (hardwareOverride !== null) {
    return isBelowHardwareFloor(hardwareOverride);
  }
  if (typeof navigator === "undefined") {
    return false;
  }
  const nav = navigator as NavigatorWithMemory;
  const concurrency = nav.hardwareConcurrency;
  const memory = nav.deviceMemory;
  if (
    cachedNavFloor !== null &&
    cachedNavFloor.concurrency === concurrency &&
    cachedNavFloor.memory === memory
  ) {
    return cachedNavFloor.belowFloor;
  }
  const belowFloor = isBelowHardwareFloor({
    hardwareConcurrency:
      typeof concurrency === "number" ? concurrency : undefined,
    deviceMemory: typeof memory === "number" ? memory : undefined,
  });
  cachedNavFloor = { concurrency, memory, belowFloor };
  return belowFloor;
}

/** Active waveform quality tier (`"lite"` below floor or under sustained pressure). */
export function getWaveformQualityTier(): WaveformQualityTier {
  return currentBelowFloor() || tracker.isPressureElevated
    ? "lite"
    : "standard";
}

function notifyTierChange(): void {
  listeners.emit();
  passiveListeners.emit();
}

function clearCooldownTimer(): void {
  if (cooldownTimer !== null) {
    clearTimeout(cooldownTimer);
    cooldownTimer = null;
  }
}

function scheduleCooldown(): void {
  clearCooldownTimer();
  if (!tracker.isPressureElevated) {
    return;
  }
  const delayMs = tracker.cooldownRemainingMs(nowMs());
  cooldownTimer = setTimeout(() => {
    cooldownTimer = null;
    const prev = getWaveformQualityTier();
    tracker.advance(nowMs());
    if (tracker.isPressureElevated) {
      scheduleCooldown();
    }
    if (getWaveformQualityTier() !== prev) {
      notifyTierChange();
    }
  }, delayMs);
}

function handleLongTask(durationMs: number, atMs: number): void {
  const prev = getWaveformQualityTier();
  tracker.record(durationMs, atMs);
  if (tracker.isPressureElevated) {
    scheduleCooldown();
  }
  if (getWaveformQualityTier() !== prev) {
    notifyTierChange();
  }
}

function supportsLongTaskObserver(): boolean {
  if (typeof PerformanceObserver === "undefined") {
    return false;
  }
  const supported = (
    PerformanceObserver as unknown as { supportedEntryTypes?: unknown }
  ).supportedEntryTypes;
  return Array.isArray(supported) && supported.includes("longtask");
}

function ensureObserver(): void {
  if (observer !== null || !supportsLongTaskObserver()) {
    return;
  }
  try {
    const obs = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const atMs = Number.isFinite(entry.startTime)
          ? entry.startTime
          : nowMs();
        handleLongTask(entry.duration, atMs);
      }
    });
    obs.observe({ entryTypes: ["longtask"] });
    observer = obs;
  } catch {
    // Ignore hosts whose supportedEntryTypes advertises longtask but rejects observe().
  }
}

/**
 * Subscribe to quality tier changes and lazily attach the long-task
 * `PerformanceObserver` when supported by the browser.
 */
export function subscribeWaveformQualityTier(listener: () => void): () => void {
  ensureObserver();
  return listeners.subscribe(listener);
}

/**
 * Internal subscription for cache-trimming without eagerly starting the
 * `PerformanceObserver` at module import time.
 */
export function onWaveformQualityTierChange(listener: () => void): () => void {
  return passiveListeners.subscribe(listener);
}

/** React hook returning the live `WaveformQualityTier`. */
export function useWaveformQualityTier(): WaveformQualityTier {
  return useSyncExternalStore(
    subscribeWaveformQualityTier,
    getWaveformQualityTier,
    getWaveformQualityTier,
  );
}

/** Override detected hardware environment for tests; pass `null` to restore. */
export function setHardwareEnvironmentForTests(
  env: HardwareEnvironment | null,
): WaveformQualityTier {
  const prev = getWaveformQualityTier();
  hardwareOverride = env;
  const next = getWaveformQualityTier();
  if (next !== prev) {
    notifyTierChange();
  }
  return next;
}

/** Inject a synthetic long task into the global monitor for tests. */
export function recordLongTaskForTests(
  durationMs: number,
  atMs = nowMs(),
): WaveformQualityTier {
  handleLongTask(durationMs, atMs);
  return getWaveformQualityTier();
}

/** Advance the global pressure cool-down clock for tests. */
export function advancePressureCooldownForTests(
  atMs = nowMs(),
): WaveformQualityTier {
  const prev = getWaveformQualityTier();
  tracker.advance(atMs);
  if (tracker.isPressureElevated) {
    scheduleCooldown();
  } else {
    clearCooldownTimer();
  }
  const next = getWaveformQualityTier();
  if (next !== prev) {
    notifyTierChange();
  }
  return next;
}

/** Disconnect observers, clear timers, and reset test overrides. */
export function resetWaveformQualityTierForTests(): void {
  observer?.disconnect();
  observer = null;
  clearCooldownTimer();
  hardwareOverride = null;
  tracker.reset(false);
}
