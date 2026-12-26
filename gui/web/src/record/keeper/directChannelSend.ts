/**
 * Sends the bytes of video over an `RTCDataChannel` in small binary frames,
 * paced by how full the channel's buffer is, and only while
 * `directChannelGuard.ts` finds the path between the two computers direct
 * (`D-video-keepers-never-transit-turn`).
 */
import {
  type DirectPairAllowed,
  type DirectPairRefused,
  type PeerConnectionLike,
  settledDirectChannel,
} from "./directChannelGuard";

/** S7-verified interoperable default chunk size (16 KiB; ~14.9 MiB/s on Chromium 158). */
export const DIRECT_CHANNEL_DEFAULT_CHUNK_BYTES = 16 * 1024;
/** Upper chunk bound verified in Spike S7 (64 KiB; ~15.3 MiB/s). */
export const DIRECT_CHANNEL_MAX_CHUNK_BYTES = 64 * 1024;
/** Lower chunk safety floor to prevent degenerate zero/tiny chunk loops. */
export const DIRECT_CHANNEL_MIN_CHUNK_BYTES = 1024;
/** S7-verified `bufferedAmountLowThreshold` (256 KiB). */
export const DIRECT_CHANNEL_LOW_WATER_BYTES = 256 * 1024;
/** S7-verified backpressure pause mark (1 MiB; keeps peak bufferedAmount <= 1.1 MiB). */
export const DIRECT_CHANNEL_HIGH_WATER_BYTES = 1024 * 1024;
/** How often a full buffer is looked at again, for an engine that never says it drained. */
const DRAIN_POLL_MS = 250;
/** Re-verify `getStats()` every 1 MiB to catch mid-transfer ICE restarts onto TURN. */
export const DIRECT_CHANNEL_RECHECK_INTERVAL_BYTES = 1024 * 1024;

/** Structural subset of `RTCDataChannel` needed for paced binary sending. */
export type DataChannelLike = {
  readyState: RTCDataChannelState;
  bufferedAmount: number;
  bufferedAmountLowThreshold: number;
  send: (data: Uint8Array<ArrayBuffer>) => void;
  addEventListener: (
    type: "bufferedamountlow" | "close" | "error",
    listener: () => void,
  ) => void;
  removeEventListener: (
    type: "bufferedamountlow" | "close" | "error",
    listener: () => void,
  ) => void;
};

export type GuardedSendProgress = { bytesSent: number; totalBytes: number };

export type GuardedSendOptions = {
  channel: DataChannelLike;
  peer: PeerConnectionLike;
  bytes: Uint8Array;
  chunkBytes?: number;
  lowWaterBytes?: number;
  highWaterBytes?: number;
  recheckIntervalBytes?: number;
  transportId?: string;
  signal?: AbortSignal;
  onProgress?: (progress: GuardedSendProgress) => void;
};

export type GuardedSendFailureReason =
  "guard_refused" | "channel_not_open" | "aborted" | "send_failed";

export type GuardedSendResult =
  | {
      ok: true;
      bytesSent: number;
      chunksSent: number;
      backpressureWaits: number;
      guardChecks: number;
      lastGuard: DirectPairAllowed;
    }
  | {
      ok: false;
      reason: GuardedSendFailureReason;
      bytesSent: number;
      chunksSent: number;
      backpressureWaits: number;
      guardChecks: number;
      detail: string;
      guard?: DirectPairRefused;
    };

function positiveIntOr(value: number | undefined, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : fallback;
}

/**
 * Clamp a requested binary chunk size to a safe range bounded by Spike S7's
 * 64 KiB cap and the peer's negotiated `sctp.maxMessageSize` (when finite).
 */
export function resolveDirectChunkSize(
  requestedBytes: number = DIRECT_CHANNEL_DEFAULT_CHUNK_BYTES,
  sctpMaxMessageSize?: number | null,
): number {
  const requested =
    Number.isFinite(requestedBytes) && requestedBytes > 0
      ? Math.floor(requestedBytes)
      : DIRECT_CHANNEL_DEFAULT_CHUNK_BYTES;
  let upper = DIRECT_CHANNEL_MAX_CHUNK_BYTES;
  if (
    typeof sctpMaxMessageSize === "number" &&
    Number.isFinite(sctpMaxMessageSize) &&
    sctpMaxMessageSize >= DIRECT_CHANNEL_MIN_CHUNK_BYTES
  ) {
    upper = Math.min(upper, Math.floor(sctpMaxMessageSize));
  }
  return Math.max(DIRECT_CHANNEL_MIN_CHUNK_BYTES, Math.min(requested, upper));
}

function waitForBufferDrain(
  channel: DataChannelLike,
  lowWaterBytes: number,
  signal?: AbortSignal,
): Promise<"drained" | "closed" | "aborted"> {
  if (signal?.aborted) return Promise.resolve("aborted");
  if (channel.readyState !== "open") return Promise.resolve("closed");
  if (channel.bufferedAmount <= lowWaterBytes)
    return Promise.resolve("drained");

  return new Promise((resolve) => {
    let settled = false;
    const finish = (outcome: "drained" | "closed" | "aborted") => {
      if (settled) return;
      settled = true;
      clearInterval(poll);
      channel.removeEventListener("bufferedamountlow", onLow);
      channel.removeEventListener("close", onClosed);
      channel.removeEventListener("error", onClosed);
      signal?.removeEventListener("abort", onAbort);
      resolve(outcome);
    };
    const onLow = () => finish("drained");
    const onClosed = () => finish("closed");
    const onAbort = () => finish("aborted");
    const poll = setInterval(() => {
      if (channel.bufferedAmount <= lowWaterBytes) onLow();
    }, DRAIN_POLL_MS);

    channel.addEventListener("bufferedamountlow", onLow);
    channel.addEventListener("close", onClosed);
    channel.addEventListener("error", onClosed);
    signal?.addEventListener("abort", onAbort, { once: true });

    if (signal?.aborted) finish("aborted");
    else if (channel.readyState !== "open") finish("closed");
    else if (channel.bufferedAmount <= lowWaterBytes) finish("drained");
  });
}

function toArrayBufferSlice(
  bytes: Uint8Array,
  start: number,
  end: number,
): Uint8Array<ArrayBuffer> {
  const copy = new Uint8Array(new ArrayBuffer(end - start));
  copy.set(bytes.subarray(start, end));
  return copy;
}

type SendCounters = {
  bytesSent: number;
  chunksSent: number;
  backpressureWaits: number;
  guardChecks: number;
};

function sendFailure(
  reason: GuardedSendFailureReason,
  counters: SendCounters,
  detail: string,
  guard?: DirectPairRefused,
): GuardedSendResult {
  return {
    ok: false,
    reason,
    ...counters,
    detail,
    ...(guard ? { guard } : {}),
  };
}

function checkChannelAndSignal(
  channel: DataChannelLike,
  signal: AbortSignal | undefined,
  counters: SendCounters,
  phase: string,
): GuardedSendResult | null {
  if (signal?.aborted)
    return sendFailure("aborted", counters, `Transfer aborted ${phase}.`);
  if (channel.readyState !== "open") {
    return sendFailure(
      "channel_not_open",
      counters,
      `Data channel not open ${phase} (readyState=${channel.readyState}).`,
    );
  }
  return null;
}

async function verifyDirectStep(
  peer: PeerConnectionLike,
  channel: DataChannelLike,
  signal: AbortSignal | undefined,
  transportId: string | undefined,
  counters: SendCounters,
  phase: string,
): Promise<
  | { ok: true; guard: DirectPairAllowed }
  | { ok: false; failure: GuardedSendResult }
> {
  counters.guardChecks += 1;
  const check = await settledDirectChannel(peer, { transportId, signal });
  const stopped = checkChannelAndSignal(channel, signal, counters, phase);
  if (stopped) return { ok: false, failure: stopped };
  if (!check.allowed) {
    return {
      ok: false,
      failure: sendFailure("guard_refused", counters, check.detail, check),
    };
  }
  return { ok: true, guard: check };
}

/**
 * Send binary segment bytes over an `RTCDataChannel` with fail-closed direct-pair
 * enforcement before the first chunk and periodically during transfer, paired
 * with Spike S7 `bufferedAmountLowThreshold` backpressure pacing.
 */
export async function sendGuardedDirectBytes(
  options: GuardedSendOptions,
): Promise<GuardedSendResult> {
  const { channel, peer, bytes, transportId, signal, onProgress } = options;
  const chunkSize = resolveDirectChunkSize(
    options.chunkBytes,
    peer.sctp?.maxMessageSize,
  );
  const highWater = Math.max(
    chunkSize,
    positiveIntOr(options.highWaterBytes, DIRECT_CHANNEL_HIGH_WATER_BYTES),
  );
  const lowWater = Math.min(
    positiveIntOr(options.lowWaterBytes, DIRECT_CHANNEL_LOW_WATER_BYTES),
    highWater - 1,
  );
  const recheckInterval = Math.max(
    chunkSize,
    positiveIntOr(
      options.recheckIntervalBytes,
      DIRECT_CHANNEL_RECHECK_INTERVAL_BYTES,
    ),
  );

  const counters: SendCounters = {
    bytesSent: 0,
    chunksSent: 0,
    backpressureWaits: 0,
    guardChecks: 0,
  };

  const preStart = checkChannelAndSignal(
    channel,
    signal,
    counters,
    "before start",
  );
  if (preStart) return preStart;

  const initial = await verifyDirectStep(
    peer,
    channel,
    signal,
    transportId,
    counters,
    "after initial guard check",
  );
  if (!initial.ok) return initial.failure;
  let lastGuard = initial.guard;

  if (bytes.byteLength === 0) {
    onProgress?.({ bytesSent: 0, totalBytes: 0 });
    return { ok: true, ...counters, lastGuard };
  }

  channel.bufferedAmountLowThreshold = lowWater;
  let bytesSinceCheck = 0;

  while (counters.bytesSent < bytes.byteLength) {
    const stopped = checkChannelAndSignal(
      channel,
      signal,
      counters,
      "mid-transfer",
    );
    if (stopped) return stopped;

    if (bytesSinceCheck >= recheckInterval) {
      const recheck = await verifyDirectStep(
        peer,
        channel,
        signal,
        transportId,
        counters,
        "during guard re-check",
      );
      if (!recheck.ok) return recheck.failure;
      lastGuard = recheck.guard;
      bytesSinceCheck = 0;
    }

    if (channel.bufferedAmount >= highWater) {
      counters.backpressureWaits += 1;
      const outcome = await waitForBufferDrain(channel, lowWater, signal);
      if (outcome !== "drained") {
        return sendFailure(
          outcome === "aborted" ? "aborted" : "channel_not_open",
          counters,
          outcome === "aborted"
            ? "Transfer aborted while waiting for backpressure drain."
            : `Data channel closed while waiting for backpressure drain (readyState=${channel.readyState}).`,
        );
      }
      const postDrain = await verifyDirectStep(
        peer,
        channel,
        signal,
        transportId,
        counters,
        "after backpressure drain",
      );
      if (!postDrain.ok) return postDrain.failure;
      lastGuard = postDrain.guard;
      bytesSinceCheck = 0;
    }

    const end = Math.min(counters.bytesSent + chunkSize, bytes.byteLength);
    try {
      channel.send(toArrayBufferSlice(bytes, counters.bytesSent, end));
    } catch (err) {
      return sendFailure(
        "send_failed",
        counters,
        `Data channel send() failed: ${err instanceof Error ? err.message : String(err)}`,
      );
    }
    bytesSinceCheck += end - counters.bytesSent;
    counters.bytesSent = end;
    counters.chunksSent += 1;
    onProgress?.({
      bytesSent: counters.bytesSent,
      totalBytes: bytes.byteLength,
    });
  }

  return { ok: true, ...counters, lastGuard };
}
