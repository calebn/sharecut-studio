/**
 * Live-call upload bandwidth budget and bit-debt pacer
 * (`D-video-open-segment-durable-upload`, `#7357`, `#7433`).
 *
 * - Base budget: when explicit `measuredUplinkBps` is supplied,
 *   `max(0, measuredUplinkBps - liveCallSendBitrateBps) * 0.8`. Otherwise
 *   measured from achieved upload throughput alongside the live call * 0.8
 *   (unbounded on the first part while call RTT and jitter are healthy).
 * - Halves when RTT rises > 100 ms over baseline OR jitter > 30 ms for 2 s.
 * - Grows back by 10% every 5 s while healthy (capped at 1.0).
 */

import type { MeshIceDiagnostics } from "../../utils/icePolicy";

export const LIVE_CALL_HEADROOM_FACTOR = 0.8;
export const LIVE_CALL_RTT_SPIKE_DELTA_MS = 100;
export const LIVE_CALL_JITTER_SPIKE_MS = 30;
export const LIVE_CALL_JITTER_SUSTAIN_MS = 2_000;
export const LIVE_CALL_RECOVERY_INTERVAL_MS = 5_000;
export const LIVE_CALL_RECOVERY_FACTOR = 1.1;
export const LIVE_CALL_AUDIO_BITRATE_BPS = 64_000;

export type LiveCallNetworkMetrics = {
  /** Measured uplink capacity in bits per second, or null when unknown. */
  readonly measuredUplinkBps: number | null;
  /** Outbound bitrate currently consumed by the live call (audio + live video). */
  readonly liveCallSendBitrateBps: number;
  /** Current live-call round-trip time in milliseconds, if observed. */
  readonly rttMs?: number | null;
  /** Current live-call jitter in milliseconds, if observed. */
  readonly jitterMs?: number | null;
  /** Timestamp of the latest underlying transport stats observation. */
  readonly observedAtMs?: number;
};

export type LiveCallBudgetSnapshot = {
  readonly baseBudgetBps: number | null;
  readonly effectiveBudgetBps: number | null;
  readonly multiplier: number;
  readonly baselineRttMs: number | null;
};

export type LiveCallBudgetController = {
  readonly observe: (
    metrics: LiveCallNetworkMetrics | null,
    nowMs: number,
  ) => void;
  readonly effectiveBudgetBps: (nowMs: number) => number | null;
  readonly isCongestionPaused: (nowMs: number) => boolean;
  readonly nextRecoveryInMs: (nowMs: number) => number | null;
  readonly snapshot: (nowMs: number) => LiveCallBudgetSnapshot;
};

export function createLiveCallBudgetController(): LiveCallBudgetController {
  let baseBudgetBps: number | null = null;
  let baselineRttMs: number | null = null;
  let multiplier = 1;
  let jitterHighSinceMs: number | null = null;
  let healthySinceMs: number | null = null;
  let unprobedHold = false;

  const nonNegative = (value: number | null | undefined): number | null =>
    typeof value === "number" && Number.isFinite(value) && value >= 0
      ? value
      : null;

  const applyRecovery = (nowMs: number): void => {
    if (
      multiplier >= 1 ||
      healthySinceMs === null ||
      jitterHighSinceMs !== null
    ) {
      return;
    }
    const elapsed = nowMs - healthySinceMs;
    if (elapsed < LIVE_CALL_RECOVERY_INTERVAL_MS) return;
    const steps = Math.floor(elapsed / LIVE_CALL_RECOVERY_INTERVAL_MS);
    multiplier = Math.min(1, multiplier * LIVE_CALL_RECOVERY_FACTOR ** steps);
    healthySinceMs =
      multiplier >= 1
        ? null
        : healthySinceMs + steps * LIVE_CALL_RECOVERY_INTERVAL_MS;
    unprobedHold = false;
  };

  return {
    observe(metrics, nowMs) {
      if (metrics === null) {
        baseBudgetBps = null;
        baselineRttMs = null;
        multiplier = 1;
        jitterHighSinceMs = null;
        healthySinceMs = null;
        unprobedHold = false;
        return;
      }

      const uplink = nonNegative(metrics.measuredUplinkBps);
      const liveSend = nonNegative(metrics.liveCallSendBitrateBps) ?? 0;
      baseBudgetBps =
        uplink === null
          ? null
          : Math.max(0, uplink - liveSend) * LIVE_CALL_HEADROOM_FACTOR;

      const rttMs = nonNegative(metrics.rttMs);
      const jitterMs = nonNegative(metrics.jitterMs);

      if (rttMs !== null && (baselineRttMs === null || rttMs < baselineRttMs)) {
        baselineRttMs = rttMs;
      }

      const rttHigh =
        rttMs !== null &&
        baselineRttMs !== null &&
        rttMs - baselineRttMs > LIVE_CALL_RTT_SPIKE_DELTA_MS;

      const jitterHigh =
        jitterMs !== null && jitterMs > LIVE_CALL_JITTER_SPIKE_MS;

      let jitterSustained = false;
      if (jitterHigh) {
        if (jitterHighSinceMs === null) {
          jitterHighSinceMs = nowMs;
        } else if (nowMs - jitterHighSinceMs >= LIVE_CALL_JITTER_SUSTAIN_MS) {
          jitterSustained = true;
        }
      } else {
        jitterHighSinceMs = null;
      }

      if (rttHigh || jitterSustained) {
        multiplier *= 0.5;
        if (jitterSustained) jitterHighSinceMs = nowMs;
        healthySinceMs = null;
        unprobedHold = true;
      } else if (jitterHigh) {
        healthySinceMs = null;
      } else if (multiplier < 1) {
        if (healthySinceMs === null) {
          healthySinceMs = nowMs;
        } else {
          applyRecovery(nowMs);
        }
      } else {
        healthySinceMs = null;
      }
    },

    effectiveBudgetBps(nowMs) {
      applyRecovery(nowMs);
      return baseBudgetBps === null ? null : baseBudgetBps * multiplier;
    },

    isCongestionPaused(nowMs) {
      applyRecovery(nowMs);
      return unprobedHold;
    },

    nextRecoveryInMs(nowMs) {
      applyRecovery(nowMs);
      if (
        multiplier >= 1 ||
        healthySinceMs === null ||
        jitterHighSinceMs !== null
      ) {
        return null;
      }
      return Math.max(
        1,
        healthySinceMs + LIVE_CALL_RECOVERY_INTERVAL_MS - nowMs,
      );
    },

    snapshot(nowMs) {
      applyRecovery(nowMs);
      return {
        baseBudgetBps,
        effectiveBudgetBps:
          baseBudgetBps === null ? null : baseBudgetBps * multiplier,
        multiplier,
        baselineRttMs,
      };
    },
  };
}

export type VideoBudgetGate = {
  readonly observe: (
    metrics: LiveCallNetworkMetrics | null,
    nowMs: number,
  ) => void;
  readonly charge: (
    sentBytes: number,
    startedAtMs: number,
    finishedAtMs: number,
  ) => void;
  readonly waitMs: (nowMs: number) => number | null;
  readonly nextDelayMs: (nowMs: number) => number | null;
  readonly snapshot: (nowMs: number) => LiveCallBudgetSnapshot;
};

/** Bit-debt token bucket enforcing `LiveCallBudgetController` on video dispatches. */
export function createVideoBudgetGate(initialNowMs: number): VideoBudgetGate {
  const budget = createLiveCallBudgetController();
  let hasLiveMetrics = false;
  let observedSpareBps: number | null = null;
  let debtBits = 0;
  let updatedAtMs = initialNowMs;

  const resolveBudget = (
    nowMs: number,
  ): {
    readonly ctrlSnap: LiveCallBudgetSnapshot;
    readonly baseBudgetBps: number | null;
    readonly effectiveBudgetBps: number | null;
  } => {
    const ctrlSnap = budget.snapshot(nowMs);
    if (!hasLiveMetrics) {
      return { ctrlSnap, baseBudgetBps: null, effectiveBudgetBps: null };
    }
    if (ctrlSnap.baseBudgetBps !== null) {
      return {
        ctrlSnap,
        baseBudgetBps: ctrlSnap.baseBudgetBps,
        effectiveBudgetBps: ctrlSnap.effectiveBudgetBps,
      };
    }
    if (observedSpareBps !== null) {
      const baseBudgetBps = observedSpareBps * LIVE_CALL_HEADROOM_FACTOR;
      return {
        ctrlSnap,
        baseBudgetBps,
        effectiveBudgetBps: baseBudgetBps * ctrlSnap.multiplier,
      };
    }
    if (budget.isCongestionPaused(nowMs)) {
      return { ctrlSnap, baseBudgetBps: null, effectiveBudgetBps: 0 };
    }
    return { ctrlSnap, baseBudgetBps: null, effectiveBudgetBps: null };
  };

  const refill = (nowMs: number): number | null => {
    const { effectiveBudgetBps: bps } = resolveBudget(nowMs);
    if (bps === null) {
      debtBits = 0;
      updatedAtMs = nowMs;
      return null;
    }
    const elapsedSec = Math.max(0, (nowMs - updatedAtMs) / 1000);
    if (bps > 0 && elapsedSec > 0) {
      debtBits = Math.max(0, debtBits - bps * elapsedSec);
    }
    updatedAtMs = nowMs;
    return bps;
  };

  const waitMs = (nowMs: number): number | null => {
    const bps = refill(nowMs);
    if (bps === null) return null;
    if (bps <= 0) return Number.POSITIVE_INFINITY;
    if (debtBits <= 0) return null;
    return Math.max(1, Math.ceil((debtBits / bps) * 1000));
  };

  return {
    observe(metrics, nowMs) {
      refill(nowMs);
      budget.observe(metrics, nowMs);
      hasLiveMetrics = metrics !== null;
      if (metrics === null) {
        observedSpareBps = null;
        debtBits = 0;
      } else {
        const resolved = resolveBudget(nowMs);
        if (resolved.ctrlSnap.baseBudgetBps !== null) {
          observedSpareBps = null;
        }
        if (resolved.effectiveBudgetBps === null) {
          debtBits = 0;
        }
      }
      updatedAtMs = nowMs;
    },
    charge(sentBytes, startedAtMs, finishedAtMs) {
      if (sentBytes <= 0) {
        refill(finishedAtMs);
        return;
      }
      if (
        hasLiveMetrics &&
        budget.snapshot(finishedAtMs).baseBudgetBps === null &&
        finishedAtMs > startedAtMs
      ) {
        const spareBps =
          (sentBytes * 8) / ((finishedAtMs - startedAtMs) / 1000);
        if (Number.isFinite(spareBps) && spareBps >= 0) {
          observedSpareBps = spareBps;
        }
      }
      const bps = refill(finishedAtMs);
      if (bps === null) return;
      const elapsedSec = Math.max(0, (finishedAtMs - startedAtMs) / 1000);
      debtBits += Math.min(
        sentBytes * 8,
        Math.max(0, sentBytes * 8 - bps * elapsedSec),
      );
    },
    waitMs,
    nextDelayMs(nowMs) {
      const wait = waitMs(nowMs);
      if (wait === null) return null;
      const recovery = budget.nextRecoveryInMs(nowMs);
      if (!Number.isFinite(wait)) return recovery ?? wait;
      return recovery === null ? wait : Math.min(wait, recovery);
    },
    snapshot(nowMs) {
      const { ctrlSnap, baseBudgetBps, effectiveBudgetBps } =
        resolveBudget(nowMs);
      return {
        baseBudgetBps,
        effectiveBudgetBps,
        multiplier: ctrlSnap.multiplier,
        baselineRttMs: ctrlSnap.baselineRttMs,
      };
    },
  };
}

/**
 * Derives live-call pacing inputs from monitor ICE diagnostics and outbound
 * audio/video send caps. Returns `null` when no live-call metrics are present.
 *
 * Does not use WebRTC `availableOutgoingBitrateBps`, which is per-peer and
 * application-limited by what the live call already sends (`#7433`).
 */
export function deriveLiveCallMetrics(input: {
  readonly iceDiagnostics?: MeshIceDiagnostics | null;
  readonly liveMedia?: "mesh" | "sfu";
  readonly remotePeerCount: number;
  readonly sendingAudio: boolean;
  readonly videoSendBitrateBps: number;
  readonly fallbackUplinkBps?: number | null;
}): LiveCallNetworkMetrics | null {
  const peers = Object.values(input.iceDiagnostics?.peers ?? {});
  if (input.remotePeerCount <= 0 && peers.length === 0) return null;

  let rttMs: number | null = null;
  let jitterMs: number | null = null;
  let observedAtMs: number | undefined;

  for (const peer of peers) {
    if (typeof peer.rttMs === "number" && Number.isFinite(peer.rttMs)) {
      rttMs = rttMs === null ? peer.rttMs : Math.max(rttMs, peer.rttMs);
    }
    if (typeof peer.jitterMs === "number" && Number.isFinite(peer.jitterMs)) {
      jitterMs =
        jitterMs === null ? peer.jitterMs : Math.max(jitterMs, peer.jitterMs);
    }
    if (
      typeof peer.observedAtMs === "number" &&
      Number.isFinite(peer.observedAtMs)
    ) {
      observedAtMs =
        observedAtMs === undefined
          ? peer.observedAtMs
          : Math.max(observedAtMs, peer.observedAtMs);
    }
  }

  const measuredUplinkBps =
    typeof input.fallbackUplinkBps === "number" &&
    Number.isFinite(input.fallbackUplinkBps) &&
    input.fallbackUplinkBps >= 0
      ? input.fallbackUplinkBps
      : null;

  if (measuredUplinkBps === null && rttMs === null && jitterMs === null) {
    return null;
  }

  const audioBps = input.sendingAudio ? LIVE_CALL_AUDIO_BITRATE_BPS : 0;
  const videoBps =
    Number.isFinite(input.videoSendBitrateBps) && input.videoSendBitrateBps > 0
      ? input.videoSendBitrateBps
      : 0;
  const fanout =
    input.liveMedia === "sfu" ? 1 : Math.max(1, input.remotePeerCount);

  return {
    measuredUplinkBps,
    liveCallSendBitrateBps: (audioBps + videoBps) * fanout,
    rttMs,
    jitterMs,
    observedAtMs,
  };
}
