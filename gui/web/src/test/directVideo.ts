import type { StatsRecordLike } from "../record/keeper/directChannelGuard";
import type { RecordSignal, SignalPayload } from "../record/monitor/signalBus";

/**
 * A stand-in for WebRTC with two pages in one process: peers made by the same
 * `FakeNetwork` find each other through their descriptions, and what one
 * channel sends reaches the other in order, a microtask later.
 */

type Listener = () => void;

export class FakeChannel {
  readonly label: string;
  binaryType = "blob";
  readyState: RTCDataChannelState = "connecting";
  bufferedAmount = 0;
  bufferedAmountLowThreshold = 0;
  onopen: Listener | null = null;
  onclose: Listener | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  other: FakeChannel | null = null;
  readonly sent: (string | ArrayBuffer)[] = [];
  /** Runs before each send; may cut the connection. */
  beforeSend: (data: unknown) => void = () => undefined;
  private readonly listeners = new Map<string, Set<Listener>>();

  constructor(label: string) {
    this.label = label;
  }

  addEventListener(type: string, listener: Listener): void {
    const set = this.listeners.get(type) ?? new Set();
    this.listeners.set(type, set.add(listener));
  }

  removeEventListener(type: string, listener: Listener): void {
    this.listeners.get(type)?.delete(listener);
  }

  send(data: string | Uint8Array<ArrayBuffer>): void {
    this.beforeSend(data);
    if (this.readyState !== "open") throw new Error("not open");
    const out = typeof data === "string" ? data : data.slice().buffer;
    this.sent.push(out);
    queueMicrotask(() => {
      if (this.other?.readyState === "open") {
        this.other.onmessage?.({ data: out });
      }
    });
  }

  open(): void {
    this.readyState = "open";
    this.onopen?.();
  }

  close(): void {
    if (this.readyState === "closed") return;
    this.readyState = "closed";
    this.onclose?.();
    for (const listener of [...(this.listeners.get("close") ?? [])]) listener();
    const { other } = this;
    queueMicrotask(() => other?.close());
  }

  /** The text frames sent so far, parsed. */
  frames(): Record<string, unknown>[] {
    return this.sent.flatMap((data) =>
      typeof data === "string"
        ? [JSON.parse(data) as Record<string, unknown>]
        : [],
    );
  }

  binaryBytes(): number {
    return this.sent.reduce(
      (sum, data) => sum + (typeof data === "string" ? 0 : data.byteLength),
      0,
    );
  }
}

export class FakePeer {
  readonly id: number;
  readonly config: RTCConfiguration;
  private readonly net: FakeNetwork;
  signalingState: RTCSignalingState = "stable";
  connectionState: RTCPeerConnectionState = "new";
  iceConnectionState: RTCIceConnectionState = "new";
  localDescription: RTCSessionDescriptionInit | null = null;
  remoteDescription: RTCSessionDescriptionInit | null = null;
  sctp = { maxMessageSize: 262_144 };
  onicecandidate: ((event: { candidate: unknown }) => void) | null = null;
  onconnectionstatechange: Listener | null = null;
  oniceconnectionstatechange: Listener | null = null;
  ondatachannel: ((event: { channel: FakeChannel }) => void) | null = null;
  channel: FakeChannel | null = null;
  readonly candidates: unknown[] = [];

  constructor(net: FakeNetwork, id: number, config: RTCConfiguration) {
    this.net = net;
    this.id = id;
    this.config = config;
  }

  createDataChannel(label: string): FakeChannel {
    this.channel = new FakeChannel(label);
    return this.channel;
  }

  async createOffer(): Promise<RTCSessionDescriptionInit> {
    return { type: "offer", sdp: `peer ${String(this.id)}` };
  }

  async createAnswer(): Promise<RTCSessionDescriptionInit> {
    return { type: "answer", sdp: `peer ${String(this.id)}` };
  }

  async setLocalDescription(
    description: RTCSessionDescriptionInit,
  ): Promise<void> {
    this.localDescription = description;
    this.signalingState =
      description.type === "offer" ? "have-local-offer" : "stable";
    const candidate = {
      candidate: `candidate:${String(this.id)} typ host`,
      sdpMid: "0",
    };
    setTimeout(() =>
      this.onicecandidate?.({
        candidate: { ...candidate, toJSON: () => candidate },
      }),
    );
  }

  async setRemoteDescription(
    description: RTCSessionDescriptionInit,
  ): Promise<void> {
    if (!/^peer \d+$/.test(description.sdp ?? "")) throw new Error("bad sdp");
    this.remoteDescription = description;
    if (description.type === "answer") {
      this.signalingState = "stable";
      this.net.join(this, Number(description.sdp?.slice(5)));
    }
  }

  async addIceCandidate(candidate: unknown): Promise<void> {
    this.candidates.push(candidate);
  }

  async getStats(): Promise<Map<string, StatsRecordLike>> {
    this.net.checks += 1;
    return pairStats(this.net.route.local, this.net.route.remote);
  }

  fail(): void {
    this.connectionState = "failed";
    this.onconnectionstatechange?.();
  }

  close(): void {
    this.connectionState = "closed";
    this.channel?.close();
  }
}

export class FakeNetwork {
  readonly peers: FakePeer[] = [];
  /** Which candidate types every `getStats` names. */
  route = { local: "host", remote: "host" };
  /** False: descriptions are exchanged, but no pair ever connects. */
  connects = true;
  checks = 0;

  readonly create = (config: RTCConfiguration): RTCPeerConnection => {
    const peer = new FakePeer(this, this.peers.length, config);
    this.peers.push(peer);
    return peer as unknown as RTCPeerConnection;
  };

  join(guest: FakePeer, hostId: number): void {
    const host = this.peers[hostId];
    if (!this.connects || !host || !guest.channel) return;
    const near = guest.channel;
    const far = new FakeChannel(near.label);
    near.other = far;
    far.other = near;
    host.channel = far;
    for (const peer of [guest, host]) peer.connectionState = "connected";
    host.ondatachannel?.({ channel: far });
    far.open();
    near.open();
  }
}

export function pairStats(
  local: string,
  remote: string,
): Map<string, StatsRecordLike> {
  const rows: (StatsRecordLike & { id: string })[] = [
    { id: "T", type: "transport", selectedCandidatePairId: "P" },
    {
      id: "P",
      type: "candidate-pair",
      state: "succeeded",
      nominated: true,
      localCandidateId: "L",
      remoteCandidateId: "R",
    },
    { id: "L", type: "local-candidate", candidateType: local },
    { id: "R", type: "remote-candidate", candidateType: remote },
  ];
  return new Map(rows.map((row) => [row.id, row]));
}

/** The `Signal` frame the server makes of one page's payload. */
export function signalFrom(from: string, payload: SignalPayload): RecordSignal {
  return { type: "Signal", plane: "record", from, ...payload };
}
