import { describe, expect, it } from "vitest";
import {
  measured,
  unavailable,
  type WorkloadSample,
} from "./editorProfileReport";
import {
  aggregateSoakLongTasks,
  buildSoakSummary,
  computeMemoryGrowth,
  DEFAULT_SOAK_DURATION_SEC,
  DEFAULT_SOAK_THRESHOLDS,
  evaluateSoakSummary,
  parseSoakDurationSec,
  RECOMMENDED_SOAK_DURATION_SEC,
  type SoakMemorySample,
  type SoakSummary,
  soakMemorySampleIntervalSec,
  soakTestTimeoutMs,
} from "./soakHarness";

function sampleMemory(
  label: string,
  elapsedMs: number,
  heapBytes: number,
  domNodes: number,
): SoakMemorySample {
  return { label, elapsedMs, gcMs: 12, heapBytes, domNodes };
}

function healthySummary(overrides: Partial<SoakSummary> = {}): SoakSummary {
  return {
    durationTargetSec: 15,
    elapsedSec: 16.2,
    cyclesCompleted: 3,
    pageErrors: 0,
    crashes: 0,
    maxHeartbeatMs: 42,
    memorySamples: [
      sampleMemory("soak-start", 0, 50_000_000, 1200),
      sampleMemory("soak-cycle-2", 8_000, 52_000_000, 1215),
      sampleMemory("soak-end", 16_200, 53_000_000, 1210),
    ],
    heapGrowthBytes: 3_000_000,
    domGrowthNodes: 10,
    longTasks: { supported: true, count: 1, totalMs: 64, maximumMs: 64 },
    ...overrides,
  };
}

describe("parseSoakDurationSec", () => {
  it("uses the 15s smoke default when unset or blank", () => {
    expect(parseSoakDurationSec(undefined)).toBe(DEFAULT_SOAK_DURATION_SEC);
    expect(parseSoakDurationSec("")).toBe(DEFAULT_SOAK_DURATION_SEC);
    expect(parseSoakDurationSec("   ")).toBe(DEFAULT_SOAK_DURATION_SEC);
  });

  it("parses valid positive durations including 1800s", () => {
    expect(parseSoakDurationSec("15")).toBe(15);
    expect(parseSoakDurationSec("1800")).toBe(RECOMMENDED_SOAK_DURATION_SEC);
    expect(parseSoakDurationSec(" 42.5 ")).toBe(42.5);
  });

  it("rejects zero, negative, and non-numeric durations", () => {
    for (const raw of ["0", "-10", "abc", "NaN", "Infinity", "-Infinity"]) {
      expect(() => parseSoakDurationSec(raw)).toThrow(/DAW_SOAK_DURATION_SEC/);
    }
  });
});

describe("soak timing helpers", () => {
  it("scales Playwright timeout past long soak durations", () => {
    expect(soakTestTimeoutMs(15)).toBe(30 * 60_000);
    expect(soakTestTimeoutMs(1800)).toBe(40 * 60_000);
  });

  it("scales periodic memory sample interval between 5s and 60s", () => {
    expect(soakMemorySampleIntervalSec(15)).toBe(5);
    expect(soakMemorySampleIntervalSec(90)).toBe(30);
    expect(soakMemorySampleIntervalSec(1800)).toBe(60);
  });
});

describe("computeMemoryGrowth and buildSoakSummary", () => {
  it("computes clamped non-negative heap and DOM growth from first to last checkpoint", () => {
    expect(computeMemoryGrowth([])).toEqual({
      heapGrowthBytes: 0,
      domGrowthNodes: 0,
    });
    expect(
      computeMemoryGrowth([sampleMemory("only", 0, 50_000_000, 1000)]),
    ).toEqual({ heapGrowthBytes: 0, domGrowthNodes: 0 });
    expect(
      computeMemoryGrowth([
        sampleMemory("start", 0, 50_000_000, 1000),
        sampleMemory("end", 15_000, 48_000_000, 995),
      ]),
    ).toEqual({ heapGrowthBytes: 0, domGrowthNodes: 0 });
    expect(
      computeMemoryGrowth([
        sampleMemory("start", 0, 50_000_000, 1000),
        sampleMemory("end", 15_000, 56_000_000, 1042),
      ]),
    ).toEqual({ heapGrowthBytes: 6_000_000, domGrowthNodes: 42 });
  });

  it("aggregates long tasks only across measured soak samples", () => {
    const samples = [
      {
        id: "other",
        longTasks: measured({ count: 5, totalMs: 500, maximumMs: 200 }, "cdp"),
      },
      {
        id: "soak",
        longTasks: measured({ count: 1, totalMs: 60, maximumMs: 60 }, "obs"),
      },
      {
        id: "soak",
        longTasks: unavailable("unsupported"),
      },
      {
        id: "soak",
        longTasks: measured({ count: 2, totalMs: 140, maximumMs: 85 }, "obs"),
      },
    ] as unknown as Pick<WorkloadSample, "id" | "longTasks">[];

    expect(aggregateSoakLongTasks(samples)).toEqual({
      supported: true,
      count: 3,
      totalMs: 200,
      maximumMs: 85,
    });
    expect(aggregateSoakLongTasks([])).toEqual({
      supported: false,
      count: 0,
      totalMs: 0,
      maximumMs: 0,
    });
  });

  it("builds summary with derived memory growth", () => {
    const summary = buildSoakSummary({
      durationTargetSec: 15,
      elapsedSec: 15.8,
      cyclesCompleted: 4,
      pageErrors: 0,
      crashes: 0,
      maxHeartbeatMs: 28,
      memorySamples: [
        sampleMemory("soak-start", 0, 40_000_000, 1000),
        sampleMemory("soak-end", 15_800, 44_000_000, 1020),
      ],
      longTasks: { supported: true, count: 0, totalMs: 0, maximumMs: 0 },
    });
    expect(summary.heapGrowthBytes).toBe(4_000_000);
    expect(summary.domGrowthNodes).toBe(20);
  });
});

describe("evaluateSoakSummary", () => {
  it("passes when all stability criteria hold", () => {
    expect(evaluateSoakSummary(healthySummary())).toEqual({
      passed: true,
      failures: [],
    });
  });

  it("rejects crashes, page errors, zero cycles, stalled heartbeats, and missing memory samples", () => {
    expect(evaluateSoakSummary(healthySummary({ crashes: 1 }))).toEqual({
      passed: false,
      failures: ["crashes must be 0, got 1"],
    });
    expect(evaluateSoakSummary(healthySummary({ pageErrors: 2 }))).toEqual({
      passed: false,
      failures: ["pageErrors must be 0, got 2"],
    });
    expect(evaluateSoakSummary(healthySummary({ cyclesCompleted: 0 }))).toEqual(
      {
        passed: false,
        failures: ["cyclesCompleted must be >= 1, got 0"],
      },
    );
    expect(
      evaluateSoakSummary(
        healthySummary({
          maxHeartbeatMs: DEFAULT_SOAK_THRESHOLDS.maxHeartbeatMs,
        }),
      ),
    ).toEqual({
      passed: false,
      failures: [
        `maxHeartbeatMs (${DEFAULT_SOAK_THRESHOLDS.maxHeartbeatMs}) must be < ${DEFAULT_SOAK_THRESHOLDS.maxHeartbeatMs}`,
      ],
    });
    expect(evaluateSoakSummary(healthySummary({ elapsedSec: 12 }))).toEqual({
      passed: false,
      failures: ["elapsedSec (12) did not reach durationTargetSec (15)"],
    });
    expect(
      evaluateSoakSummary(
        healthySummary({
          memorySamples: [sampleMemory("soak-start", 0, 50_000_000, 1200)],
        }),
      ),
    ).toEqual({
      passed: false,
      failures: [
        "memorySamples must contain at least start and end checkpoints, got 1",
      ],
    });
  });

  it("rejects unbounded heap and DOM growth", () => {
    const overHeap = DEFAULT_SOAK_THRESHOLDS.maxHeapGrowthBytes + 1;
    const overDom = DEFAULT_SOAK_THRESHOLDS.maxDomGrowthNodes + 1;
    const result = evaluateSoakSummary(
      healthySummary({
        heapGrowthBytes: overHeap,
        domGrowthNodes: overDom,
      }),
    );
    expect(result.passed).toBe(false);
    expect(result.failures).toHaveLength(2);
    expect(result.failures[0]).toContain("heapGrowthBytes");
    expect(result.failures[1]).toContain("domGrowthNodes");
  });
});
