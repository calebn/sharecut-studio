import { afterEach, describe, expect, it, vi } from "vitest";
import {
  checkPeerDirectChannel,
  DIRECT_CANDIDATE_TYPES,
  evaluateDirectChannelStats,
  type PeerConnectionLike,
  type StatsRecordLike,
  settledDirectChannel,
} from "./directChannelGuard";
import {
  type DataChannelLike,
  DIRECT_CHANNEL_DEFAULT_CHUNK_BYTES,
  DIRECT_CHANNEL_HIGH_WATER_BYTES,
  DIRECT_CHANNEL_LOW_WATER_BYTES,
  DIRECT_CHANNEL_MAX_CHUNK_BYTES,
  DIRECT_CHANNEL_MIN_CHUNK_BYTES,
  resolveDirectChunkSize,
  sendGuardedDirectBytes,
} from "./directChannelSend";

function buildStatsMap(
  records: StatsRecordLike[],
): Map<string, StatsRecordLike> {
  const map = new Map<string, StatsRecordLike>();
  records.forEach((rec, idx) => {
    const id = typeof rec.id === "string" && rec.id ? rec.id : `rec-${idx}`;
    map.set(id, { ...rec, id });
  });
  return map;
}

function directTransportStats(
  localType: string,
  remoteType: string,
  overrides: {
    pairState?: string;
    nominated?: boolean;
    selected?: boolean;
    relayProtocol?: string;
    dtlsState?: string;
    iceState?: string;
  } = {},
): Map<string, StatsRecordLike> {
  return buildStatsMap([
    {
      id: "T01",
      type: "transport",
      selectedCandidatePairId: "CP01",
      dtlsState: overrides.dtlsState ?? "connected",
      iceState: overrides.iceState ?? "connected",
    },
    {
      id: "CP01",
      type: "candidate-pair",
      state: overrides.pairState ?? "succeeded",
      nominated: overrides.nominated ?? true,
      selected: overrides.selected,
      localCandidateId: "L01",
      remoteCandidateId: "R01",
    },
    {
      id: "L01",
      type: "local-candidate",
      candidateType: localType,
      protocol: "udp",
      ...(overrides.relayProtocol !== undefined
        ? { relayProtocol: overrides.relayProtocol }
        : {}),
    },
    {
      id: "R01",
      type: "remote-candidate",
      candidateType: remoteType,
      protocol: "udp",
    },
  ]);
}

class FakeDataChannel implements DataChannelLike {
  readyState: RTCDataChannelState = "open";
  bufferedAmount = 0;
  bufferedAmountLowThreshold = 0;
  readonly sent: Uint8Array[] = [];
  private readonly listeners: Record<
    "bufferedamountlow" | "close" | "error",
    Set<() => void>
  > = {
    bufferedamountlow: new Set(),
    close: new Set(),
    error: new Set(),
  };
  onSend?: (chunk: Uint8Array<ArrayBuffer>) => void;

  send(data: Uint8Array<ArrayBuffer>): void {
    if (this.readyState !== "open") {
      throw new Error("channel not open");
    }
    this.sent.push(new Uint8Array(data));
    this.bufferedAmount += data.byteLength;
    this.onSend?.(data);
  }

  drainTo(amount: number): void {
    this.bufferedAmount = amount;
    if (this.bufferedAmount <= this.bufferedAmountLowThreshold) {
      for (const fn of [...this.listeners.bufferedamountlow]) fn();
    }
  }

  closeChannel(): void {
    this.readyState = "closed";
    for (const fn of [...this.listeners.close]) fn();
  }

  addEventListener(
    type: "bufferedamountlow" | "close" | "error",
    listener: () => void,
  ): void {
    this.listeners[type].add(listener);
  }

  removeEventListener(
    type: "bufferedamountlow" | "close" | "error",
    listener: () => void,
  ): void {
    this.listeners[type].delete(listener);
  }
}

describe("evaluateDirectChannelStats", () => {
  it("allows every combination of direct candidate types via transport.selectedCandidatePairId (Chromium 158 layout where pair.selected is undefined)", () => {
    for (const localType of DIRECT_CANDIDATE_TYPES) {
      for (const remoteType of DIRECT_CANDIDATE_TYPES) {
        const res = evaluateDirectChannelStats(
          directTransportStats(localType, remoteType, { selected: undefined }),
        );
        expect(res).toEqual({
          allowed: true,
          pairId: "CP01",
          localType,
          remoteType,
          resolution: "transport",
        });
      }
    }
  });

  it("normalizes uppercase and padded candidateType values", () => {
    const res = evaluateDirectChannelStats(
      directTransportStats(" HOST ", "SrFlX"),
    );
    expect(res).toEqual({
      allowed: true,
      pairId: "CP01",
      localType: "host",
      remoteType: "srflx",
      resolution: "transport",
    });
  });

  it("refuses relay candidates on local, remote, both, or via relayProtocol defense-in-depth", () => {
    const cases = [
      directTransportStats("relay", "host"),
      directTransportStats("host", "relay"),
      directTransportStats("relay", "relay"),
      directTransportStats("RELAY", "srflx"),
      directTransportStats("srflx", "srflx", { relayProtocol: "udp" }),
    ];
    for (const stats of cases) {
      const res = evaluateDirectChannelStats(stats);
      expect(res.allowed).toBe(false);
      if (!res.allowed) {
        expect(res.reason).toBe("relay_candidate");
      }
    }
  });

  it("refuses missing, empty, or non-object stats fail-closed", () => {
    for (const input of [null, undefined, new Map(), []]) {
      const res = evaluateDirectChannelStats(input);
      expect(res.allowed).toBe(false);
      if (!res.allowed) {
        expect(res.reason).toBe("missing_stats");
      }
    }
  });

  it("refuses non-succeeded or explicitly unnominated/deselected transport pairs", () => {
    for (const pairState of ["waiting", "in-progress", "failed", "frozen"]) {
      const res = evaluateDirectChannelStats(
        directTransportStats("host", "host", { pairState }),
      );
      expect(res.allowed).toBe(false);
      if (!res.allowed) expect(res.reason).toBe("pair_not_succeeded");
    }

    const unnominated = evaluateDirectChannelStats(
      directTransportStats("host", "host", { nominated: false }),
    );
    expect(unnominated.allowed).toBe(false);
    if (!unnominated.allowed) {
      expect(unnominated.reason).toBe("pair_not_nominated");
    }

    const deselected = evaluateDirectChannelStats(
      directTransportStats("host", "host", { selected: false }),
    );
    expect(deselected.allowed).toBe(false);
    if (!deselected.allowed) {
      expect(deselected.reason).toBe("pair_not_nominated");
    }
  });

  it("refuses disconnected/failed/closed transport states", () => {
    const closedDtls = evaluateDirectChannelStats(
      directTransportStats("host", "host", { dtlsState: "closed" }),
    );
    expect(closedDtls.allowed).toBe(false);
    if (!closedDtls.allowed)
      expect(closedDtls.reason).toBe("connection_not_ready");

    const failedIce = evaluateDirectChannelStats(
      directTransportStats("host", "host", { iceState: "failed" }),
    );
    expect(failedIce.allowed).toBe(false);
    if (!failedIce.allowed)
      expect(failedIce.reason).toBe("connection_not_ready");
  });

  it("refuses missing candidates or unsupported/unknown candidate types", () => {
    const missingRemote = buildStatsMap([
      { id: "T01", type: "transport", selectedCandidatePairId: "CP01" },
      {
        id: "CP01",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        localCandidateId: "L01",
        remoteCandidateId: "R-MISSING",
      },
      { id: "L01", type: "local-candidate", candidateType: "host" },
    ]);
    const res1 = evaluateDirectChannelStats(missingRemote);
    expect(res1.allowed).toBe(false);
    if (!res1.allowed) expect(res1.reason).toBe("missing_candidates");

    const unknownType = directTransportStats("host", "vpn");
    const res2 = evaluateDirectChannelStats(unknownType);
    expect(res2.allowed).toBe(false);
    if (!res2.allowed) expect(res2.reason).toBe("unsupported_candidate_type");
  });

  it("does not fall back to candidate-pair when a transport exists without selectedCandidatePairId", () => {
    const stats = buildStatsMap([
      { id: "T01", type: "transport" },
      {
        id: "CP01",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        selected: true,
        localCandidateId: "L01",
        remoteCandidateId: "R01",
      },
      { id: "L01", type: "local-candidate", candidateType: "host" },
      { id: "R01", type: "remote-candidate", candidateType: "host" },
    ]);
    const res = evaluateDirectChannelStats(stats);
    expect(res.allowed).toBe(false);
    if (!res.allowed) expect(res.reason).toBe("no_active_pair");
  });

  it("handles multiple transports fail-closed unless unambiguous or scoped by transportId", () => {
    const stats = buildStatsMap([
      { id: "T-AUDIO", type: "transport", selectedCandidatePairId: "CP-1" },
      { id: "T-DATA", type: "transport", selectedCandidatePairId: "CP-2" },
      {
        id: "CP-1",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        localCandidateId: "L1",
        remoteCandidateId: "R1",
      },
      {
        id: "CP-2",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        localCandidateId: "L2",
        remoteCandidateId: "R2",
      },
      { id: "L1", type: "local-candidate", candidateType: "host" },
      { id: "R1", type: "remote-candidate", candidateType: "srflx" },
      { id: "L2", type: "local-candidate", candidateType: "srflx" },
      { id: "R2", type: "remote-candidate", candidateType: "prflx" },
    ]);

    const ambiguous = evaluateDirectChannelStats(stats);
    expect(ambiguous.allowed).toBe(false);
    if (!ambiguous.allowed)
      expect(ambiguous.reason).toBe("ambiguous_active_pair");

    const scoped = evaluateDirectChannelStats(stats, { transportId: "T-DATA" });
    expect(scoped).toEqual({
      allowed: true,
      pairId: "CP-2",
      localType: "srflx",
      remoteType: "prflx",
      resolution: "transport",
    });

    // If any multi-transport pair uses TURN relay, surface relay_candidate specifically.
    const withRelay = new Map(stats);
    withRelay.set("R2", {
      id: "R2",
      type: "remote-candidate",
      candidateType: "relay",
    });
    const relayRes = evaluateDirectChannelStats(withRelay);
    expect(relayRes.allowed).toBe(false);
    if (!relayRes.allowed) expect(relayRes.reason).toBe("relay_candidate");
  });

  it("supports fallback candidate-pair resolution when no transport record exists (legacy WebKit/Firefox)", () => {
    const legacyArray: StatsRecordLike[] = [
      {
        id: "CP-WAIT",
        type: "candidate-pair",
        state: "waiting",
        nominated: false,
        localCandidateId: "L1",
        remoteCandidateId: "R1",
      },
      {
        id: "CP-WIN",
        type: "candidate-pair",
        state: "succeeded",
        selected: true,
        nominated: true,
        localCandidateId: "L2",
        remoteCandidateId: "R2",
      },
      { id: "L1", type: "local-candidate", candidateType: "relay" },
      { id: "R1", type: "remote-candidate", candidateType: "relay" },
      { id: "L2", type: "local-candidate", candidateType: "srflx" },
      { id: "R2", type: "remote-candidate", candidateType: "prflx" },
    ];
    const res = evaluateDirectChannelStats(legacyArray);
    expect(res).toEqual({
      allowed: true,
      pairId: "CP-WIN",
      localType: "srflx",
      remoteType: "prflx",
      resolution: "candidate-pair",
    });
  });

  it("fails closed on unnominated or ambiguous fallback candidate-pair records", () => {
    const unnominatedOnly: StatsRecordLike[] = [
      {
        id: "CP1",
        type: "candidate-pair",
        state: "succeeded",
        localCandidateId: "L1",
        remoteCandidateId: "R1",
      },
      { id: "L1", type: "local-candidate", candidateType: "host" },
      { id: "R1", type: "remote-candidate", candidateType: "host" },
    ];
    const res1 = evaluateDirectChannelStats(unnominatedOnly);
    expect(res1.allowed).toBe(false);
    if (!res1.allowed) expect(res1.reason).toBe("pair_not_nominated");

    const twoNominated: StatsRecordLike[] = [
      {
        id: "CP1",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        localCandidateId: "L1",
        remoteCandidateId: "R1",
      },
      {
        id: "CP2",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        localCandidateId: "L1",
        remoteCandidateId: "R1",
      },
      { id: "L1", type: "local-candidate", candidateType: "host" },
      { id: "R1", type: "remote-candidate", candidateType: "host" },
    ];
    const res2 = evaluateDirectChannelStats(twoNominated);
    expect(res2.allowed).toBe(false);
    if (!res2.allowed) expect(res2.reason).toBe("ambiguous_active_pair");
  });
});

describe("checkPeerDirectChannel", () => {
  it("fails closed when peer is missing, disconnected, or getStats throws", async () => {
    const r0 = await checkPeerDirectChannel(null);
    expect(r0.allowed).toBe(false);
    if (!r0.allowed) expect(r0.reason).toBe("missing_stats");

    const getStats = vi
      .fn()
      .mockResolvedValue(directTransportStats("host", "host"));
    const r1 = await checkPeerDirectChannel({
      getStats,
      connectionState: "disconnected",
    });
    expect(r1.allowed).toBe(false);
    if (!r1.allowed) expect(r1.reason).toBe("connection_not_ready");
    expect(getStats).not.toHaveBeenCalled();

    const r2 = await checkPeerDirectChannel({
      getStats: async () => {
        throw new Error("boom");
      },
      connectionState: "connected",
    });
    expect(r2.allowed).toBe(false);
    if (!r2.allowed) {
      expect(r2.reason).toBe("missing_stats");
      expect(r2.detail).toContain("boom");
    }
  });
});

describe("settledDirectChannel", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  const peer = (connectionState: RTCPeerConnectionState, local = "host") => ({
    getStats: vi.fn(async () => directTransportStats(local, "host")),
    connectionState,
  });

  it("waits for a disconnected peer that comes back", async () => {
    vi.useFakeTimers();
    const wobbly = peer("disconnected");
    const settled = settledDirectChannel(wobbly);
    await vi.advanceTimersByTimeAsync(3_000);
    wobbly.connectionState = "connected";
    await vi.advanceTimersByTimeAsync(500);
    expect(await settled).toMatchObject({ allowed: true });
  });

  it("gives up after five seconds, or when it is told to", async () => {
    vi.useFakeTimers();
    const done = vi.fn();
    void settledDirectChannel(peer("disconnected")).then(done);
    await vi.advanceTimersByTimeAsync(4_000);
    expect(done).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(done).toHaveBeenCalledWith(
      expect.objectContaining({ reason: "connection_not_ready" }),
    );

    const stop = new AbortController();
    const told = settledDirectChannel(peer("disconnected"), {
      signal: stop.signal,
    });
    stop.abort();
    expect(await told).toMatchObject({ allowed: false });
  });

  it.each([
    ["a relay", peer("connected", "relay"), "relay_candidate"],
    ["a failed connection", peer("failed"), "connection_not_ready"],
    ["a closed one", peer("closed"), "connection_not_ready"],
  ])("takes %s for final at once", async (_, final, reason) => {
    vi.useFakeTimers();
    expect(await settledDirectChannel(final)).toMatchObject({ reason });
  });
});

describe("resolveDirectChunkSize", () => {
  it("clamps chunk size safely to S7 bounds and finite sctp.maxMessageSize", () => {
    expect(resolveDirectChunkSize()).toBe(DIRECT_CHANNEL_DEFAULT_CHUNK_BYTES);
    expect(resolveDirectChunkSize(512)).toBe(DIRECT_CHANNEL_MIN_CHUNK_BYTES);
    expect(resolveDirectChunkSize(256 * 1024)).toBe(
      DIRECT_CHANNEL_MAX_CHUNK_BYTES,
    );
    expect(resolveDirectChunkSize(64 * 1024, 16 * 1024)).toBe(16 * 1024);
    expect(resolveDirectChunkSize(64 * 1024, 262_144)).toBe(
      DIRECT_CHANNEL_MAX_CHUNK_BYTES,
    );
    expect(resolveDirectChunkSize(Number.NaN, Number.POSITIVE_INFINITY)).toBe(
      DIRECT_CHANNEL_DEFAULT_CHUNK_BYTES,
    );
  });
});

describe("sendGuardedDirectBytes", () => {
  it("transfers multi-chunk binary payload byte-exactly with backpressure pacing", async () => {
    const channel = new FakeDataChannel();
    const total = 100 * 1024;
    const payload = new Uint8Array(total);
    for (let i = 0; i < total; i++) payload[i] = (i * 31) & 0xff;

    const peer: PeerConnectionLike = {
      connectionState: "connected",
      iceConnectionState: "connected",
      sctp: { maxMessageSize: 262_144 },
      getStats: vi
        .fn()
        .mockResolvedValue(directTransportStats("host", "srflx")),
    };

    channel.onSend = () => {
      if (channel.bufferedAmount >= 32 * 1024) {
        queueMicrotask(() => channel.drainTo(8 * 1024));
      }
    };

    const progressMarks: number[] = [];
    const res = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: payload,
      chunkBytes: 16 * 1024,
      lowWaterBytes: 8 * 1024,
      highWaterBytes: 32 * 1024,
      recheckIntervalBytes: 48 * 1024,
      onProgress: ({ bytesSent }) => progressMarks.push(bytesSent),
    });

    expect(res.ok).toBe(true);
    if (!res.ok) return;
    expect(res.bytesSent).toBe(total);
    expect(res.chunksSent).toBe(Math.ceil(total / (16 * 1024)));
    expect(res.backpressureWaits).toBeGreaterThan(0);
    expect(res.guardChecks).toBeGreaterThanOrEqual(2);
    expect(channel.bufferedAmountLowThreshold).toBe(8 * 1024);
    expect(progressMarks.at(-1)).toBe(total);

    const reassembled = new Uint8Array(total);
    let offset = 0;
    for (const chunk of channel.sent) {
      reassembled.set(chunk, offset);
      offset += chunk.byteLength;
    }
    expect(reassembled).toEqual(payload);
  });

  it("sends zero bytes when initial guard refuses a TURN relay pair", async () => {
    const channel = new FakeDataChannel();
    const peer: PeerConnectionLike = {
      connectionState: "connected",
      getStats: vi
        .fn()
        .mockResolvedValue(directTransportStats("host", "relay")),
    };

    const res = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(32 * 1024),
    });

    expect(res.ok).toBe(false);
    if (!res.ok) {
      expect(res.reason).toBe("guard_refused");
      expect(res.guard?.reason).toBe("relay_candidate");
      expect(res.bytesSent).toBe(0);
    }
    expect(channel.sent).toHaveLength(0);
  });

  it("aborts immediately on mid-transfer ICE restart onto a TURN relay pair", async () => {
    const channel = new FakeDataChannel();
    const getStats = vi
      .fn()
      .mockResolvedValueOnce(directTransportStats("host", "host"))
      .mockResolvedValueOnce(directTransportStats("relay", "srflx"));
    const peer: PeerConnectionLike = {
      connectionState: "connected",
      getStats,
    };

    // Keep bufferedAmount low so re-check triggers via recheckIntervalBytes.
    channel.onSend = () => {
      channel.bufferedAmount = 0;
    };

    const res = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(64 * 1024),
      chunkBytes: 16 * 1024,
      recheckIntervalBytes: 32 * 1024,
    });

    expect(res.ok).toBe(false);
    if (!res.ok) {
      expect(res.reason).toBe("guard_refused");
      expect(res.guard?.reason).toBe("relay_candidate");
      expect(res.bytesSent).toBe(32 * 1024);
      expect(res.chunksSent).toBe(2);
    }
    expect(channel.sent).toHaveLength(2);
  });

  it("re-checks guard after backpressure drain and refuses relay before resuming", async () => {
    const channel = new FakeDataChannel();
    const getStats = vi
      .fn()
      .mockResolvedValueOnce(directTransportStats("srflx", "srflx"))
      .mockResolvedValueOnce(directTransportStats("srflx", "relay"));
    const peer: PeerConnectionLike = {
      connectionState: "connected",
      getStats,
    };

    channel.onSend = () => {
      if (channel.bufferedAmount >= 32 * 1024) {
        queueMicrotask(() => channel.drainTo(0));
      }
    };

    const res = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(64 * 1024),
      chunkBytes: 16 * 1024,
      lowWaterBytes: 8 * 1024,
      highWaterBytes: 32 * 1024,
      recheckIntervalBytes: DIRECT_CHANNEL_HIGH_WATER_BYTES,
    });

    expect(res.ok).toBe(false);
    if (!res.ok) {
      expect(res.reason).toBe("guard_refused");
      expect(res.guard?.reason).toBe("relay_candidate");
      expect(res.backpressureWaits).toBe(1);
      expect(res.bytesSent).toBe(32 * 1024);
    }
  });

  it("unblocks cleanly without deadlock if the channel closes during backpressure wait", async () => {
    const channel = new FakeDataChannel();
    const peer: PeerConnectionLike = {
      connectionState: "connected",
      getStats: vi.fn().mockResolvedValue(directTransportStats("host", "host")),
    };

    channel.onSend = () => {
      if (channel.bufferedAmount >= 16 * 1024) {
        queueMicrotask(() => channel.closeChannel());
      }
    };

    const res = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(48 * 1024),
      chunkBytes: 16 * 1024,
      lowWaterBytes: 4 * 1024,
      highWaterBytes: 16 * 1024,
    });

    expect(res.ok).toBe(false);
    if (!res.ok) {
      expect(res.reason).toBe("channel_not_open");
      expect(res.backpressureWaits).toBe(1);
      expect(res.bytesSent).toBe(16 * 1024);
    }
  });

  it("goes on in an engine that never says its buffer drained", async () => {
    const channel = new FakeDataChannel();
    channel.addEventListener = () => undefined;
    const peer: PeerConnectionLike = {
      connectionState: "connected",
      getStats: vi.fn().mockResolvedValue(directTransportStats("host", "host")),
    };
    channel.onSend = () => {
      setTimeout(() => {
        channel.bufferedAmount = 0;
      }, 10);
    };
    const res = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(32 * 1024),
      chunkBytes: 16 * 1024,
      lowWaterBytes: 4 * 1024,
      highWaterBytes: 16 * 1024,
    });
    expect(res).toMatchObject({ ok: true, bytesSent: 32 * 1024 });
  });

  it("respects AbortSignal before start and during backpressure wait, and catches send throws", async () => {
    const channel = new FakeDataChannel();
    const peer: PeerConnectionLike = {
      connectionState: "connected",
      getStats: vi.fn().mockResolvedValue(directTransportStats("host", "host")),
    };

    const preAborted = new AbortController();
    preAborted.abort();
    const r0 = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(16 * 1024),
      signal: preAborted.signal,
    });
    expect(r0.ok).toBe(false);
    if (!r0.ok) expect(r0.reason).toBe("aborted");

    const midAbort = new AbortController();
    channel.onSend = () => {
      if (channel.bufferedAmount >= 16 * 1024) {
        queueMicrotask(() => midAbort.abort());
      }
    };
    const r1 = await sendGuardedDirectBytes({
      channel,
      peer,
      bytes: new Uint8Array(48 * 1024),
      chunkBytes: 16 * 1024,
      lowWaterBytes: 4 * 1024,
      highWaterBytes: 16 * 1024,
      signal: midAbort.signal,
    });
    expect(r1.ok).toBe(false);
    if (!r1.ok) {
      expect(r1.reason).toBe("aborted");
      expect(r1.bytesSent).toBe(16 * 1024);
    }

    const throwingChannel = new FakeDataChannel();
    throwingChannel.send = () => {
      throw new Error("SCTP send queue full");
    };
    const r2 = await sendGuardedDirectBytes({
      channel: throwingChannel,
      peer,
      bytes: new Uint8Array(16 * 1024),
      lowWaterBytes: DIRECT_CHANNEL_LOW_WATER_BYTES,
      highWaterBytes: DIRECT_CHANNEL_HIGH_WATER_BYTES,
    });
    expect(r2.ok).toBe(false);
    if (!r2.ok) {
      expect(r2.reason).toBe("send_failed");
      expect(r2.detail).toContain("SCTP send queue full");
    }
  });

  it("validates direct pair even for a 0-byte payload", async () => {
    const channel = new FakeDataChannel();
    const directPeer: PeerConnectionLike = {
      connectionState: "connected",
      getStats: vi.fn().mockResolvedValue(directTransportStats("host", "host")),
    };
    const ok = await sendGuardedDirectBytes({
      channel,
      peer: directPeer,
      bytes: new Uint8Array(0),
    });
    expect(ok.ok).toBe(true);
    if (ok.ok) {
      expect(ok.bytesSent).toBe(0);
      expect(ok.chunksSent).toBe(0);
      expect(ok.guardChecks).toBe(1);
    }

    const relayPeer: PeerConnectionLike = {
      connectionState: "connected",
      getStats: vi
        .fn()
        .mockResolvedValue(directTransportStats("relay", "host")),
    };
    const refused = await sendGuardedDirectBytes({
      channel,
      peer: relayPeer,
      bytes: new Uint8Array(0),
    });
    expect(refused.ok).toBe(false);
    if (!refused.ok) expect(refused.reason).toBe("guard_refused");
  });
});
