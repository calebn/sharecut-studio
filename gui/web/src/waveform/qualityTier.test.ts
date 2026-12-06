import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getWaveformQualityTier,
  isBelowHardwareFloor,
  LongTaskPressureTracker,
  PRESSURE_COOLDOWN_MS,
  recordLongTaskForTests,
  resetWaveformQualityTierForTests,
  setHardwareEnvironmentForTests,
  subscribeWaveformQualityTier,
  useWaveformQualityTier,
} from "./qualityTier";

describe("isBelowHardwareFloor", () => {
  it("flags machines below 4 CPU cores or 8 GB RAM", () => {
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 2, deviceMemory: 8 }),
    ).toBe(true);
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 3, deviceMemory: 16 }),
    ).toBe(true);
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 4, deviceMemory: 4 }),
    ).toBe(true);
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 8, deviceMemory: 2 }),
    ).toBe(true);
    expect(isBelowHardwareFloor({ deviceMemory: 4 })).toBe(true);
    expect(isBelowHardwareFloor({ hardwareConcurrency: 1 })).toBe(true);
  });

  it("keeps exact floor, above-floor, and unknown environments in standard", () => {
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 4, deviceMemory: 8 }),
    ).toBe(false);
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 8, deviceMemory: 16 }),
    ).toBe(false);
    expect(isBelowHardwareFloor({ hardwareConcurrency: 4 })).toBe(false);
    expect(isBelowHardwareFloor({})).toBe(false);
    expect(
      isBelowHardwareFloor({
        hardwareConcurrency: null,
        deviceMemory: undefined,
      }),
    ).toBe(false);
    expect(
      isBelowHardwareFloor({ hardwareConcurrency: 0, deviceMemory: -1 }),
    ).toBe(false);
    expect(
      isBelowHardwareFloor({
        hardwareConcurrency: Number.NaN,
        deviceMemory: Number.POSITIVE_INFINITY,
      }),
    ).toBe(false);
  });

  it("reads navigator hints when no environment object is passed", () => {
    vi.stubGlobal("navigator", { hardwareConcurrency: 2, deviceMemory: 8 });
    expect(isBelowHardwareFloor()).toBe(true);

    vi.stubGlobal("navigator", { hardwareConcurrency: 4, deviceMemory: 8 });
    expect(isBelowHardwareFloor()).toBe(false);

    vi.unstubAllGlobals();
  });
});

describe("LongTaskPressureTracker", () => {
  it("ignores sub-50ms tasks and stays standard below 4 tasks or 600ms total", () => {
    const tracker = new LongTaskPressureTracker();
    // Sub-50ms tasks never count.
    for (let i = 0; i < 20; i += 1) {
      expect(tracker.record(49, i * 100)).toBe("standard");
    }
    // 3 tasks totaling 900ms is fewer than 4 tasks.
    expect(tracker.record(300, 1000)).toBe("standard");
    expect(tracker.record(300, 1500)).toBe("standard");
    expect(tracker.record(300, 2000)).toBe("standard");

    // Reset and check 4 tasks totaling 599ms (< 600ms).
    tracker.reset();
    expect(tracker.record(150, 1000)).toBe("standard");
    expect(tracker.record(150, 1200)).toBe("standard");
    expect(tracker.record(150, 1400)).toBe("standard");
    expect(tracker.record(149, 1600)).toBe("standard");
  });

  it("prunes tasks outside the 5,000 ms sliding window", () => {
    const tracker = new LongTaskPressureTracker();
    expect(tracker.record(200, 0)).toBe("standard");
    expect(tracker.record(200, 1000)).toBe("standard");
    expect(tracker.record(200, 2000)).toBe("standard");
    // At t = 5,001 ms, the t = 0 sample has aged out (only 3 tasks remain).
    expect(tracker.record(200, 5001)).toBe("standard");
    // A 4th task inside [1000, 6000] crosses both 4 tasks and 600ms.
    expect(tracker.record(200, 5500)).toBe("lite");
  });

  it("escalates on >= 4 tasks / >= 600ms in 5s and cools down after 30s without long tasks", () => {
    const tracker = new LongTaskPressureTracker();
    expect(tracker.record(150, 1000)).toBe("standard");
    expect(tracker.record(150, 1500)).toBe("standard");
    expect(tracker.record(150, 2000)).toBe("standard");
    expect(tracker.record(150, 2500)).toBe("lite");

    expect(tracker.advance(2500 + PRESSURE_COOLDOWN_MS - 1)).toBe("lite");
    // A new long task at 10,000 ms extends cooldown to 40,000 ms.
    expect(tracker.record(60, 10_000)).toBe("lite");
    expect(tracker.advance(39_999)).toBe("lite");
    expect(tracker.advance(40_000)).toBe("standard");
  });

  it("never drops below lite when the host is below the hardware floor", () => {
    const tracker = new LongTaskPressureTracker({ belowHardwareFloor: true });
    expect(tracker.tier).toBe("lite");
    expect(tracker.record(200, 1000)).toBe("lite");
    expect(tracker.record(200, 1200)).toBe("lite");
    expect(tracker.record(200, 1400)).toBe("lite");
    expect(tracker.record(200, 1600)).toBe("lite");
    expect(tracker.advance(100_000)).toBe("lite");
  });
});

describe("qualityTier live store & PerformanceObserver", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    resetWaveformQualityTierForTests();
  });

  it("does not throw when PerformanceObserver is missing or lacks longtask", () => {
    vi.stubGlobal("PerformanceObserver", undefined);
    const listener = vi.fn();
    const off = subscribeWaveformQualityTier(listener);
    expect(getWaveformQualityTier()).toBe("standard");
    off();

    class NoLongTaskObserver {
      static supportedEntryTypes = ["mark", "measure"];
      observe = vi.fn(() => {
        throw new Error("unsupported");
      });
      disconnect = vi.fn();
    }
    vi.stubGlobal("PerformanceObserver", NoLongTaskObserver);
    const off2 = subscribeWaveformQualityTier(listener);
    expect(getWaveformQualityTier()).toBe("standard");
    off2();
  });

  it("lazily attaches PerformanceObserver on subscribe and recovers after 30s cooldown", () => {
    vi.useFakeTimers({ now: 0 });
    let capturedCallback:
      | ((list: PerformanceObserverEntryList) => void)
      | null = null;
    const observe = vi.fn();
    const disconnect = vi.fn();
    let constructed = 0;

    class FakePerformanceObserver {
      static supportedEntryTypes = ["longtask"];
      constructor(cb: (list: PerformanceObserverEntryList) => void) {
        constructed += 1;
        capturedCallback = cb;
      }
      observe = observe;
      disconnect = disconnect;
    }
    vi.stubGlobal("PerformanceObserver", FakePerformanceObserver);

    expect(constructed).toBe(0);
    const onChange = vi.fn();
    const off = subscribeWaveformQualityTier(onChange);
    expect(constructed).toBe(1);
    expect(observe).toHaveBeenCalledWith({ entryTypes: ["longtask"] });
    expect(getWaveformQualityTier()).toBe("standard");

    const fireEntries = (
      entries: { duration: number; startTime: number }[],
    ) => {
      capturedCallback?.({
        getEntries: () => entries as PerformanceEntryList,
      } as PerformanceObserverEntryList);
    };

    fireEntries([
      { duration: 150, startTime: 100 },
      { duration: 150, startTime: 200 },
      { duration: 150, startTime: 300 },
      { duration: 150, startTime: 400 },
    ]);
    expect(getWaveformQualityTier()).toBe("lite");
    expect(onChange).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(PRESSURE_COOLDOWN_MS - 1);
    expect(getWaveformQualityTier()).toBe("lite");

    vi.advanceTimersByTime(500);
    expect(getWaveformQualityTier()).toBe("standard");
    expect(onChange).toHaveBeenCalledTimes(2);

    off();
    resetWaveformQualityTierForTests();
    expect(disconnect).toHaveBeenCalledOnce();
  });

  it("updates React subscribers via useWaveformQualityTier", () => {
    vi.useFakeTimers({ now: 0 });
    const { result } = renderHook(() => useWaveformQualityTier());
    expect(result.current).toBe("standard");

    act(() => {
      setHardwareEnvironmentForTests({ hardwareConcurrency: 2 });
    });
    expect(result.current).toBe("lite");

    act(() => {
      setHardwareEnvironmentForTests({
        hardwareConcurrency: 8,
        deviceMemory: 16,
      });
    });
    expect(result.current).toBe("standard");

    act(() => {
      recordLongTaskForTests(200, 100);
      recordLongTaskForTests(200, 200);
      recordLongTaskForTests(200, 300);
      recordLongTaskForTests(200, 400);
    });
    expect(result.current).toBe("lite");

    act(() => {
      vi.advanceTimersByTime(PRESSURE_COOLDOWN_MS + 500);
    });
    expect(result.current).toBe("standard");
  });
});
