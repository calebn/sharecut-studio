export const DEFAULT_ICE_SERVERS: readonly RTCIceServer[] = Object.freeze([
  Object.freeze({ urls: "stun:stun.l.google.com:19302" }),
]);

export const DEFAULT_ICE_REFRESH_MARGIN_MS = 60_000;
const RELAY_PROBE_BASE_MIN_MS = 30_000;
const RELAY_PROBE_JITTER_MS = 30_000;
const RELAY_PROBE_MAX_MS = 300_000;

export type CandidateType = "host" | "srflx" | "prflx" | "relay" | "unknown";

export type PeerCandidatePath = {
  peerId: string;
  localType: CandidateType;
  remoteType: CandidateType;
  viaRelay: boolean;
  rttMs: number | null;
  jitterMs: number | null;
  packetsLost: number | null;
  availableOutgoingBitrateBps?: number;
  observedAtMs: number;
};

export type MeshIceDiagnostics = {
  peers: Record<string, PeerCandidatePath>;
  viaRelay: boolean;
  restartCount: number;
};

const VALID_CANDIDATE_TYPES: ReadonlySet<string> = new Set([
  "host",
  "srflx",
  "prflx",
  "relay",
]);

function cloneDefaultIceServers(): RTCIceServer[] {
  return DEFAULT_ICE_SERVERS.map((entry) => ({
    urls: Array.isArray(entry.urls) ? [...entry.urls] : entry.urls,
  }));
}

function normalizeUrls(urls: string | string[] | undefined): string[] {
  if (typeof urls === "string") {
    const trimmed = urls.trim();
    return trimmed ? [trimmed] : [];
  }
  if (Array.isArray(urls)) {
    return urls
      .filter((item): item is string => typeof item === "string")
      .map((item) => item.trim())
      .filter(Boolean);
  }
  return [];
}

export function isTurnUrl(url: string): boolean {
  const lower = url.toLowerCase();
  return lower.startsWith("turn:") || lower.startsWith("turns:");
}

function isStunUrl(url: string): boolean {
  const lower = url.toLowerCase();
  return lower.startsWith("stun:") || lower.startsWith("stuns:");
}

function hasCredentials(entry: RTCIceServer): boolean {
  return Boolean(
    (typeof entry.username === "string" && entry.username.length > 0) ||
      (typeof entry.credential === "string" && entry.credential.length > 0),
  );
}

function cloneServerEntry(
  entry: RTCIceServer,
  urls: string[],
  includeCredentials: boolean,
): RTCIceServer {
  const cloned: RTCIceServer = {
    urls: Array.isArray(entry.urls) ? [...urls] : (urls[0] ?? ""),
  };
  if (includeCredentials) {
    if (typeof entry.username === "string" && entry.username) {
      cloned.username = entry.username;
    }
    if (typeof entry.credential === "string" && entry.credential) {
      cloned.credential = entry.credential;
    }
  }
  return cloned;
}

/**
 * Resolve usable ICE servers for a peer connection without mutating caller input.
 * When credentials are expired (`nowMs >= expiresAtMs`), TURN entries and
 * credentials are stripped so only valid STUN servers remain (falling back to
 * `DEFAULT_ICE_SERVERS` when none are left).
 */
export function resolveEffectiveIceServers(
  servers: readonly RTCIceServer[] | null | undefined,
  expiresAtMs: number | null | undefined,
  nowMs: number,
): RTCIceServer[] {
  if (!servers || servers.length === 0) {
    return cloneDefaultIceServers();
  }
  const expired = expiresAtMs != null && nowMs >= expiresAtMs;
  const resolved: RTCIceServer[] = [];
  for (const entry of servers) {
    const urls = normalizeUrls(entry.urls);
    if (urls.length === 0) {
      continue;
    }
    if (expired) {
      if (hasCredentials(entry) || urls.some(isTurnUrl)) {
        const stunOnly = urls.filter(isStunUrl);
        if (stunOnly.length > 0 && !hasCredentials(entry)) {
          resolved.push(cloneServerEntry(entry, stunOnly, false));
        }
        continue;
      }
      const stunOnly = urls.filter(isStunUrl);
      if (stunOnly.length > 0) {
        resolved.push(cloneServerEntry(entry, stunOnly, false));
      }
      continue;
    }
    resolved.push(cloneServerEntry(entry, urls, true));
  }
  return resolved.length > 0 ? resolved : cloneDefaultIceServers();
}

export function shouldRefreshIceServers(
  expiresAtMs: number | null | undefined,
  nowMs: number,
  marginMs = DEFAULT_ICE_REFRESH_MARGIN_MS,
): boolean {
  return expiresAtMs != null && nowMs >= expiresAtMs - marginMs;
}

function normalizeCandidateType(raw: unknown): CandidateType {
  if (typeof raw === "string" && VALID_CANDIDATE_TYPES.has(raw)) {
    return raw as CandidateType;
  }
  return "unknown";
}

function secondsToMs(raw: unknown): number | null {
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0) {
    return null;
  }
  return Math.round(raw * 1_000_000) / 1000;
}

function finiteNumber(raw: unknown): number | null {
  return typeof raw === "number" && Number.isFinite(raw) ? raw : null;
}

type RawStatRecord = Record<string, unknown>;

type CandidatePairSummary = {
  id: string;
  localCandidateId: string | null;
  remoteCandidateId: string | null;
  selected: boolean;
  nominated: boolean;
  state: string | null;
  rttMs: number | null;
  availableOutgoingBitrateBps: number | null;
};

/**
 * Extract sanitized candidate-type and quality metrics from an `RTCStatsReport`.
 * Never reads or returns IP addresses, ports, related addresses, or credentials.
 */
export function extractSelectedCandidatePair(
  peerId: string,
  stats: RTCStatsReport,
  nowMs: number,
): PeerCandidatePath | null {
  let transportSelectedPairId: string | null = null;
  const pairs = new Map<string, CandidatePairSummary>();
  const localTypes = new Map<string, CandidateType>();
  const remoteTypes = new Map<string, CandidateType>();
  let jitterMs: number | null = null;
  let packetsLost: number | null = null;

  stats.forEach((rawStat: unknown) => {
    if (!rawStat || typeof rawStat !== "object") {
      return;
    }
    const stat = rawStat as RawStatRecord;
    const type = stat.type;
    if (type === "transport") {
      if (
        typeof stat.selectedCandidatePairId === "string" &&
        stat.selectedCandidatePairId
      ) {
        transportSelectedPairId = stat.selectedCandidatePairId;
      }
      return;
    }
    if (type === "candidate-pair") {
      const id = typeof stat.id === "string" ? stat.id : "";
      if (!id) {
        return;
      }
      pairs.set(id, {
        id,
        localCandidateId:
          typeof stat.localCandidateId === "string"
            ? stat.localCandidateId
            : null,
        remoteCandidateId:
          typeof stat.remoteCandidateId === "string"
            ? stat.remoteCandidateId
            : null,
        selected: stat.selected === true,
        nominated: stat.nominated === true,
        state: typeof stat.state === "string" ? stat.state : null,
        rttMs: secondsToMs(stat.currentRoundTripTime),
        availableOutgoingBitrateBps:
          typeof stat.availableOutgoingBitrate === "number" &&
          Number.isFinite(stat.availableOutgoingBitrate) &&
          stat.availableOutgoingBitrate >= 0
            ? stat.availableOutgoingBitrate
            : null,
      });
      return;
    }
    if (type === "local-candidate") {
      if (typeof stat.id === "string") {
        localTypes.set(stat.id, normalizeCandidateType(stat.candidateType));
      }
      return;
    }
    if (type === "remote-candidate") {
      if (typeof stat.id === "string") {
        remoteTypes.set(stat.id, normalizeCandidateType(stat.candidateType));
      }
      return;
    }
    if (type === "inbound-rtp") {
      const mediaKind =
        typeof stat.kind === "string"
          ? stat.kind
          : typeof stat.mediaType === "string"
            ? stat.mediaType
            : null;
      if (mediaKind !== "audio") {
        return;
      }
      const nextJitter = secondsToMs(stat.jitter);
      if (nextJitter !== null) {
        jitterMs = nextJitter;
      }
      const nextLost = finiteNumber(stat.packetsLost);
      if (nextLost !== null) {
        packetsLost = nextLost;
      }
    }
  });

  const pair = pickActivePair(pairs, transportSelectedPairId);
  if (!pair) {
    return null;
  }
  const localType = pair.localCandidateId
    ? (localTypes.get(pair.localCandidateId) ?? "unknown")
    : "unknown";
  const remoteType = pair.remoteCandidateId
    ? (remoteTypes.get(pair.remoteCandidateId) ?? "unknown")
    : "unknown";
  return {
    peerId,
    localType,
    remoteType,
    viaRelay: localType === "relay" || remoteType === "relay",
    rttMs: pair.rttMs,
    jitterMs,
    packetsLost,
    ...(pair.availableOutgoingBitrateBps !== null
      ? { availableOutgoingBitrateBps: pair.availableOutgoingBitrateBps }
      : {}),
    observedAtMs: nowMs,
  };
}

function pickActivePair(
  pairs: Map<string, CandidatePairSummary>,
  transportSelectedPairId: string | null,
): CandidatePairSummary | null {
  if (transportSelectedPairId) {
    const selected = pairs.get(transportSelectedPairId);
    if (selected) {
      return selected;
    }
  }
  let nominatedSucceeded: CandidatePairSummary | null = null;
  let anySucceeded: CandidatePairSummary | null = null;
  for (const pair of pairs.values()) {
    if (pair.selected) {
      return pair;
    }
    if (pair.nominated && pair.state === "succeeded" && !nominatedSucceeded) {
      nominatedSucceeded = pair;
    }
    if (pair.state === "succeeded" && !anySucceeded) {
      anySucceeded = pair;
    }
  }
  return nominatedSucceeded ?? anySucceeded;
}

/**
 * Compute jittered exponential backoff delay (30..60 s base, capped at 300 s)
 * for probing a direct path while connected via TURN relay.
 */
export function nextRelayProbeDelayMs(
  attempt: number,
  random: () => number = Math.random,
): number {
  const clamped = Math.min(1, Math.max(0, random()));
  const base =
    RELAY_PROBE_BASE_MIN_MS + Math.floor(clamped * RELAY_PROBE_JITTER_MS);
  const exponent = Math.max(0, Math.floor(attempt));
  return Math.min(RELAY_PROBE_MAX_MS, base * 2 ** exponent);
}
