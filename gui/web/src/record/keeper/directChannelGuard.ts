/**
 * Fail-closed direct-pair guard for video keeper WebRTC data-channel
 * transfers (`D-video-keepers-never-transit-turn`); `directChannelSend.ts`
 * sends under it.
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
const OVER_STATES: ReadonlySet<string | undefined> = new Set([
  "failed",
  "closed",
]);
const SETTLE_TRIES = 10;
const SETTLE_RETRY_MS = 500;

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
  Pick<RTCStatsReport, "forEach"> | Iterable<StatsRecordLike>;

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

function settlePause(signal: AbortSignal | undefined): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, SETTLE_RETRY_MS);
    signal?.addEventListener("abort", done);
  });
}

/**
 * The check once the path has settled. A new connection takes a moment to pick
 * its pair, and `disconnected` often mends itself (W3C), so an unclear answer
 * is looked at again for a few seconds. A relay, or a connection that has
 * failed or closed, is final at once.
 */
export async function settledDirectChannel(
  peer: PeerConnectionLike,
  options: DirectPairCheckOptions & { signal?: AbortSignal } = {},
): Promise<DirectPairCheckResult> {
  for (let tries = 1; ; tries += 1) {
    const check = await checkPeerDirectChannel(peer, options);
    if (
      check.allowed ||
      check.reason === "relay_candidate" ||
      OVER_STATES.has(peer.connectionState) ||
      OVER_STATES.has(peer.iceConnectionState) ||
      options.signal?.aborted ||
      tries >= SETTLE_TRIES
    ) {
      return check;
    }
    await settlePause(options.signal);
  }
}
