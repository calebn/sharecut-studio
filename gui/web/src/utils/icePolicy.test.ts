import { describe, expect, it } from "vitest";
import {
  DEFAULT_ICE_SERVERS,
  extractSelectedCandidatePair,
  nextRelayProbeDelayMs,
  resolveEffectiveIceServers,
  shouldRefreshIceServers,
} from "./icePolicy";

function statsReport(entries: Array<Record<string, unknown>>): RTCStatsReport {
  const map = new Map<string, Record<string, unknown>>();
  for (const [index, entry] of entries.entries()) {
    const id = typeof entry.id === "string" ? entry.id : `stat-${index}`;
    map.set(id, { id, ...entry });
  }
  return map as unknown as RTCStatsReport;
}

describe("resolveEffectiveIceServers", () => {
  it("falls back to DEFAULT_ICE_SERVERS when servers are missing or empty", () => {
    expect(resolveEffectiveIceServers(undefined, null, 1_000)).toEqual(
      DEFAULT_ICE_SERVERS,
    );
    expect(resolveEffectiveIceServers(null, null, 1_000)).toEqual(
      DEFAULT_ICE_SERVERS,
    );
    expect(resolveEffectiveIceServers([], null, 1_000)).toEqual(
      DEFAULT_ICE_SERVERS,
    );
  });

  it("shallow-clones valid entries when not expired without mutating caller input", () => {
    const input: RTCIceServer[] = [
      { urls: ["stun:stun.example.test:3478"] },
      {
        urls: ["turns:turn.example.test:443?transport=tcp"],
        username: "1700003600:room",
        credential: "ephemeral-secret",
      },
    ];
    const resolved = resolveEffectiveIceServers(input, 200_000, 100_000);
    expect(resolved).toEqual(input);
    expect(resolved).not.toBe(input);
    expect(resolved[0]).not.toBe(input[0]);
    expect(resolved[1]?.urls).not.toBe(input[1]?.urls);
  });

  it("strips TURN entries and credentials once expired and preserves valid STUN", () => {
    const input: RTCIceServer[] = [
      { urls: ["stun:stun.custom.test:3478"] },
      {
        urls: [
          "turn:turn.example.test:3478?transport=udp",
          "turns:turn.example.test:443?transport=tcp",
        ],
        username: "1700003600:room",
        credential: "expired-secret",
      },
    ];
    const resolved = resolveEffectiveIceServers(input, 100_000, 100_000);
    expect(resolved).toEqual([{ urls: ["stun:stun.custom.test:3478"] }]);
    expect(JSON.stringify(resolved)).not.toContain("expired-secret");
    expect(JSON.stringify(resolved)).not.toContain("turn:");
  });

  it("falls back to DEFAULT_ICE_SERVERS when expired config only had TURN", () => {
    const input: RTCIceServer[] = [
      {
        urls: "turns:turn.example.test:443?transport=tcp",
        username: "1700003600:room",
        credential: "expired-secret",
      },
    ];
    expect(resolveEffectiveIceServers(input, 50_000, 60_000)).toEqual(
      DEFAULT_ICE_SERVERS,
    );
  });
});

describe("shouldRefreshIceServers", () => {
  it("returns false without expiry or outside the refresh margin", () => {
    expect(shouldRefreshIceServers(null, 100_000)).toBe(false);
    expect(shouldRefreshIceServers(undefined, 100_000)).toBe(false);
    expect(shouldRefreshIceServers(200_000, 139_999)).toBe(false);
  });

  it("returns true within or past the refresh margin", () => {
    expect(shouldRefreshIceServers(200_000, 140_000)).toBe(true);
    expect(shouldRefreshIceServers(200_000, 200_000)).toBe(true);
    expect(shouldRefreshIceServers(200_000, 195_000, 10_000)).toBe(true);
  });
});

describe("extractSelectedCandidatePair", () => {
  it("resolves transport selectedCandidatePairId with RTT, jitter, packetsLost, and zero PII/credentials", () => {
    const report = statsReport([
      {
        id: "t1",
        type: "transport",
        selectedCandidatePairId: "pair-relay",
      },
      {
        id: "pair-direct",
        type: "candidate-pair",
        localCandidateId: "lc-host",
        remoteCandidateId: "rc-srflx",
        state: "succeeded",
        nominated: true,
        currentRoundTripTime: 0.012,
      },
      {
        id: "pair-relay",
        type: "candidate-pair",
        localCandidateId: "lc-relay",
        remoteCandidateId: "rc-srflx",
        state: "succeeded",
        nominated: true,
        currentRoundTripTime: 0.042,
      },
      {
        id: "lc-relay",
        type: "local-candidate",
        candidateType: "relay",
        address: "198.51.100.10",
        ip: "198.51.100.10",
        port: 54321,
        relatedAddress: "10.0.0.5",
        username: "secret-user",
        credential: "secret-cred",
      },
      {
        id: "rc-srflx",
        type: "remote-candidate",
        candidateType: "srflx",
        address: "203.0.113.7",
        port: 43210,
      },
      {
        id: "in-audio",
        type: "inbound-rtp",
        kind: "audio",
        jitter: 0.0085,
        packetsLost: 3,
      },
      {
        id: "in-video",
        type: "inbound-rtp",
        kind: "video",
        jitter: 0.99,
        packetsLost: 999,
      },
    ]);

    const path = extractSelectedCandidatePair("p_guest", report, 123_456);
    expect(path).toEqual({
      peerId: "p_guest",
      localType: "relay",
      remoteType: "srflx",
      viaRelay: true,
      rttMs: 42,
      jitterMs: 8.5,
      packetsLost: 3,
      observedAtMs: 123_456,
    });
    const serialized = JSON.stringify(path);
    expect(serialized).not.toContain("198.51.100.10");
    expect(serialized).not.toContain("203.0.113.7");
    expect(serialized).not.toContain("10.0.0.5");
    expect(serialized).not.toContain("secret-user");
    expect(serialized).not.toContain("secret-cred");
    expect(serialized).not.toContain("54321");
  });

  it("falls back to selected, nominated+succeeded, then succeeded candidate pairs", () => {
    const nominated = extractSelectedCandidatePair(
      "p_a",
      statsReport([
        {
          id: "p1",
          type: "candidate-pair",
          localCandidateId: "l1",
          remoteCandidateId: "r1",
          state: "succeeded",
          nominated: false,
        },
        {
          id: "p2",
          type: "candidate-pair",
          localCandidateId: "l2",
          remoteCandidateId: "r2",
          state: "succeeded",
          nominated: true,
          currentRoundTripTime: 0.014,
        },
        { id: "l1", type: "local-candidate", candidateType: "relay" },
        { id: "r1", type: "remote-candidate", candidateType: "relay" },
        { id: "l2", type: "local-candidate", candidateType: "host" },
        { id: "r2", type: "remote-candidate", candidateType: "prflx" },
      ]),
      500,
    );
    expect(nominated).toEqual({
      peerId: "p_a",
      localType: "host",
      remoteType: "prflx",
      viaRelay: false,
      rttMs: 14,
      jitterMs: null,
      packetsLost: null,
      observedAtMs: 500,
    });

    const none = extractSelectedCandidatePair("p_a", statsReport([]), 500);
    expect(none).toBeNull();
  });

  it("extracts availableOutgoingBitrateBps when reported on the active candidate pair", () => {
    const path = extractSelectedCandidatePair(
      "p_b",
      statsReport([
        {
          id: "pair-1",
          type: "candidate-pair",
          localCandidateId: "l1",
          remoteCandidateId: "r1",
          state: "succeeded",
          selected: true,
          currentRoundTripTime: 0.025,
          availableOutgoingBitrate: 4_500_000,
        },
        { id: "l1", type: "local-candidate", candidateType: "host" },
        { id: "r1", type: "remote-candidate", candidateType: "srflx" },
      ]),
      900,
    );
    expect(path).toMatchObject({
      peerId: "p_b",
      rttMs: 25,
      availableOutgoingBitrateBps: 4_500_000,
      observedAtMs: 900,
    });
  });
});

describe("nextRelayProbeDelayMs", () => {
  it("applies 30..60s jittered base and exponential backoff capped at 300s", () => {
    expect(nextRelayProbeDelayMs(0, () => 0)).toBe(30_000);
    expect(nextRelayProbeDelayMs(0, () => 0.5)).toBe(45_000);
    expect(nextRelayProbeDelayMs(0, () => 0.99999)).toBe(59_999);
    expect(nextRelayProbeDelayMs(1, () => 0)).toBe(60_000);
    expect(nextRelayProbeDelayMs(2, () => 0)).toBe(120_000);
    expect(nextRelayProbeDelayMs(3, () => 0)).toBe(240_000);
    expect(nextRelayProbeDelayMs(4, () => 0)).toBe(300_000);
    expect(nextRelayProbeDelayMs(10, () => 0.9)).toBe(300_000);
  });
});
