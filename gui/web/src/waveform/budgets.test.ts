import { afterEach, describe, expect, it, vi } from "vitest";
import { WaveformFetchError } from "../api";
import { useDawStore } from "../state/dawStore";
import {
  ByteLru,
  classifyFetchFailure,
  FAILED_FETCH_BACKOFF_MS,
  FetchGate,
  fetchLimit,
  holdBackMs,
  RASTER_JOBS_OUTSTANDING,
  RASTER_JOBS_OUTSTANDING_LITE,
  rasterJobsLimit,
  trimOnShellChange,
  WAVEFORM_BUDGETS,
  waveformBudget,
} from "./budgets";
import {
  resetWaveformQualityTierForTests,
  setHardwareEnvironmentForTests,
} from "./qualityTier";

describe("waveform budgets", () => {
  afterEach(() => {
    useDawStore.getState().setShellBreakpoint("desktop");
    resetWaveformQualityTierForTests();
  });

  it("re-trims registered caches when the shell changes", () => {
    const cache = { trim: vi.fn() };
    const stop = trimOnShellChange(cache);
    try {
      useDawStore.getState().setShellBreakpoint("phone");
      expect(cache.trim).toHaveBeenCalledOnce();
      useDawStore.getState().setShellBreakpoint("phone");
      expect(cache.trim).toHaveBeenCalledOnce();
      stop();
      useDawStore.getState().setShellBreakpoint("desktop");
      expect(cache.trim).toHaveBeenCalledOnce();
    } finally {
      stop();
    }
  });

  it("uses the phone budgets on the phone shell", () => {
    expect(waveformBudget()).toBe(WAVEFORM_BUDGETS.desktop);
    useDawStore.getState().setShellBreakpoint("phone");
    expect(waveformBudget()).toBe(WAVEFORM_BUDGETS.phone);
    expect(WAVEFORM_BUDGETS.phone.bitmapBytes).toBe(48 * 1024 * 1024);
  });

  it("allows 4 host fetches and 3 guest fetches", () => {
    expect(fetchLimit("/tmp/p.json")).toBe(4);
    expect(fetchLimit("share:tok")).toBe(3);
  });

  it("uses compact budgets and halved concurrency in lite mode", () => {
    expect(waveformBudget("desktop", "standard")).toBe(
      WAVEFORM_BUDGETS.desktop,
    );
    expect(waveformBudget("desktop", "lite")).toBe(WAVEFORM_BUDGETS.phone);
    expect(waveformBudget("tablet", "lite")).toBe(WAVEFORM_BUDGETS.phone);
    expect(fetchLimit("/tmp/p.json", "lite")).toBe(2);
    expect(fetchLimit("share:tok", "lite")).toBe(2);
    expect(rasterJobsLimit("standard")).toBe(RASTER_JOBS_OUTSTANDING);
    expect(rasterJobsLimit("lite")).toBe(RASTER_JOBS_OUTSTANDING_LITE);
    expect(rasterJobsLimit("lite")).toBe(2);

    const cache = { trim: vi.fn() };
    const stop = trimOnShellChange(cache);
    try {
      setHardwareEnvironmentForTests({ hardwareConcurrency: 2 });
      expect(cache.trim).toHaveBeenCalledOnce();
      expect(waveformBudget()).toBe(WAVEFORM_BUDGETS.phone);
      expect(fetchLimit("/tmp/p.json")).toBe(2);
      expect(fetchLimit("share:tok")).toBe(2);
      expect(rasterJobsLimit()).toBe(2);
    } finally {
      stop();
    }
  });
});

describe("FetchGate", () => {
  it("caps slots and wakes waiters on release", () => {
    const gate = new FetchGate();
    const wake = vi.fn();
    const off = gate.onRelease(wake);
    expect(gate.tryAcquire(2)).toBe(true);
    expect(gate.tryAcquire(2)).toBe(true);
    expect(gate.tryAcquire(2)).toBe(false);
    gate.release();
    expect(wake).toHaveBeenCalledOnce();
    expect(gate.active).toBe(1);
    off();
    gate.release();
    gate.release();
    expect(wake).toHaveBeenCalledOnce();
    expect(gate.active).toBe(0);
  });

  it("keeps waking waiters after one throws", () => {
    const deferred: (() => void)[] = [];
    const spy = vi
      .spyOn(globalThis, "queueMicrotask")
      .mockImplementation((fn) => {
        deferred.push(fn);
      });
    const gate = new FetchGate();
    const after = vi.fn();
    gate.onRelease(() => {
      throw new Error("boom");
    });
    gate.onRelease(after);
    gate.tryAcquire(1);
    gate.release();
    spy.mockRestore();
    expect(after).toHaveBeenCalledOnce();
    expect(gate.active).toBe(0);
    expect(() => deferred[0]!()).toThrow("boom");
  });
});

describe("ByteLru", () => {
  it("evicts least recently used values past the budget", () => {
    const evicted: string[] = [];
    const lru = new ByteLru<number>(
      () => 10,
      (key) => evicted.push(key),
    );
    lru.set("a", 1, 4);
    lru.set("b", 2, 4);
    expect(lru.get("a")).toBe(1);
    lru.set("c", 3, 4);
    expect(evicted).toEqual(["b"]);
    expect(lru.has("a")).toBe(true);
    expect(lru.bytes).toBe(8);
    expect([...lru.keys()]).toEqual(["a", "c"]);
    expect(lru.peek("a")).toBe(1);
    expect([...lru.entries()].map(([k]) => k)).toEqual(["a", "c"]);
    lru.set("a", 5, 2);
    expect(lru.bytes).toBe(6);
    lru.clear();
    expect(lru.size).toBe(0);
    expect(evicted).toEqual(["b", "a", "c", "a"]);
  });
});

describe("classifyFetchFailure", () => {
  it("retries 429 after Retry-After and names 404 and 409", () => {
    expect(classifyFetchFailure(new WaveformFetchError(429, 3))).toEqual({
      kind: "retry",
      afterMs: 3000,
    });
    expect(classifyFetchFailure(new WaveformFetchError(429, null))).toEqual({
      kind: "retry",
      afterMs: 1000,
    });
    expect(classifyFetchFailure(new WaveformFetchError(404, null)).kind).toBe(
      "missing",
    );
    expect(classifyFetchFailure(new WaveformFetchError(409, null)).kind).toBe(
      "stale",
    );
    expect(classifyFetchFailure(new WaveformFetchError(500, null)).kind).toBe(
      "drop",
    );
    expect(classifyFetchFailure(new Error("offline")).kind).toBe("drop");
  });

  it("retries a 503 only when it carries Retry-After", () => {
    expect(classifyFetchFailure(new WaveformFetchError(503, 2))).toEqual({
      kind: "retry",
      afterMs: 2000,
    });
    expect(classifyFetchFailure(new WaveformFetchError(503, 0))).toEqual({
      kind: "retry",
      afterMs: 0,
    });
    expect(classifyFetchFailure(new WaveformFetchError(503, null)).kind).toBe(
      "drop",
    );
  });

  it("holds a 429 back for Retry-After and anything else for FAILED_FETCH_BACKOFF_MS", () => {
    expect(holdBackMs({ kind: "retry", afterMs: 2000 })).toBe(2000);
    expect(holdBackMs({ kind: "drop" })).toBe(FAILED_FETCH_BACKOFF_MS);
    expect(holdBackMs({ kind: "stale" })).toBe(FAILED_FETCH_BACKOFF_MS);
  });
});
