import type { WorkloadSample } from "./editorProfileReport";

export const DEFAULT_SOAK_DURATION_SEC = 15;
export const RECOMMENDED_SOAK_DURATION_SEC = 1800;

export const DEFAULT_SOAK_THRESHOLDS = {
  maxHeartbeatMs: 5_000,
  maxHeapGrowthBytes: 128 * 1024 * 1024,
  maxDomGrowthNodes: 500,
} as const;

export type SoakThresholds = {
  maxHeartbeatMs: number;
  maxHeapGrowthBytes: number;
  maxDomGrowthNodes: number;
};

export type SoakMemorySample = {
  label: string;
  elapsedMs: number;
  gcMs: number;
  domNodes: number;
  heapBytes: number;
};

export type SoakLongTasksSummary = {
  supported: boolean;
  count: number;
  totalMs: number;
  maximumMs: number;
};

export type SoakSummary = {
  durationTargetSec: number;
  elapsedSec: number;
  cyclesCompleted: number;
  pageErrors: number;
  crashes: number;
  maxHeartbeatMs: number;
  memorySamples: SoakMemorySample[];
  heapGrowthBytes: number;
  domGrowthNodes: number;
  longTasks: SoakLongTasksSummary;
};

export type SoakEvaluation = {
  passed: boolean;
  failures: string[];
};

/**
 * Parse and validate `DAW_SOAK_DURATION_SEC` (or `--duration-sec`).
 * Empty or unset values fall back to `defaultSec` (15 s smoke run).
 */
export function parseSoakDurationSec(
  raw: string | undefined,
  defaultSec = DEFAULT_SOAK_DURATION_SEC,
): number {
  if (raw === undefined) return defaultSec;
  const trimmed = raw.trim();
  if (trimmed === "") return defaultSec;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    throw new Error(
      `DAW_SOAK_DURATION_SEC must be a positive finite number of seconds, got "${raw}"`,
    );
  }
  return parsed;
}

/** Scale Playwright test timeout above the configured soak duration plus setup/teardown headroom. */
export function soakTestTimeoutMs(durationSec: number): number {
  return Math.max(30 * 60_000, Math.ceil(durationSec * 1000) + 10 * 60_000);
}

/** Choose a periodic post-GC memory checkpoint interval scaled to the target duration. */
export function soakMemorySampleIntervalSec(durationSec: number): number {
  return Math.min(60, Math.max(5, Math.floor(durationSec / 3)));
}

/** Non-negative delta between the first and last post-GC memory checkpoints. */
export function computeMemoryGrowth(samples: readonly SoakMemorySample[]): {
  heapGrowthBytes: number;
  domGrowthNodes: number;
} {
  if (samples.length < 2) {
    return { heapGrowthBytes: 0, domGrowthNodes: 0 };
  }
  const first = samples[0];
  const last = samples[samples.length - 1];
  if (!first || !last) {
    return { heapGrowthBytes: 0, domGrowthNodes: 0 };
  }
  return {
    heapGrowthBytes: Math.max(0, last.heapBytes - first.heapBytes),
    domGrowthNodes: Math.max(0, last.domNodes - first.domNodes),
  };
}

/** Aggregate long-task metrics across recorded `soak` cycle samples. */
export function aggregateSoakLongTasks(
  samples: readonly Pick<WorkloadSample, "id" | "longTasks">[],
): SoakLongTasksSummary {
  let supported = false;
  let count = 0;
  let totalMs = 0;
  let maximumMs = 0;
  for (const sample of samples) {
    if (sample.id !== "soak") continue;
    if (sample.longTasks.status !== "measured") continue;
    supported = true;
    count += sample.longTasks.value.count;
    totalMs += sample.longTasks.value.totalMs;
    maximumMs = Math.max(maximumMs, sample.longTasks.value.maximumMs);
  }
  return { supported, count, totalMs, maximumMs };
}

export function buildSoakSummary(input: {
  durationTargetSec: number;
  elapsedSec: number;
  cyclesCompleted: number;
  pageErrors: number;
  crashes: number;
  maxHeartbeatMs: number;
  memorySamples: readonly SoakMemorySample[];
  longTasks: SoakLongTasksSummary;
}): SoakSummary {
  const { heapGrowthBytes, domGrowthNodes } = computeMemoryGrowth(
    input.memorySamples,
  );
  return {
    durationTargetSec: input.durationTargetSec,
    elapsedSec: input.elapsedSec,
    cyclesCompleted: input.cyclesCompleted,
    pageErrors: input.pageErrors,
    crashes: input.crashes,
    maxHeartbeatMs: input.maxHeartbeatMs,
    memorySamples: [...input.memorySamples],
    heapGrowthBytes,
    domGrowthNodes,
    longTasks: input.longTasks,
  };
}

/** Validate stability assertions on a completed soak summary. */
export function evaluateSoakSummary(
  summary: SoakSummary,
  thresholds: SoakThresholds = DEFAULT_SOAK_THRESHOLDS,
): SoakEvaluation {
  const failures: string[] = [];
  if (summary.crashes !== 0) {
    failures.push(`crashes must be 0, got ${summary.crashes}`);
  }
  if (summary.pageErrors !== 0) {
    failures.push(`pageErrors must be 0, got ${summary.pageErrors}`);
  }
  if (
    !Number.isInteger(summary.cyclesCompleted) ||
    summary.cyclesCompleted < 1
  ) {
    failures.push(
      `cyclesCompleted must be >= 1, got ${summary.cyclesCompleted}`,
    );
  }
  if (
    !Number.isFinite(summary.elapsedSec) ||
    summary.elapsedSec < summary.durationTargetSec
  ) {
    failures.push(
      `elapsedSec (${summary.elapsedSec}) did not reach durationTargetSec (${summary.durationTargetSec})`,
    );
  }
  if (
    !Number.isFinite(summary.maxHeartbeatMs) ||
    summary.maxHeartbeatMs < 0 ||
    summary.maxHeartbeatMs >= thresholds.maxHeartbeatMs
  ) {
    failures.push(
      `maxHeartbeatMs (${summary.maxHeartbeatMs}) must be < ${thresholds.maxHeartbeatMs}`,
    );
  }
  if (summary.memorySamples.length < 2) {
    failures.push(
      `memorySamples must contain at least start and end checkpoints, got ${summary.memorySamples.length}`,
    );
  }
  if (
    !Number.isFinite(summary.heapGrowthBytes) ||
    summary.heapGrowthBytes < 0 ||
    summary.heapGrowthBytes > thresholds.maxHeapGrowthBytes
  ) {
    failures.push(
      `heapGrowthBytes (${summary.heapGrowthBytes}) exceeded limit (${thresholds.maxHeapGrowthBytes})`,
    );
  }
  if (
    !Number.isFinite(summary.domGrowthNodes) ||
    summary.domGrowthNodes < 0 ||
    summary.domGrowthNodes > thresholds.maxDomGrowthNodes
  ) {
    failures.push(
      `domGrowthNodes (${summary.domGrowthNodes}) exceeded limit (${thresholds.maxDomGrowthNodes})`,
    );
  }
  return {
    passed: failures.length === 0,
    failures,
  };
}
