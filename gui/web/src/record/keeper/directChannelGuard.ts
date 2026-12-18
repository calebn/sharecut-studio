/**
 * Fail-closed direct-pair guard and backpressure chunker for video keeper
 * WebRTC data-channel transfers (`D-video-keepers-never-transit-turn`).
 *
 * Video keeper bytes may transit an `RTCDataChannel` only when the active
 * selected/succeeded ICE candidate pair resolves both local and remote
 * candidates to direct types (`host`, `srflx`, `prflx`). Any `relay` candidate,
 * unnominated/non-succeeded pair, ambiguous multi-transport state, or
 * mid-transfer ICE restart onto a relay pair fails closed so the keeper retains
 * its bytes locally for bucket upload or recovery export.
 */

export const DIRECT_CANDIDATE_TYPES = ["host", "srflx", "prflx"] as const;
export type DirectCandidateType = (typeof DIRECT_CANDIDATE_TYPES)[number];

const DIRECT_CANDIDATE_SET: ReadonlySet<string> = new Set(
  DIRECT_CANDIDATE_TYPES,
);
const DISALLOWED_PEER_STATES: ReadonlySet<string> = new Set([
  "disconnected",
  "failed",
  "closed",
]);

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
/** Re-verify `getStats()` every 1 MiB to catch mid-transfer ICE restarts onto TURN. */
export const DIRECT_CHANNEL_RECHECK_INTERVAL_BYTES = 1024 * 1024;

export type DirectPairRefusalReason =
  | "missing_stats"
  | "connection_not_ready"
  | "no_active_pair"
  | "ambiguous_active_pair"
  | "pair_not_succeeded"
  | "pair_not_nominated"
  | "missing_candidates"
  | "relay_candidate"
  | "unsupported_candidate_type";

export type DirectPairAllowed = {
  allowed: true;
  pairId: string;
  localType: DirectCandidateType;
  remoteType: DirectCandidateType;
  resolution: "transport" | "candidate-pair";
};

export type DirectPairRefused = {
  allowed: false;
  reason: DirectPairRefusalReason;
  detail: string;
  pairId?: string;
  localType?: string;
  remoteType?: string;
};

export type DirectPairCheckResult = DirectPairAllowed | DirectPairRefused;

/** Structural subset of a W3C `RTCStats` entry needed by the guard. */
export type StatsRecordLike = {
  id?: unknown;
  type?: unknown;
  selectedCandidatePairId?: unknown;
  dtlsState?: unknown;
  iceState?: unknown;
  state?: unknown;
  nominated?: unknown;
  selected?: unknown;
  localCandidateId?: unknown;
  remoteCandidateId?: unknown;
  candidateType?: unknown;
  protocol?: unknown;
  relayProtocol?: unknown;
};

/** Accepts browser `RTCStatsReport`, `Map`, or any iterable of stat records. */
export type StatsReportLike =
  | Pick<RTCStatsReport, "forEach">
  | Iterable<StatsRecordLike>;

export type DirectPairCheckOptions = {
  /** Optional `transport` stat id when multiple unbundled transports exist. */
  transportId?: string;
};

/** Structural subset of `RTCPeerConnection` needed for async stats checks. */
export type PeerConnectionLike = {
  getStats: () => Promise<StatsReportLike>;
  connectionState?: RTCPeerConnectionState;
  iceConnectionState?: RTCIceConnectionState;
  sctp?: { maxMessageSize?: number | null } | null;
};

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
  | "guard_refused"
  | "channel_not_open"
  | "aborted"
  | "send_failed";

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

function refuse(
  reason: DirectPairRefusalReason,
  detail: string,
  extra?: { pairId?: string; localType?: string; remoteType?: string },
): DirectPairRefused {
  return { allowed: false, reason, detail, ...extra };
}

function nonEmptyString(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : undefined;
}

function normalizeCandidateType(value: unknown): string | undefined {
  const s = nonEmptyString(value);
  return s ? s.toLowerCase() : undefined;
}

function isDirectCandidateType(value: string): value is DirectCandidateType {
  return DIRECT_CANDIDATE_SET.has(value);
}

function positiveIntOr(value: number | undefined, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : fallback;
}

function collectStatsRecords(
  report: StatsReportLike | null | undefined,
): StatsRecordLike[] | null {
  if (!report || typeof report !== "object") return null;
  const out: StatsRecordLike[] = [];
  if (
    typeof (report as Pick<RTCStatsReport, "forEach">).forEach === "function"
  ) {
    (report as Pick<RTCStatsReport, "forEach">).forEach((entry: unknown) => {
      if (entry && typeof entry === "object")
        out.push(entry as StatsRecordLike);
    });
    return out;
  }
  if (Symbol.iterator in report) {
    for (const entry of report as Iterable<unknown>) {
      if (
        Array.isArray(entry) &&
        entry.length >= 2 &&
        entry[1] &&
        typeof entry[1] === "object"
      ) {
        out.push(entry[1] as StatsRecordLike);
      } else if (entry && typeof entry === "object") {
        out.push(entry as StatsRecordLike);
      }
    }
    return out;
  }
  return null;
}

type IndexedStats = {
  transports: StatsRecordLike[];
  pairs: Map<string, StatsRecordLike>;
  allPairs: StatsRecordLike[];
  locals: Map<string, StatsRecordLike>;
  remotes: Map<string, StatsRecordLike>;
};

function indexStats(records: StatsRecordLike[]): IndexedStats {
  const transports: StatsRecordLike[] = [];
  const pairs = new Map<string, StatsRecordLike>();
  const allPairs: StatsRecordLike[] = [];
  const locals = new Map<string, StatsRecordLike>();
  const remotes = new Map<string, StatsRecordLike>();

  for (const rec of records) {
    const type = nonEmptyString(rec.type);
    const id = nonEmptyString(rec.id);
    if (type === "transport") transports.push(rec);
    else if (type === "candidate-pair") {
      allPairs.push(rec);
      if (id) pairs.set(id, rec);
    } else if (type === "local-candidate" && id) locals.set(id, rec);
    else if (type === "remote-candidate" && id) remotes.set(id, rec);
  }
  return { transports, pairs, allPairs, locals, remotes };
}

function validatePair(
  pair: StatsRecordLike,
  indexed: IndexedStats,
  resolution: "transport" | "candidate-pair",
): DirectPairCheckResult {
  const pairId = nonEmptyString(pair.id) ?? "(unnamed-pair)";
  const state = nonEmptyString(pair.state);
  if (state !== "succeeded") {
    return refuse(
      "pair_not_succeeded",
      `Active candidate pair ${pairId} is not succeeded (state=${state ?? "missing"}).`,
      { pairId },
    );
  }
  if (pair.nominated === false || pair.selected === false) {
    return refuse(
      "pair_not_nominated",
      `Active candidate pair ${pairId} is explicitly not nominated/selected.`,
      { pairId },
    );
  }

  const localId = nonEmptyString(pair.localCandidateId);
  const remoteId = nonEmptyString(pair.remoteCandidateId);
  const local = localId ? indexed.locals.get(localId) : undefined;
  const remote = remoteId ? indexed.remotes.get(remoteId) : undefined;
  if (!local || !remote) {
    return refuse(
      "missing_candidates",
      `Candidate pair ${pairId} is missing local or remote candidate metadata.`,
      { pairId },
    );
  }

  const localType = normalizeCandidateType(local.candidateType);
  const remoteType = normalizeCandidateType(remote.candidateType);
  const relayProto = nonEmptyString(local.relayProtocol);

  if (
    localType === "relay" ||
    remoteType === "relay" ||
    relayProto !== undefined
  ) {
    return refuse(
      "relay_candidate",
      `Refusing TURN relay path on pair ${pairId} (local=${localType ?? "missing"}, remote=${remoteType ?? "missing"}${relayProto ? `, relayProtocol=${relayProto}` : ""}).`,
      { pairId, localType, remoteType },
    );
  }
  if (
    !localType ||
    !remoteType ||
    !isDirectCandidateType(localType) ||
    !isDirectCandidateType(remoteType)
  ) {
    return refuse(
      "unsupported_candidate_type",
      `Unsupported candidate type on pair ${pairId} (local=${localType ?? "missing"}, remote=${remoteType ?? "missing"}).`,
      { pairId, localType, remoteType },
    );
  }
  return { allowed: true, pairId, localType, remoteType, resolution };
}

function findRelayRefusal(
  pairs: Iterable<StatsRecordLike>,
  indexed: IndexedStats,
  resolution: "transport" | "candidate-pair",
): DirectPairRefused | null {
  for (const pair of pairs) {
    const res = validatePair(pair, indexed, resolution);
    if (!res.allowed && res.reason === "relay_candidate") return res;
  }
  return null;
}

function evaluateViaTransports(
  indexed: IndexedStats,
  transportId?: string,
): DirectPairCheckResult {
  const candidates = transportId
    ? indexed.transports.filter((t) => nonEmptyString(t.id) === transportId)
    : indexed.transports;
  if (candidates.length === 0) {
    return refuse(
      "no_active_pair",
      transportId
        ? `Transport ${transportId} is missing from RTCStatsReport.`
        : "No transport stats exist in RTCStatsReport.",
    );
  }

  const selectedIds = new Set<string>();
  let missingSelected = 0;
  for (const transport of candidates) {
    const dtlsState = nonEmptyString(transport.dtlsState);
    if (dtlsState && DISALLOWED_PEER_STATES.has(dtlsState)) {
      return refuse(
        "connection_not_ready",
        `Transport dtlsState is ${dtlsState}.`,
      );
    }
    const iceState = nonEmptyString(transport.iceState);
    if (iceState && DISALLOWED_PEER_STATES.has(iceState)) {
      return refuse(
        "connection_not_ready",
        `Transport iceState is ${iceState}.`,
      );
    }
    const selectedId = nonEmptyString(transport.selectedCandidatePairId);
    if (selectedId) selectedIds.add(selectedId);
    else missingSelected += 1;
  }

  if (selectedIds.size === 0) {
    return refuse(
      "no_active_pair",
      "Transport stats report no selectedCandidatePairId.",
    );
  }

  if (selectedIds.size > 1 || missingSelected > 0) {
    const selectedPairs = [...selectedIds]
      .map((id) => indexed.pairs.get(id))
      .filter((p): p is StatsRecordLike => p !== undefined);
    const relay = findRelayRefusal(selectedPairs, indexed, "transport");
    if (relay) return relay;
    return refuse(
      "ambiguous_active_pair",
      missingSelected > 0
        ? "Multiple transports exist and at least one lacks selectedCandidatePairId."
        : `Multiple transports report distinct selected candidate pairs (${[...selectedIds].join(", ")}).`,
    );
  }

  const [pairId] = selectedIds;
  const pair = pairId ? indexed.pairs.get(pairId) : undefined;
  if (!pairId || !pair) {
    return refuse(
      "no_active_pair",
      `Selected candidate pair ${pairId ?? "(missing)"} is missing from RTCStatsReport.`,
      { pairId },
    );
  }
  return validatePair(pair, indexed, "transport");
}

function evaluateViaCandidatePairs(
  indexed: IndexedStats,
): DirectPairCheckResult {
  if (indexed.allPairs.length === 0) {
    return refuse(
      "no_active_pair",
      "RTCStatsReport contains neither transport nor candidate-pair records.",
    );
  }

  const isSelectedOrNominated = (p: StatsRecordLike) =>
    (p.selected === true || p.nominated === true) &&
    p.selected !== false &&
    p.nominated !== false;

  const activeSucceeded = indexed.allPairs.filter(
    (p) => nonEmptyString(p.state) === "succeeded" && isSelectedOrNominated(p),
  );

  if (activeSucceeded.length === 0) {
    const nonSucceeded = indexed.allPairs.find(isSelectedOrNominated);
    if (nonSucceeded)
      return validatePair(nonSucceeded, indexed, "candidate-pair");
    const unnominated = indexed.allPairs.find(
      (p) => nonEmptyString(p.state) === "succeeded",
    );
    if (unnominated) {
      return refuse(
        "pair_not_nominated",
        "Succeeded candidate pair is neither selected nor nominated.",
        { pairId: nonEmptyString(unnominated.id) },
      );
    }
    return refuse(
      "no_active_pair",
      "No succeeded and nominated/selected candidate pair found.",
    );
  }

  let narrowed = activeSucceeded;
  if (narrowed.length > 1) {
    const explicitlySelected = narrowed.filter((p) => p.selected === true);
    if (explicitlySelected.length === 1) narrowed = explicitlySelected;
  }

  if (narrowed.length > 1) {
    const relay = findRelayRefusal(narrowed, indexed, "candidate-pair");
    if (relay) return relay;
    return refuse(
      "ambiguous_active_pair",
      `Found ${narrowed.length} active succeeded candidate pairs without a transport record.`,
    );
  }

  const activePair = narrowed[0];
  if (!activePair) {
    return refuse(
      "no_active_pair",
      "No succeeded and nominated/selected candidate pair found.",
    );
  }
  return validatePair(activePair, indexed, "candidate-pair");
}

/**
 * Pure, fail-closed direct-pair evaluation over an `RTCStatsReport`.
 *
 * Prefers W3C `transport.selectedCandidatePairId` (required on Chromium 158,
 * where `candidate-pair.selected` is `undefined`) and falls back to the unique
 * succeeded + selected/nominated `candidate-pair` only when no `transport`
 * records exist.
 */
export function evaluateDirectChannelStats(
  report: StatsReportLike | null | undefined,
  options: DirectPairCheckOptions = {},
): DirectPairCheckResult {
  const records = collectStatsRecords(report);
  if (!records || records.length === 0) {
    return refuse("missing_stats", "RTCStatsReport is missing or empty.");
  }
  const indexed = indexStats(records);
  if (indexed.transports.length > 0)
    return evaluateViaTransports(indexed, options.transportId);
  if (options.transportId) {
    return refuse(
      "no_active_pair",
      `Transport ${options.transportId} was requested but no transport stats exist.`,
    );
  }
  return evaluateViaCandidatePairs(indexed);
}

/**
 * Queries `peer.getStats()` and evaluates the active candidate pair fail-closed.
 * Never throws; returns a structured refusal if stats fail or the peer is not connected.
 */
export async function checkPeerDirectChannel(
  peer: PeerConnectionLike | null | undefined,
  options: DirectPairCheckOptions = {},
): Promise<DirectPairCheckResult> {
  if (!peer || typeof peer.getStats !== "function") {
    return refuse(
      "missing_stats",
      "Peer connection does not expose getStats().",
    );
  }
  if (
    peer.connectionState &&
    DISALLOWED_PEER_STATES.has(peer.connectionState)
  ) {
    return refuse(
      "connection_not_ready",
      `Peer connectionState is ${peer.connectionState}.`,
    );
  }
  if (
    peer.iceConnectionState &&
    DISALLOWED_PEER_STATES.has(peer.iceConnectionState)
  ) {
    return refuse(
      "connection_not_ready",
      `Peer iceConnectionState is ${peer.iceConnectionState}.`,
    );
  }
  try {
    return evaluateDirectChannelStats(await peer.getStats(), options);
  } catch (err) {
    return refuse(
      "missing_stats",
      `getStats() failed: ${err instanceof Error ? err.message : String(err)}`,
    );
  }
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
      channel.removeEventListener("bufferedamountlow", onLow);
      channel.removeEventListener("close", onClosed);
      channel.removeEventListener("error", onClosed);
      signal?.removeEventListener("abort", onAbort);
      resolve(outcome);
    };
    const onLow = () => finish("drained");
    const onClosed = () => finish("closed");
    const onAbort = () => finish("aborted");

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
  const check = await checkPeerDirectChannel(peer, { transportId });
  if (!check.allowed) {
    return {
      ok: false,
      failure: sendFailure("guard_refused", counters, check.detail, check),
    };
  }
  const stopped = checkChannelAndSignal(channel, signal, counters, phase);
  if (stopped) return { ok: false, failure: stopped };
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
