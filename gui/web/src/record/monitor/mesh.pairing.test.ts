import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecordMesh } from "./mesh";
import { STALL_RETRY_BASE_MS } from "./pairRecovery";
import type { RecordSignal, SignalPayload } from "./signalBus";

type Description = { type: RTCSdpType; sdp: string };

let certificates = 0;

class ChromiumLikePC {
  signalingState: RTCSignalingState = "stable";
  connectionState: RTCPeerConnectionState = "new";
  iceConnectionState: RTCIceConnectionState = "new";
  localDescription: Description | null = null;
  remoteDescription: Description | null = null;
  gatheringDead = false;
  readonly fingerprint = `sha-256 ${++certificates}`;
  private readonly senders: Array<{
    track: MediaStreamTrack | null;
    replaceTrack: (track: MediaStreamTrack | null) => Promise<void>;
  }> = [];
  onicecandidate = null;
  ontrack = null;
  onnegotiationneeded: (() => void) | null = null;
  oniceconnectionstatechange: (() => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  onsignalingstatechange: (() => void) | null = null;
  private readonly changed: () => void;

  constructor(changed: () => void) {
    this.changed = changed;
  }

  private sender(track: MediaStreamTrack | null) {
    const sender = {
      track,
      replaceTrack: async (next: MediaStreamTrack | null) => {
        sender.track = next;
      },
    };
    this.senders.push(sender);
    return sender;
  }

  addTrack(track: MediaStreamTrack) {
    return this.sender(track);
  }

  addTransceiver() {
    const sender = this.sender(null);
    queueMicrotask(() => this.onnegotiationneeded?.());
    return { sender };
  }

  getSenders() {
    return this.senders;
  }

  private describe(type: RTCSdpType): Description {
    return { type, sdp: `v=0\r\na=fingerprint:${this.fingerprint}\r\n` };
  }

  async createOffer() {
    return this.describe("offer");
  }

  async createAnswer() {
    return this.describe("answer");
  }

  private enter(state: RTCSignalingState) {
    this.signalingState = state;
    this.onsignalingstatechange?.();
    this.changed();
  }

  async setLocalDescription(description: Description) {
    this.localDescription = description;
    this.enter(description.type === "offer" ? "have-local-offer" : "stable");
  }

  async setRemoteDescription(description: Description) {
    const offer = description.type === "offer";
    if (!offer && this.signalingState !== "have-local-offer") {
      throw new Error("answer without an offer");
    }
    if (
      offer &&
      this.signalingState === "have-local-offer" &&
      !this.remoteDescription
    ) {
      this.gatheringDead = true;
    }
    this.remoteDescription = description;
    this.enter(offer ? "have-remote-offer" : "stable");
  }

  async addIceCandidate() {}

  close() {
    this.signalingState = "closed";
  }

  connect() {
    if (this.connectionState === "connected") return;
    this.connectionState = "connected";
    this.iceConnectionState = "connected";
    this.onconnectionstatechange?.();
  }
}

type Role = "host" | "guest" | "producer";
type Member = {
  mesh: RecordMesh;
  pcs: ChromiumLikePC[];
};

function microphone(): MediaStream {
  const track = { kind: "audio", enabled: true } as MediaStreamTrack;
  return { getAudioTracks: () => [track] } as MediaStream;
}

function room() {
  const members = new Map<string, Member>();
  const errors: unknown[] = [];
  const delivered: RecordSignal[] = [];
  let lose: (msg: RecordSignal) => boolean = () => false;

  const settle = () => {
    for (const [a, one] of members) {
      for (const [b, other] of members) {
        const x = one.pcs.at(-1);
        const y = other.pcs.at(-1);
        if (a >= b || !x || !y) continue;
        const paired =
          x.signalingState === "stable" &&
          y.signalingState === "stable" &&
          x.remoteDescription?.sdp.includes(y.fingerprint) &&
          y.remoteDescription?.sdp.includes(x.fingerprint);
        if (paired && !x.gatheringDead && !y.gatheringDead) {
          x.connect();
          y.connect();
        }
      }
    }
  };

  const join = (
    id: string,
    role: Role,
    stream: MediaStream | null = role === "producer" ? null : microphone(),
  ): Member => {
    const pcs: ChromiumLikePC[] = [];
    const send = (payload: SignalPayload) => {
      const msg: RecordSignal = { type: "Signal", from: id, ...payload };
      queueMicrotask(() => {
        if (lose(msg)) return;
        delivered.push(msg);
        void members.get(msg.to)?.mesh.handleSignal(msg);
      });
    };
    const mesh = new RecordMesh({
      localId: id,
      role,
      localStream: stream,
      send,
      onRemoteTrack: () => undefined,
      onRemoteGone: () => undefined,
      onError: (err) => errors.push(err),
      createPeer: () => {
        const pc = new ChromiumLikePC(settle);
        pcs.push(pc);
        return pc as unknown as RTCPeerConnection;
      },
    });
    const member = { mesh, pcs };
    members.set(id, member);
    return member;
  };

  return {
    join,
    errors,
    delivered,
    loseWhen: (rule: (msg: RecordSignal) => boolean) => {
      lose = rule;
    },
    dispose: () => {
      for (const { mesh } of members.values()) mesh.dispose();
    },
  };
}

const tick = () => vi.advanceTimersByTimeAsync(0);
const live = (member: Member) => member.pcs.at(-1);
const offersFrom = (signals: RecordSignal[], id: string) =>
  signals.filter((m) => m.from === id && m.description?.type === "offer")
    .length;

describe("record mesh pairing", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  const kinds: Array<[string, Role, boolean]> = [
    ["a host", "host", true],
    ["a guest with a mic", "guest", true],
    ["a guest without a mic", "guest", false],
    ["a producer", "producer", false],
  ];
  const pairs = kinds.flatMap((lower) =>
    kinds.map((higher) => [lower[0], higher[0], lower, higher] as const),
  );

  it.each(pairs)(
    "connects %s (first id) and %s that open the pair at once",
    async (_l, _h, lower, higher) => {
      const r = room();
      const stream = (mic: boolean) => (mic ? microphone() : null);
      const a = r.join("a", lower[1], stream(lower[2]));
      const b = r.join("b", higher[1], stream(higher[2]));
      a.mesh.syncPeers(["b"]);
      b.mesh.syncPeers(["a"]);
      await tick();
      expect(live(a)?.connectionState).toBe("connected");
      expect(live(b)?.connectionState).toBe("connected");
      expect([a.pcs.length, b.pcs.length]).toEqual([1, 1]);
      expect(offersFrom(r.delivered, "b")).toBe(0);
      r.dispose();
    },
  );

  it("lets the answering side offer a mic that arrives later", async () => {
    const r = room();
    const a = r.join("a", "producer");
    const b = r.join("b", "guest", null);
    a.mesh.syncPeers(["b"]);
    b.mesh.syncPeers(["a"]);
    await tick();
    b.mesh.setLocalStream(microphone());
    await tick();
    expect(offersFrom(r.delivered, "b")).toBe(1);
    expect(live(b)?.signalingState).toBe("stable");
    expect(r.errors).toEqual([]);
    r.dispose();
  });

  it("does not let a network change make the answering side offer first", async () => {
    const r = room();
    const b = r.join("b", "guest");
    b.mesh.syncPeers(["a"]);
    await expect(b.mesh.restartPeerIce("a", "network-change")).resolves.toBe(
      false,
    );
    expect(live(b)?.localDescription).toBeNull();
    r.dispose();
  });

  it.each(["offer", "answer"] as const)(
    "rebuilds a pair whose first %s was lost",
    async (type) => {
      const r = room();
      let lost = 0;
      r.loseWhen((m) => m.description?.type === type && lost++ === 0);
      const a = r.join("a", "host");
      const b = r.join("b", "guest");
      a.mesh.syncPeers(["b"]);
      b.mesh.syncPeers(["a"]);
      await tick();
      expect(live(a)?.connectionState).toBe("new");
      await vi.advanceTimersByTimeAsync(STALL_RETRY_BASE_MS);
      expect(live(a)?.connectionState).toBe("connected");
      expect(live(b)?.connectionState).toBe("connected");
      expect(a.pcs).toHaveLength(2);
      expect(r.errors).toEqual([]);
      await vi.advanceTimersByTimeAsync(STALL_RETRY_BASE_MS * 10);
      expect(a.pcs).toHaveLength(2);
      r.dispose();
    },
  );

  it("connects a rejoined peer whose offer beat the roster update", async () => {
    const r = room();
    const b = r.join("b", "host");
    let a = r.join("a", "guest");
    a.mesh.syncPeers([{ id: "b", gen: 1 }], 1);
    b.mesh.syncPeers([{ id: "a", gen: 1 }], 1);
    await tick();
    a.mesh.dispose();
    a = r.join("a", "guest");
    a.mesh.syncPeers([{ id: "b", gen: 1 }], 2);
    await tick();
    b.mesh.syncPeers([{ id: "a", gen: 2 }], 1);
    await tick();
    expect(live(a)?.connectionState).toBe("new");
    await vi.advanceTimersByTimeAsync(STALL_RETRY_BASE_MS);
    expect(live(a)?.connectionState).toBe("connected");
    expect(live(b)?.connectionState).toBe("connected");
    r.dispose();
  });

  it("answers a peer that replaced its connection", async () => {
    const r = room();
    let a = r.join("a", "host");
    const b = r.join("b", "guest");
    a.mesh.syncPeers(["b"]);
    b.mesh.syncPeers(["a"]);
    await tick();
    a.mesh.dispose();
    a = r.join("a", "host");
    a.mesh.syncPeers(["b"]);
    await tick();
    expect(b.pcs).toHaveLength(2);
    expect(live(a)?.connectionState).toBe("connected");
    expect(live(b)?.connectionState).toBe("connected");
    r.dispose();
  });

  it("sends a later offer again when its answer never comes", async () => {
    const r = room();
    const a = r.join("a", "host");
    const b = r.join("b", "guest", null);
    a.mesh.syncPeers(["b"]);
    b.mesh.syncPeers(["a"]);
    await tick();
    let lost = 0;
    r.loseWhen((m) => m.description?.type === "offer" && lost++ === 0);
    b.mesh.setLocalStream(microphone());
    await tick();
    expect(live(b)?.signalingState).toBe("have-local-offer");
    await vi.advanceTimersByTimeAsync(STALL_RETRY_BASE_MS);
    expect(live(b)?.signalingState).toBe("stable");
    expect([a.pcs.length, b.pcs.length]).toEqual([1, 1]);
    r.dispose();
  });

  it("stops retrying once the peer leaves or the mesh closes", async () => {
    const r = room();
    const a = r.join("a", "host");
    a.mesh.syncPeers(["b", "c"]);
    await tick();
    a.mesh.syncPeers(["c"]);
    a.mesh.dispose();
    expect(vi.getTimerCount()).toBe(0);
  });
});
