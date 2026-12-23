import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_ICE_SERVERS,
  type PeerCandidatePath,
  RecordMesh,
} from "./mesh";

type FakeSender = {
  track: { kind: string; enabled: boolean } | null;
  replaceTrack: (track: MediaStreamTrack | null) => Promise<void>;
};

type FakeDataChannel = {
  label: string;
  readyState: "open" | "closed";
};

class FakePC {
  signalingState = "stable";
  iceConnectionState: RTCIceConnectionState = "new";
  localDescription: { type: string; sdp: string } | null = null;
  remoteDescription: { type: string; sdp: string } | null = null;
  iceServers: RTCIceServer[];
  iceTransportPolicy?: RTCIceTransportPolicy;
  configs: RTCConfiguration[] = [];
  callLog: string[] = [];
  offerOptions: Array<RTCOfferOptions | undefined> = [];
  restartIceCalls = 0;
  senders: FakeSender[] = [];
  transceivers: { direction: string }[] = [];
  sctp: { transport: { iceTransport: EventTarget } } | null = null;
  dataChannels: FakeDataChannel[] = [];
  closed = false;
  stats: Array<Record<string, unknown>> = [];
  failNextRestartOffer = false;
  onicecandidate:
    | ((ev: {
        candidate: { toJSON: () => RTCIceCandidateInit } | null;
      }) => void)
    | null = null;
  ontrack:
    | ((ev: { streams: MediaStream[]; track: MediaStreamTrack }) => void)
    | null = null;
  onnegotiationneeded: (() => void) | null = null;
  oniceconnectionstatechange: (() => void) | null = null;

  constructor(config: RTCConfiguration) {
    this.iceServers = config.iceServers ?? [];
    this.iceTransportPolicy = config.iceTransportPolicy;
    this.configs.push(config);
  }

  setConfiguration(config: RTCConfiguration) {
    this.callLog.push("setConfiguration");
    this.iceServers = config.iceServers ?? [];
    this.iceTransportPolicy = config.iceTransportPolicy;
    this.configs.push(config);
  }

  restartIce() {
    this.restartIceCalls += 1;
  }

  createDataChannel(label: string): FakeDataChannel {
    const channel: FakeDataChannel = { label, readyState: "open" };
    this.dataChannels.push(channel);
    return channel;
  }

  async getStats(): Promise<RTCStatsReport> {
    this.callLog.push("getStats");
    const map = new Map<string, Record<string, unknown>>();
    for (const [index, entry] of this.stats.entries()) {
      const id = typeof entry.id === "string" ? entry.id : `s-${index}`;
      map.set(id, { id, ...entry });
    }
    return map as unknown as RTCStatsReport;
  }

  emitIceState(state: RTCIceConnectionState) {
    this.iceConnectionState = state;
    this.oniceconnectionstatechange?.();
  }

  addTransceiver(_kind: string, init: { direction: string }) {
    const sender: FakeSender = {
      track: null,
      replaceTrack: async (track) => {
        sender.track = track as FakeSender["track"];
      },
    };
    this.senders.push(sender);
    this.transceivers.push({ direction: init.direction });
    queueMicrotask(() => this.onnegotiationneeded?.());
    return { direction: init.direction, sender };
  }

  getSenders() {
    return this.senders;
  }

  addTrack(track: MediaStreamTrack) {
    const sender: FakeSender = {
      track: track as FakeSender["track"],
      replaceTrack: async (next) => {
        sender.track = next as FakeSender["track"];
      },
    };
    this.senders.push(sender);
    return sender;
  }

  async createOffer(options?: RTCOfferOptions) {
    this.callLog.push("createOffer");
    this.offerOptions.push(options);
    if (options?.iceRestart && this.failNextRestartOffer) {
      this.failNextRestartOffer = false;
      throw new Error("iceRestart offer failed");
    }
    return {
      type: "offer" as const,
      sdp: options?.iceRestart ? "restart-offer-sdp" : "offer-sdp",
    };
  }

  async createAnswer() {
    this.callLog.push("createAnswer");
    return { type: "answer" as const, sdp: "answer-sdp" };
  }

  async setLocalDescription(desc: { type: string; sdp: string }) {
    this.localDescription = desc;
    this.signalingState = desc.type === "offer" ? "have-local-offer" : "stable";
  }

  async setRemoteDescription(desc: { type: string; sdp: string }) {
    this.callLog.push("setRemoteDescription");
    this.remoteDescription = desc;
    this.signalingState =
      desc.type === "offer" ? "have-remote-offer" : "stable";
  }

  async addIceCandidate(_candidate: RTCIceCandidateInit | null) {
    return;
  }

  close() {
    this.closed = true;
    for (const channel of this.dataChannels) {
      channel.readyState = "closed";
    }
  }
}

function track(): MediaStreamTrack {
  return { kind: "audio", enabled: true } as MediaStreamTrack;
}

function stream(): MediaStream {
  const audio = track();
  return {
    getAudioTracks: () => [audio],
  } as MediaStream;
}

async function flush(): Promise<void> {
  for (let i = 0; i < 8; i += 1) {
    await Promise.resolve();
  }
}

describe("RecordMesh", () => {
  it("producers only add recvonly transceivers and never send", async () => {
    const created: FakePC[] = [];
    const sent: unknown[] = [];
    const mesh = new RecordMesh({
      localId: "P",
      role: "producer",
      localStream: stream(),
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["A"]);
    await flush();
    expect(created[0]?.transceivers).toEqual([{ direction: "recvonly" }]);
    expect(created[0]?.senders[0]?.track).toBeNull();
    mesh.setLocalStream(stream());
    await flush();
    expect(created[0]?.senders[0]?.track).toBeNull();
    mesh.dispose();
  });

  it("recorded peers attach the local send track and mute disables it", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await flush();
    await flush();
    expect(created[0]?.transceivers).toEqual([]);
    expect(created[0]?.senders).toHaveLength(1);
    expect(created[0]?.senders[0]?.track?.kind).toBe("audio");
    mesh.setSendEnabled(false);
    expect(created[0]?.senders[0]?.track?.enabled).toBe(false);
    mesh.dispose();
  });

  it("makes a pair's first offer from the impolite side, mic or not", async () => {
    const sent: Array<{ to: string; description?: { type: string } }> = [];
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: null,
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await flush();
    expect(created[0]?.transceivers).toEqual([{ direction: "sendrecv" }]);
    expect(sent.filter((r) => r.description?.type === "offer")).toHaveLength(1);
    mesh.dispose();
  });

  it("waits for the impolite peer's offer and answers it", async () => {
    const sent: Array<{ to: string; description?: { type: string } }> = [];
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "B",
      role: "guest",
      localStream: stream(),
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["A"]);
    await flush();
    expect(sent.some((row) => row.description?.type === "offer")).toBe(false);
    await mesh.handleSignal({
      type: "Signal",
      from: "A",
      to: "B",
      description: { type: "offer", sdp: "remote-offer" },
    });
    expect(sent.some((row) => row.description?.type === "answer")).toBe(true);
    mesh.syncPeers([]);
    expect(created[0]?.closed).toBe(true);
    mesh.dispose();
  });

  it("does not offer again after answering when the send track is already attached", async () => {
    const sent: Array<{ to: string; description?: { type: string } }> = [];
    const mesh = new RecordMesh({
      localId: "B",
      role: "guest",
      localStream: stream(),
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) =>
        new FakePC(config) as unknown as RTCPeerConnection,
    });
    mesh.syncPeers(["A"]);
    await flush();
    const offersBefore = sent.filter(
      (row) => row.description?.type === "offer",
    ).length;
    await mesh.handleSignal({
      type: "Signal",
      from: "A",
      to: "B",
      description: { type: "offer", sdp: "remote-offer" },
    });
    mesh.setLocalStream(stream());
    await flush();
    const offersAfter = sent.filter(
      (row) => row.description?.type === "offer",
    ).length;
    expect(offersAfter).toBe(offersBefore);
    mesh.dispose();
  });

  it("ignores signals from peers that are not on the roster", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await mesh.handleSignal({
      type: "Signal",
      from: "zombie",
      to: "A",
      description: { type: "offer", sdp: "x" },
    });
    expect(created).toHaveLength(1);
    mesh.dispose();
  });

  it("does not open peers from signals after dispose", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await flush();
    expect(created).toHaveLength(1);
    mesh.dispose();
    expect(created[0]?.closed).toBe(true);
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "offer", sdp: "late" },
    });
    expect(created).toHaveLength(1);
  });

  it("reports negotiation failures through onError", async () => {
    const errors: unknown[] = [];
    class BoomPC extends FakePC {
      async setRemoteDescription(): Promise<void> {
        throw new Error("setRemote failed");
      }
    }
    const mesh = new RecordMesh({
      localId: "C",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      onError: (err) => {
        errors.push(err);
      },
      createPeer: (config) =>
        new BoomPC(config) as unknown as RTCPeerConnection,
    });
    mesh.syncPeers(["B"]);
    await flush();
    await expect(
      mesh.handleSignal({
        type: "Signal",
        from: "B",
        to: "C",
        description: { type: "offer", sdp: "x" },
      }),
    ).rejects.toThrow("setRemote failed");
    await flush();
    expect(
      errors.some(
        (err) => err instanceof Error && err.message === "setRemote failed",
      ),
    ).toBe(true);
    mesh.dispose();
  });

  it("reconnects a live peer by closing the PC and re-offering once", async () => {
    const created: FakePC[] = [];
    const sent: Array<{ to: string; description?: { type: string } }> = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await flush();
    expect(created).toHaveLength(1);
    const offersBefore = sent.filter(
      (row) => row.description?.type === "offer",
    ).length;
    expect(created[0]?.senders[0]?.track?.kind).toBe("audio");
    mesh.reconnectPeer("B");
    mesh.reconnectPeer("B");
    await flush();
    await flush();
    expect(created).toHaveLength(2);
    expect(created[0]?.closed).toBe(true);
    const offersAfter = sent.filter(
      (row) => row.description?.type === "offer",
    ).length;
    expect(offersAfter).toBe(offersBefore + 1);
    expect(created[1]?.senders[0]?.track?.kind).toBe("audio");
    mesh.dispose();
  });

  it("does not reconnect a peer that is not on the roster", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await flush();
    mesh.reconnectPeer("zombie");
    await flush();
    expect(created).toHaveLength(1);
    mesh.dispose();
  });

  it("reconnects when syncPeers sees a generation change on a live peer", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers([{ id: "B", gen: 1 }]);
    await flush();
    expect(created).toHaveLength(1);
    mesh.syncPeers([{ id: "B", gen: 2 }]);
    await flush();
    await flush();
    expect(created).toHaveLength(2);
    expect(created[0]?.closed).toBe(true);
    mesh.dispose();
  });

  it("reconnects once more if a gen arrives while reconnecting", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers([{ id: "B", gen: 1 }]);
    await flush();
    mesh.syncPeers([{ id: "B", gen: 2 }]);
    mesh.syncPeers([{ id: "B", gen: 3 }]);
    await flush();
    await flush();
    await flush();
    expect(created.length).toBeGreaterThanOrEqual(3);
    expect(created[0]?.closed).toBe(true);
    mesh.dispose();
  });

  it("reads a signal's connected_wall_ms as this page's own connection", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "C",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers([{ id: "B", gen: 9 }], 5);
    await flush();
    const offer = (connected_wall_ms: number, sdp: string) =>
      mesh.handleSignal({
        type: "Signal",
        from: "B",
        to: "C",
        connected_wall_ms,
        description: { type: "offer", sdp },
      });
    await offer(4, "for an earlier connection of this page");
    expect(created[0]?.remoteDescription).toBeNull();
    await offer(5, "current");
    expect(created[0]?.remoteDescription?.sdp).toBe("current");
    await offer(6, "newer than the roster this page holds");
    expect(created[0]?.remoteDescription?.sdp).toBe(
      "newer than the roster this page holds",
    );
    mesh.dispose();
  });

  it("sends on the audio transceiver that a peer's offer created", async () => {
    const offered = { direction: "recvonly" };
    class OfferedPC extends FakePC {
      override async setRemoteDescription(desc: { type: string; sdp: string }) {
        await super.setRemoteDescription(desc);
        const sender: FakeSender = {
          track: null,
          replaceTrack: async (next) => {
            sender.track = next as FakeSender["track"];
          },
        };
        this.senders.push(sender);
        Object.assign(offered, {
          sender,
          receiver: { track: { kind: "audio" } },
        });
      }
      getTransceivers() {
        return "sender" in offered ? [offered] : [];
      }
    }
    const created: OfferedPC[] = [];
    const sent: Array<{ description?: { type: string } }> = [];
    const mesh = new RecordMesh({
      localId: "C",
      role: "guest",
      localStream: null,
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new OfferedPC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "C",
      description: { type: "offer", sdp: "remote" },
    });
    mesh.setLocalStream(stream());
    await flush();
    await flush();
    expect(created[0]?.senders).toHaveLength(1);
    expect(created[0]?.senders[0]?.track?.kind).toBe("audio");
    expect(offered.direction).toBe("sendrecv");
    mesh.dispose();
  });

  it("applies an offer that arrived before the roster listed its sender", async () => {
    const created: FakePC[] = [];
    const sent: Array<{ description?: { type: string } }> = [];
    const mesh = new RecordMesh({
      localId: "C",
      role: "guest",
      localStream: null,
      send: (payload) => sent.push(payload),
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "C",
      description: { type: "offer", sdp: "early" },
    });
    expect(created).toHaveLength(0);
    mesh.syncPeers(["B"]);
    await flush();
    await flush();
    expect(created[0]?.remoteDescription?.sdp).toBe("early");
    expect(sent.map((row) => row.description?.type)).toEqual(["answer"]);
    mesh.dispose();
  });

  it("clears reconnecting on dispose so later signals do not reopen", async () => {
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers([{ id: "B", gen: 1 }]);
    await flush();
    mesh.reconnectPeer("B");
    mesh.dispose();
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      connected_wall_ms: 1,
      description: { type: "offer", sdp: "late" },
    });
    expect(created).toHaveLength(2);
    expect(created.every((pc) => pc.closed)).toBe(true);
  });
});

function pairStats(
  localType: string,
  remoteType: string,
  metrics: { rtt?: number; jitter?: number; lost?: number } = {},
): Array<Record<string, unknown>> {
  return [
    { id: "tr-1", type: "transport", selectedCandidatePairId: "pair-1" },
    {
      id: "pair-1",
      type: "candidate-pair",
      localCandidateId: "lc-1",
      remoteCandidateId: "rc-1",
      state: "succeeded",
      nominated: true,
      currentRoundTripTime: metrics.rtt ?? 0.032,
    },
    {
      id: "lc-1",
      type: "local-candidate",
      candidateType: localType,
      address: "198.51.100.44",
      ip: "198.51.100.44",
      port: 44444,
      relatedAddress: "10.0.0.8",
    },
    {
      id: "rc-1",
      type: "remote-candidate",
      candidateType: remoteType,
      address: "203.0.113.99",
      port: 55555,
    },
    {
      id: "in-1",
      type: "inbound-rtp",
      kind: "audio",
      jitter: metrics.jitter ?? 0.004,
      packetsLost: metrics.lost ?? 1,
    },
  ];
}

describe("RecordMesh ICE expiry, refresh, promote-back-to-direct, and network triggers", () => {
  const originalConnection = Object.getOwnPropertyDescriptor(
    navigator,
    "connection",
  );

  afterEach(() => {
    vi.useRealTimers();
    if (originalConnection) {
      Object.defineProperty(navigator, "connection", originalConnection);
    } else {
      Reflect.deleteProperty(navigator, "connection");
    }
  });

  it("drops expired TURN servers to STUN-only and refreshes credentials before ICE restart", async () => {
    let clockMs = 1_000_000;
    const created: FakePC[] = [];
    const refresh = vi.fn(async () => ({
      iceServers: [
        { urls: ["stun:stun.example.test:3478"] },
        {
          urls: ["turns:turn.example.test:443?transport=tcp"],
          username: "fresh-user",
          credential: "fresh-cred",
        },
      ],
      expiresAtMs: clockMs + 3_600_000,
    }));

    // Expired initial TURN-only config falls back to DEFAULT_ICE_SERVERS.
    const expiredMesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      now: () => clockMs,
      iceServers: [
        {
          urls: ["turns:expired.example.test:443?transport=tcp"],
          username: "old-user",
          credential: "old-cred",
        },
      ],
      iceExpiresAtMs: clockMs - 1,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    expiredMesh.syncPeers(["B"]);
    await flush();
    expect(created[0]?.iceServers).toEqual(DEFAULT_ICE_SERVERS);
    expiredMesh.dispose();

    // Active TURN nearing expiry refreshes before ICE restart and updates setConfiguration.
    created.length = 0;
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      now: () => clockMs,
      iceServers: [
        { urls: ["stun:stun.example.test:3478"] },
        {
          urls: ["turns:turn.example.test:443?transport=tcp"],
          username: "initial-user",
          credential: "initial-cred",
        },
      ],
      iceExpiresAtMs: clockMs + 120_000,
      refreshIceServers: refresh,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    mesh.syncPeers(["B"]);
    await flush();
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-1" },
    });

    // Advance into the 60 s refresh margin.
    clockMs += 90_000;
    const restarted = await mesh.restartPeerIce("B", "manual");
    expect(restarted).toBe(true);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(created[0]?.iceServers[1]?.username).toBe("fresh-user");
    expect(created[0]?.configs.length).toBeGreaterThanOrEqual(2);
    mesh.dispose();
  });

  it("promotes off forced relay to direct via jittered ICE restart without dropping audio or data channel", async () => {
    vi.useFakeTimers();
    let clockMs = 500_000;
    const created: FakePC[] = [];
    const sent: Array<{
      to: string;
      description?: { type: string; sdp: string };
    }> = [];
    const gone: string[] = [];
    const observed: PeerCandidatePath[] = [];

    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: (payload) =>
        sent.push(
          payload as {
            to: string;
            description?: { type: string; sdp: string };
          },
        ),
      onRemoteTrack: () => undefined,
      onRemoteGone: (id) => gone.push(id),
      onCandidatePath: (path) => observed.push(path),
      now: () => clockMs,
      random: () => 0.25, // 30_000 + floor(0.25 * 30_000) = 37_500 ms
      iceTransportPolicy: "relay",
      iceServers: [
        { urls: ["stun:stun.example.test:3478"] },
        {
          urls: ["turns:turn.example.test:443?transport=tcp"],
          username: "turn-user-secret",
          credential: "turn-cred-secret",
        },
      ],
      iceExpiresAtMs: clockMs + 3_600_000,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    mesh.syncPeers(["B"]);
    await flush();
    const pc = created[0]!;
    expect(pc.iceTransportPolicy).toBe("relay");

    // Simulate active remote audio + open data channel on the connection.
    const dc = pc.createDataChannel("telemetry");
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-initial" },
    });

    pc.stats = pairStats("relay", "srflx", {
      rtt: 0.055,
      jitter: 0.009,
      lost: 2,
    });
    pc.emitIceState("connected");
    await flush();

    expect(observed).toHaveLength(1);
    expect(observed[0]?.viaRelay).toBe(true);
    expect(mesh.getDiagnostics().viaRelay).toBe(true);
    expect(mesh.getDiagnostics().restartCount).toBe(0);

    // Before jittered 37.5s delay elapses, no ICE restart offer is sent.
    await vi.advanceTimersByTimeAsync(37_400);
    expect(pc.restartIceCalls).toBe(0);

    // At 37.5s, promote-back-to-direct triggers iceRestart without dropping peer or data channel.
    clockMs += 37_500;
    await vi.advanceTimersByTimeAsync(200);
    await flush();
    expect(pc.restartIceCalls).toBe(1);
    expect(pc.offerOptions.at(-1)).toEqual({ iceRestart: true });
    expect(sent.at(-1)?.description?.sdp).toBe("restart-offer-sdp");
    expect(gone).toEqual([]);
    expect(pc.closed).toBe(false);
    expect(dc.readyState).toBe("open");

    // Answer the restart offer and simulate promotion to direct srflx/host pair.
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-direct" },
    });
    mesh.updateIceServers([{ urls: ["stun:stun.example.test:3478"] }], null);
    pc.stats = pairStats("host", "srflx", {
      rtt: 0.015,
      jitter: 0.002,
      lost: 0,
    });
    clockMs += 500;
    pc.emitIceState("connected");
    await flush();

    const diag = mesh.getDiagnostics();
    expect(diag.viaRelay).toBe(false);
    expect(diag.restartCount).toBe(1);
    expect(diag.peers.B).toEqual({
      peerId: "B",
      localType: "host",
      remoteType: "srflx",
      viaRelay: false,
      rttMs: 15,
      jitterMs: 2,
      packetsLost: 0,
      observedAtMs: clockMs,
    });
    const diagJson = JSON.stringify(diag);
    expect(diagJson).not.toContain("turn-user-secret");
    expect(diagJson).not.toContain("turn-cred-secret");
    expect(diagJson).not.toContain("198.51.100.44");
    expect(diagJson).not.toContain("203.0.113.99");

    // Once direct, relay timer is cleared and no further probe restarts fire.
    await vi.advanceTimersByTimeAsync(300_000);
    expect(pc.restartIceCalls).toBe(1);

    // If relay returns later, backoff was reset to attempt 0 (37.5s, not 75s).
    pc.stats = pairStats("relay", "relay");
    pc.emitIceState("connected");
    await flush();
    await vi.advanceTimersByTimeAsync(37_600);
    await flush();
    expect(pc.restartIceCalls).toBe(2);
    mesh.dispose();
  });

  it("keeps PC, audio, and open data channel intact when ICE restart offer throws", async () => {
    const created: FakePC[] = [];
    const gone: string[] = [];
    const errors: unknown[] = [];

    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: (id) => gone.push(id),
      onError: (err) => errors.push(err),
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    mesh.syncPeers(["B"]);
    await flush();
    const pc = created[0]!;
    const dc = pc.createDataChannel("keepalive");
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-1" },
    });

    pc.failNextRestartOffer = true;
    const ok = await mesh.restartPeerIce("B", "relay-promote");
    expect(ok).toBe(false);
    expect(
      errors.some(
        (err) =>
          err instanceof Error && err.message === "iceRestart offer failed",
      ),
    ).toBe(true);
    expect(pc.closed).toBe(false);
    expect(dc.readyState).toBe("open");
    expect(gone).toEqual([]);
    expect(mesh.hasPeer("B")).toBe(true);
    mesh.dispose();
  });

  it("resolves simultaneous ICE restart glare cleanly via polite/impolite negotiation", async () => {
    const pcsA: FakePC[] = [];
    const pcsB: FakePC[] = [];
    const sentA: Array<{
      to: string;
      description?: { type: RTCSdpType; sdp: string };
    }> = [];
    const sentB: Array<{
      to: string;
      description?: { type: RTCSdpType; sdp: string };
    }> = [];
    const gone: string[] = [];

    const meshA = new RecordMesh({
      localId: "A", // impolite against B ("A" < "B")
      role: "guest",
      localStream: stream(),
      send: (payload) =>
        sentA.push(
          payload as {
            to: string;
            description?: { type: RTCSdpType; sdp: string };
          },
        ),
      onRemoteTrack: () => undefined,
      onRemoteGone: (id) => gone.push(`A:${id}`),
      createPeer: (config) => {
        const pc = new FakePC(config);
        pcsA.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    const meshB = new RecordMesh({
      localId: "B", // polite against A ("B" > "A")
      role: "guest",
      localStream: stream(),
      send: (payload) =>
        sentB.push(
          payload as {
            to: string;
            description?: { type: RTCSdpType; sdp: string };
          },
        ),
      onRemoteTrack: () => undefined,
      onRemoteGone: (id) => gone.push(`B:${id}`),
      createPeer: (config) => {
        const pc = new FakePC(config);
        pcsB.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    meshA.syncPeers(["B"]);
    meshB.syncPeers(["A"]);
    await flush();
    // Settle initial negotiation to stable on both sides.
    await meshB.handleSignal({
      type: "Signal",
      from: "A",
      to: "B",
      description: sentA.at(-1)!.description!,
    });
    await meshA.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: sentB.at(-1)!.description!,
    });
    expect(pcsA[0]?.signalingState).toBe("stable");
    expect(pcsB[0]?.signalingState).toBe("stable");

    // Both initiate ICE restart simultaneously (glare!).
    sentA.length = 0;
    sentB.length = 0;
    await Promise.all([
      meshA.restartPeerIce("B", "relay-promote"),
      meshB.restartPeerIce("A", "relay-promote"),
    ]);
    const offerFromA = sentA[0]!.description!;
    const offerFromB = sentB[0]!.description!;
    expect(offerFromA.type).toBe("offer");
    expect(offerFromB.type).toBe("offer");

    // Impolite A ignores B's colliding offer; polite B accepts A's offer and answers.
    sentB.length = 0;
    await meshA.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: offerFromB,
    });
    expect(pcsA[0]?.signalingState).toBe("have-local-offer");

    await meshB.handleSignal({
      type: "Signal",
      from: "A",
      to: "B",
      description: offerFromA,
    });
    const answerFromB = sentB[0]?.description;
    expect(answerFromB?.type).toBe("answer");

    await meshA.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: answerFromB!,
    });
    expect(pcsA[0]?.signalingState).toBe("stable");
    expect(pcsB[0]?.signalingState).toBe("stable");
    expect(gone).toEqual([]);
    expect(pcsA[0]?.closed).toBe(false);
    expect(pcsB[0]?.closed).toBe(false);
    meshA.dispose();
    meshB.dispose();
  });

  it("triggers ICE restart on online, navigator.connection change, and iceconnectionstatechange, and cleans up on dispose", async () => {
    vi.useFakeTimers();
    const fakeConnection = new EventTarget();
    Object.defineProperty(navigator, "connection", {
      configurable: true,
      value: fakeConnection,
    });

    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      random: () => 0,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    mesh.syncPeers(["B"]);
    await flush();
    const pc = created[0]!;
    const settleAnswer = async () => {
      await mesh.handleSignal({
        type: "Signal",
        from: "B",
        to: "A",
        description: { type: "answer", sdp: "ans" },
      });
    };
    await settleAnswer();

    // Trigger via iceconnectionstatechange ("disconnected").
    pc.emitIceState("disconnected");
    await flush();
    expect(pc.restartIceCalls).toBe(1);
    await settleAnswer();

    // Trigger via iceconnectionstatechange ("failed").
    pc.emitIceState("failed");
    await flush();
    expect(pc.restartIceCalls).toBe(2);
    await settleAnswer();

    // Trigger via window "online".
    window.dispatchEvent(new Event("online"));
    await flush();
    expect(pc.restartIceCalls).toBe(3);
    await settleAnswer();

    // Trigger via navigator.connection "change".
    fakeConnection.dispatchEvent(new Event("change"));
    await flush();
    expect(pc.restartIceCalls).toBe(4);
    await settleAnswer();

    // Schedule a relay timer, then dispose and ensure listeners & timers are removed.
    pc.stats = pairStats("relay", "relay");
    pc.emitIceState("connected");
    await flush();

    mesh.dispose();
    window.dispatchEvent(new Event("online"));
    fakeConnection.dispatchEvent(new Event("change"));
    await vi.advanceTimersByTimeAsync(120_000);
    await flush();
    expect(pc.restartIceCalls).toBe(4);
  });

  it("preserves unexpired TURN and retries refresh after a transient fallback refresh result", async () => {
    let nowMs = 1_000_000;
    const expiresAtMs = nowMs + 120_000;
    const initialTurn: RTCIceServer[] = [
      { urls: ["stun:stun.example.test:3478"] },
      {
        urls: ["turn:turn.example.test:3478?transport=udp"],
        username: "initial-u",
        credential: "initial-c",
      },
    ];
    const renewedTurn: RTCIceServer[] = [
      { urls: ["stun:stun.example.test:3478"] },
      {
        urls: ["turn:turn.example.test:3478?transport=udp"],
        username: "renewed-u",
        credential: "renewed-c",
      },
    ];
    const refreshIceServers = vi
      .fn()
      .mockResolvedValueOnce({
        iceServers: DEFAULT_ICE_SERVERS,
        expiresAtMs: null,
        ok: false,
      })
      .mockResolvedValueOnce({
        iceServers: renewedTurn,
        expiresAtMs: nowMs + 600_000,
        ok: true,
      });

    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      iceServers: initialTurn,
      iceExpiresAtMs: expiresAtMs,
      refreshIceServers,
      now: () => nowMs,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    mesh.syncPeers(["B"]);
    await flush();
    const pc = created[0]!;
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-1" },
    });

    // Advance into the 60s refresh window (30s remaining, not yet expired).
    nowMs += 90_000;
    // First restart hits a transient fallback (ok: false); unexpired TURN must NOT be clobbered.
    await mesh.restartPeerIce("B", "network-change");
    expect(refreshIceServers).toHaveBeenCalledTimes(1);
    expect(pc.configs).toHaveLength(1);
    expect(pc.configs[0]?.iceServers).toEqual(initialTurn);
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-2" },
    });

    // Subsequent restart retries refresh because iceExpiresAtMs remained intact.
    nowMs += 5_000;
    await mesh.restartPeerIce("B", "network-change");
    expect(refreshIceServers).toHaveBeenCalledTimes(2);
    expect(pc.configs.at(-1)?.iceServers).toEqual(renewedTurn);
    mesh.dispose();
  });

  it("re-arms the relay promote probe when a scheduled restart skips on non-stable signaling", async () => {
    vi.useFakeTimers();
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      random: () => 0,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    mesh.syncPeers(["B"]);
    await flush();
    const pc = created[0]!;
    // Keep signaling in "have-local-offer" when attempt 0 (30s) fires.
    expect(pc.signalingState).toBe("have-local-offer");
    pc.stats = pairStats("relay", "relay");
    pc.emitIceState("connected");
    await flush();

    // Attempt 0 fires at 30_000 ms, skips because non-stable, and re-arms attempt 1 (60_000 ms).
    await vi.advanceTimersByTimeAsync(30_100);
    await flush();
    expect(pc.restartIceCalls).toBe(0);

    // Settle answer to stable; attempt 1 (60_000 ms) must not fire before 60s elapse.
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-1" },
    });
    expect(pc.signalingState).toBe("stable");

    await vi.advanceTimersByTimeAsync(59_000);
    await flush();
    expect(pc.restartIceCalls).toBe(0);

    await vi.advanceTimersByTimeAsync(2_000);
    await flush();
    expect(pc.restartIceCalls).toBe(1);
    mesh.dispose();
  });

  it("keeps backing off across make-before-break restarts while iceConnectionState stays connected and clears viaRelay on direct promotion", async () => {
    vi.useFakeTimers();
    const created: FakePC[] = [];
    const mesh = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      random: () => 0,
      createPeer: (config) => {
        const pc = new FakePC(config);
        created.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    mesh.syncPeers(["B"]);
    await flush();
    const pc = created[0]!;
    const iceTransport = new EventTarget();
    pc.sctp = { transport: { iceTransport } };
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-initial" },
    });

    // Connected once via relay; never re-emit iceconnectionstatechange("connected").
    pc.stats = pairStats("relay", "relay");
    pc.emitIceState("connected");
    await flush();
    expect(mesh.getDiagnostics().viaRelay).toBe(true);

    // Attempt 0 (30s) restarts ICE and re-arms attempt 1 (60s) even while connected.
    await vi.advanceTimersByTimeAsync(30_100);
    await flush();
    expect(pc.restartIceCalls).toBe(1);
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-r1" },
    });
    expect(mesh.getDiagnostics().viaRelay).toBe(true);

    // Attempt 1 waits full 60s backoff before firing.
    await vi.advanceTimersByTimeAsync(59_000);
    await flush();
    expect(pc.restartIceCalls).toBe(1);

    await vi.advanceTimersByTimeAsync(2_000);
    await flush();
    expect(pc.restartIceCalls).toBe(2);

    // Stats promote to direct before answer settles; answer settlement updates viaRelay without iceconnectionstatechange.
    pc.stats = pairStats("srflx", "host");
    await mesh.handleSignal({
      type: "Signal",
      from: "B",
      to: "A",
      description: { type: "answer", sdp: "ans-r2" },
    });
    await flush();
    expect(mesh.getDiagnostics().viaRelay).toBe(false);

    // No further relay probe restarts fire once direct.
    await vi.advanceTimersByTimeAsync(300_000);
    await flush();
    expect(pc.restartIceCalls).toBe(2);

    // If relay returns via selectedcandidatepairchange, backoff was reset to attempt 0 (30s),
    // and pre-restart inspectPeerPath skips restarting if stats already flipped back to direct.
    pc.stats = pairStats("relay", "relay");
    iceTransport.dispatchEvent(new Event("selectedcandidatepairchange"));
    await flush();
    expect(mesh.getDiagnostics().viaRelay).toBe(true);

    // Flip stats to direct without signaling or emitting events; 30s timer pre-check clears viaRelay without restarting.
    pc.stats = pairStats("host", "srflx");
    await vi.advanceTimersByTimeAsync(30_100);
    await flush();
    expect(mesh.getDiagnostics().viaRelay).toBe(false);
    expect(pc.restartIceCalls).toBe(2);

    // Dispose cleans up selectedcandidatepairchange listener.
    const statsBeforeDispose = pc.callLog.filter(
      (c) => c === "getStats",
    ).length;
    mesh.dispose();
    iceTransport.dispatchEvent(new Event("selectedcandidatepairchange"));
    await flush();
    expect(pc.callLog.filter((c) => c === "getStats").length).toBe(
      statsBeforeDispose,
    );
  });

  it("refreshes expired TURN credentials via setConfiguration before late peer createOffer and inbound createAnswer", async () => {
    let clockMs = 1_000_000;
    const initialTurn: RTCIceServer[] = [
      { urls: ["stun:stun.example.test:3478"] },
      {
        urls: ["turns:turn.example.test:443?transport=tcp"],
        username: "initial-u",
        credential: "initial-c",
      },
    ];
    const refreshedTurn: RTCIceServer[] = [
      { urls: ["stun:stun.example.test:3478"] },
      {
        urls: ["turns:turn.example.test:443?transport=tcp"],
        username: "late-join-u",
        credential: "late-join-c",
      },
    ];
    const createdA: FakePC[] = [];
    const refreshA = vi.fn(async () => ({
      iceServers: refreshedTurn,
      expiresAtMs: clockMs + 3_600_000,
      ok: true,
    }));

    const meshA = new RecordMesh({
      localId: "A",
      role: "guest",
      localStream: stream(),
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      iceServers: initialTurn,
      iceExpiresAtMs: clockMs + 3_600_000,
      refreshIceServers: refreshA,
      now: () => clockMs,
      createPeer: (config) => {
        const pc = new FakePC(config);
        createdA.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    meshA.syncPeers(["B"]);
    await flush();
    expect(refreshA).not.toHaveBeenCalled();

    // Advance past the 60-minute TURN TTL, then add a late-joining peer "C".
    clockMs += 3_605_000;
    meshA.syncPeers(["B", "C"]);
    await flush();

    expect(refreshA).toHaveBeenCalledTimes(1);
    const lateOfferPc = createdA[1]!;
    expect(lateOfferPc.iceServers).toEqual(refreshedTurn);
    expect(lateOfferPc.callLog.indexOf("setConfiguration")).toBeGreaterThan(-1);
    expect(lateOfferPc.callLog.indexOf("createOffer")).toBeGreaterThan(
      lateOfferPc.callLog.indexOf("setConfiguration"),
    );
    meshA.dispose();

    // Inbound offer path (non-offering peer answering a late-joining peer after >60 min).
    const createdAnswerer: FakePC[] = [];
    const refreshAnswerer = vi.fn(async () => ({
      iceServers: refreshedTurn,
      expiresAtMs: clockMs + 3_600_000,
      ok: true,
    }));
    const answererMesh = new RecordMesh({
      localId: "Z",
      role: "guest",
      localStream: null,
      send: () => undefined,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      iceServers: initialTurn,
      iceExpiresAtMs: clockMs - 5_000, // already expired after >60 min
      refreshIceServers: refreshAnswerer,
      now: () => clockMs,
      createPeer: (config) => {
        const pc = new FakePC(config);
        createdAnswerer.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });

    answererMesh.syncPeers(["C"]);
    await flush();
    expect(refreshAnswerer).not.toHaveBeenCalled();

    await answererMesh.handleSignal({
      type: "Signal",
      from: "C",
      to: "Z",
      description: { type: "offer", sdp: "late-offer-sdp" },
    });

    expect(refreshAnswerer).toHaveBeenCalledTimes(1);
    const answererPc = createdAnswerer[0]!;
    expect(answererPc.iceServers).toEqual(refreshedTurn);
    const setCfgIdx = answererPc.callLog.indexOf("setConfiguration");
    const setRemoteIdx = answererPc.callLog.indexOf("setRemoteDescription");
    const createAnsIdx = answererPc.callLog.indexOf("createAnswer");
    expect(setCfgIdx).toBeGreaterThan(-1);
    expect(setRemoteIdx).toBeGreaterThan(setCfgIdx);
    expect(createAnsIdx).toBeGreaterThan(setRemoteIdx);
    answererMesh.dispose();
  });

  describe("live room video", () => {
    class FakeStream {
      readonly tracks: MediaStreamTrack[];
      constructor(tracks: MediaStreamTrack[] = []) {
        this.tracks = tracks;
      }
      getVideoTracks() {
        return this.tracks.filter((t) => t.kind === "video");
      }
    }
    const caps = { maxBitrateBps: 350_000, maxFramerate: 15, maxHeight: 360 };
    function camera(): MediaStreamTrack {
      return {
        kind: "video",
        enabled: true,
        muted: false,
      } as unknown as MediaStreamTrack;
    }
    function guestMesh(
      role: "guest" | "producer",
      sent: Array<{ description?: { type: string } }>,
      created: FakePC[],
      extra: Partial<ConstructorParameters<typeof RecordMesh>[0]> = {},
    ) {
      return new RecordMesh({
        localId: "A",
        role,
        localStream: stream(),
        send: (payload) => sent.push(payload),
        onRemoteTrack: () => undefined,
        onRemoteGone: () => undefined,
        createPeer: (config) => {
          const pc = new FakePC(config);
          created.push(pc);
          return pc as unknown as RTCPeerConnection;
        },
        ...extra,
      });
    }

    afterEach(() => {
      vi.unstubAllGlobals();
    });

    it("adds a camera sender beside the mic and offers it once", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const sent: Array<{ description?: { type: string } }> = [];
      const created: FakePC[] = [];
      const mesh = guestMesh("guest", sent, created);
      mesh.syncPeers(["B"]);
      await flush();
      await flush();
      const offersBefore = sent.filter((r) => r.description?.type === "offer");
      const pc = created[0];
      if (!pc) throw new Error("no peer");
      pc.signalingState = "stable";
      pc.remoteDescription = { type: "answer", sdp: "answer-sdp" };
      const cam = camera();
      mesh.setLocalVideo({ track: cam, caps });
      await flush();
      await flush();
      expect(pc.senders.map((s) => s.track?.kind)).toEqual(["audio", "video"]);
      const offersAfter = sent.filter((r) => r.description?.type === "offer");
      expect(offersAfter.length).toBe(offersBefore.length + 1);
      mesh.setLocalVideo({ track: cam, caps: { ...caps } });
      await flush();
      expect(pc.senders).toHaveLength(2);
      mesh.dispose();
    });

    it("keeps the camera on when the mic is muted", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const created: FakePC[] = [];
      const mesh = guestMesh("guest", [], created);
      mesh.syncPeers(["B"]);
      mesh.setLocalVideo({ track: camera(), caps });
      await flush();
      await flush();
      mesh.setSendEnabled(false);
      const [mic, cam] = created[0]?.senders ?? [];
      expect(mic?.track?.enabled).toBe(false);
      expect(cam?.track?.kind).toBe("video");
      expect(cam?.track?.enabled).toBe(true);
      mesh.dispose();
    });

    it("stops sending the camera in place for audio only", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const created: FakePC[] = [];
      const mesh = guestMesh("guest", [], created);
      mesh.syncPeers(["B"]);
      mesh.setLocalVideo({ track: camera(), caps });
      await flush();
      await flush();
      mesh.setLocalVideo(null);
      await flush();
      await flush();
      expect(created[0]?.senders.map((s) => s.track?.kind ?? null)).toEqual([
        "audio",
        null,
      ]);
      mesh.dispose();
    });

    it("never sends a camera from a producer or with zero caps", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const created: FakePC[] = [];
      const producer = guestMesh("producer", [], created);
      producer.syncPeers(["B"]);
      producer.setLocalVideo({ track: camera(), caps });
      await flush();
      await flush();
      expect(created[0]?.senders.every((s) => s.track === null)).toBe(true);
      producer.dispose();

      const guestCreated: FakePC[] = [];
      const guest = guestMesh("guest", [], guestCreated);
      guest.syncPeers(["B"]);
      guest.setLocalVideo({
        track: camera(),
        caps: { ...caps, maxBitrateBps: 0 },
      });
      await flush();
      await flush();
      expect(guestCreated[0]?.senders.map((s) => s.track?.kind)).toEqual([
        "audio",
      ]);
      guest.dispose();
    });

    function signal(type: RTCSdpType, from = "B", to = "A") {
      return {
        type: "Signal" as const,
        from,
        to,
        description: { type, sdp: `${type}-sdp` },
      };
    }
    const offers = (sent: Array<{ description?: { type: string } }>) =>
      sent.filter((r) => r.description?.type === "offer").length;

    it("offers a camera added while its own offer waits, once the answer lands", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const sent: Array<{ description?: { type: string } }> = [];
      const created: FakePC[] = [];
      const mesh = guestMesh("guest", sent, created);
      mesh.syncPeers(["B"]);
      await flush();
      await flush();
      expect(offers(sent)).toBe(1);
      expect(created[0]?.signalingState).toBe("have-local-offer");
      mesh.setLocalVideo({ track: camera(), caps });
      await flush();
      await flush();
      expect(offers(sent)).toBe(1);
      await mesh.handleSignal(signal("answer"));
      await flush();
      await flush();
      expect(offers(sent)).toBe(2);
      // That offer's answer settles it: no third offer.
      await mesh.handleSignal(signal("answer"));
      await flush();
      await flush();
      expect(offers(sent)).toBe(2);
      mesh.dispose();
    });

    it("re-offers a camera whose offer lost to the peer's in glare", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const sent: Array<{ description?: { type: string } }> = [];
      const created: FakePC[] = [];
      const mesh = guestMesh("guest", sent, created, { localId: "Z" });
      mesh.syncPeers(["B"]);
      await mesh.handleSignal(signal("offer", "B", "Z"));
      await flush();
      mesh.setLocalVideo({ track: camera(), caps });
      await flush();
      await flush();
      expect(offers(sent)).toBe(1);
      await mesh.handleSignal(signal("offer", "B", "Z"));
      await flush();
      await flush();
      expect(sent.some((r) => r.description?.type === "answer")).toBe(true);
      expect(offers(sent)).toBe(2);
      mesh.dispose();
    });

    it("never adds a camera on a producer's mesh, even after an answer", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const created: FakePC[] = [];
      const producer = guestMesh("producer", [], created);
      producer.setLocalVideo({ track: camera(), caps });
      producer.syncPeers(["B"]);
      await flush();
      await flush();
      await producer.handleSignal(signal("answer"));
      await flush();
      await flush();
      expect(created[0]?.senders.every((s) => s.track === null)).toBe(true);
      producer.dispose();
    });

    it("never re-offers in an audio-only room", async () => {
      const sent: Array<{ description?: { type: string } }> = [];
      const mesh = guestMesh("guest", sent, []);
      mesh.syncPeers(["B"]);
      await flush();
      await flush();
      await mesh.handleSignal(signal("answer"));
      await flush();
      await flush();
      expect(offers(sent)).toBe(1);
      mesh.dispose();
    });

    it("routes a peer's camera to onRemoteVideo, never to the audio mix", async () => {
      vi.stubGlobal("MediaStream", FakeStream);
      const created: FakePC[] = [];
      const audio = vi.fn();
      const video = vi.fn();
      const mesh = guestMesh("guest", [], created, {
        onRemoteTrack: audio,
        onRemoteVideo: video,
      });
      mesh.syncPeers(["B"]);
      await flush();
      const cam = camera();
      created[0]?.ontrack?.({ streams: [], track: cam });
      expect(audio).not.toHaveBeenCalled();
      expect(video).toHaveBeenCalledTimes(1);
      expect(video.mock.calls[0]?.[0]).toBe("B");
      expect(video.mock.calls[0]?.[1]).toBeInstanceOf(FakeStream);
      mesh.syncPeers([]);
      expect(video).toHaveBeenLastCalledWith("B", null);
      mesh.dispose();
    });
  });
});
