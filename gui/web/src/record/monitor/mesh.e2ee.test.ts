import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FrameE2ee } from "../e2ee/liveE2ee";
import { E2eeRefusedError } from "../e2ee/refused";
import { RecordMesh, type RecordMeshOpts } from "./mesh";
import { MeshSeal } from "./meshE2ee";
import type { LiveVideoSendCaps } from "./meshVideo";

type Kind = "audio" | "video";
type Direction = RTCRtpTransceiverDirection;

const LEVEL = "urn:ietf:params:rtp-hdrext:ssrc-audio-level";
const OFFER_SDP =
  "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n" +
  `a=extmap:1 ${LEVEL}\r\na=sendrecv\r\n`;

/** What happened, in order, across every fake below. */
let log: string[] = [];
let ids = 0;

class FakeStream {
  readonly tracks: MediaStreamTrack[];
  constructor(tracks: MediaStreamTrack[] = []) {
    this.tracks = tracks;
  }
  getAudioTracks() {
    return this.tracks.filter((t) => t.kind === "audio");
  }
  getVideoTracks() {
    return this.tracks.filter((t) => t.kind === "video");
  }
}

class FakeSender {
  readonly id = `s${++ids}`;
  track: MediaStreamTrack | null;
  mime: string | null = null;
  constructor(track: MediaStreamTrack | null) {
    this.track = track;
  }
  async replaceTrack(track: MediaStreamTrack | null) {
    this.track = track;
  }
  getParameters() {
    return {
      encodings: [{}],
      codecs: this.mime ? [{ mimeType: this.mime }] : [],
    } as unknown as RTCRtpSendParameters;
  }
  async setParameters() {}
}

class FakeTransceiver {
  readonly sender: FakeSender;
  readonly receiver: { track: { kind: Kind } };
  direction: Direction;
  currentDirection: Direction | null = null;
  /** Tied to an m-line of a description yet. */
  associated = false;
  preferred: string[] | null = null;
  extensions = [{ uri: LEVEL, direction: "sendrecv" as Direction }];
  constructor(
    kind: Kind,
    track: MediaStreamTrack | null,
    direction: Direction,
  ) {
    this.sender = new FakeSender(track);
    this.receiver = { track: { kind } };
    this.direction = direction;
  }
  setCodecPreferences(codecs: RTCRtpCodec[]) {
    this.preferred = codecs.map((c) => c.mimeType);
    log.push(`prefer:${this.receiver.track.kind}`);
  }
}

/** A transceiver on an engine with header extension control. */
class ControlledTransceiver extends FakeTransceiver {
  getHeaderExtensionsToNegotiate() {
    return this.extensions;
  }
  setHeaderExtensionsToNegotiate(
    next: Array<{ uri: string; direction: Direction }>,
  ) {
    this.extensions = next;
    log.push(`hide:${this.receiver.track.kind}`);
  }
}

class FakePC {
  signalingState: RTCSignalingState = "stable";
  iceConnectionState: RTCIceConnectionState = "new";
  localDescription: RTCSessionDescriptionInit | null = null;
  remoteDescription: RTCSessionDescriptionInit | null = null;
  readonly config: RTCConfiguration;
  readonly transceivers: FakeTransceiver[] = [];
  readonly localSdps: string[] = [];
  readonly localTypes: string[] = [];
  /** The codec the other browser agrees for each kind. */
  agreed: Record<Kind, string> = { audio: "audio/opus", video: "video/VP8" };
  headerControl = true;
  onicecandidate: unknown = null;
  ontrack: ((ev: unknown) => void) | null = null;
  onnegotiationneeded: (() => void) | null = null;
  oniceconnectionstatechange: (() => void) | null = null;
  onconnectionstatechange: unknown = null;
  onsignalingstatechange: unknown = null;

  constructor(config: RTCConfiguration, headerControl: boolean) {
    this.config = config;
    this.headerControl = headerControl;
  }

  private add(kind: Kind, track: MediaStreamTrack | null, dir: Direction) {
    const made = this.headerControl
      ? new ControlledTransceiver(kind, track, dir)
      : new FakeTransceiver(kind, track, dir);
    this.transceivers.push(made);
    queueMicrotask(() => this.onnegotiationneeded?.());
    return made;
  }

  addTrack(track: MediaStreamTrack) {
    return this.add(track.kind as Kind, track, "sendrecv").sender;
  }

  addTransceiver(kind: Kind, init: { direction: Direction }) {
    return this.add(kind, null, init.direction);
  }

  getSenders() {
    return this.transceivers.map((t) => t.sender);
  }

  getTransceivers() {
    return this.transceivers;
  }

  restartIce() {}

  async createOffer() {
    log.push("createOffer");
    return { type: "offer" as const, sdp: OFFER_SDP };
  }

  async createAnswer() {
    log.push("createAnswer");
    return { type: "answer" as const, sdp: OFFER_SDP };
  }

  async setLocalDescription(desc: RTCSessionDescriptionInit) {
    this.localDescription = desc;
    this.localSdps.push(desc.sdp ?? "");
    this.localTypes.push(desc.type ?? "");
    if (desc.type === "offer") {
      for (const t of this.transceivers) t.associated = true;
      this.signalingState = "have-local-offer";
    } else {
      this.signalingState = "stable";
      this.agree();
    }
  }

  async setRemoteDescription(desc: RTCSessionDescriptionInit) {
    this.remoteDescription = desc;
    if (desc.type === "offer") {
      // Glare on the polite side: the engine rolls its own offer back first.
      if (this.signalingState === "have-local-offer") log.push("rollback");
      this.signalingState = "have-remote-offer";
      this.takeOffer(desc.sdp ?? "");
    } else {
      this.signalingState = "stable";
      this.agree();
    }
  }

  /**
   * Ties each of the offer's m-lines to a transceiver of its kind that has
   * none yet (one `addTrack` made), or makes a receive-only one, as engines do.
   */
  private takeOffer(sdp: string) {
    for (const [, kind] of sdp.matchAll(/^m=(audio|video) /gm)) {
      const free = this.transceivers.find(
        (t) => !t.associated && t.receiver.track.kind === kind,
      );
      if (free) {
        free.associated = true;
        continue;
      }
      const made = this.headerControl
        ? new ControlledTransceiver(kind as Kind, null, "recvonly")
        : new FakeTransceiver(kind as Kind, null, "recvonly");
      made.associated = true;
      this.transceivers.push(made);
    }
  }

  /** Both descriptions set: every transceiver sends as asked, at the agreed codec. */
  private agree() {
    for (const t of this.transceivers) {
      t.currentDirection = t.direction;
      t.sender.mime = this.agreed[t.receiver.track.kind];
    }
  }

  async addIceCandidate() {}

  close() {}
}

function track(kind: Kind): MediaStreamTrack {
  return {
    kind,
    enabled: true,
    muted: false,
    getSettings: () => ({ width: 640, height: 360 }),
  } as unknown as MediaStreamTrack;
}

const caps: LiveVideoSendCaps = {
  maxBitrateBps: 350_000,
  maxFramerate: 15,
  maxHeight: 360,
};

type FakeE2ee = FrameE2ee & {
  attachSender: ReturnType<typeof vi.fn<FrameE2ee["attachSender"]>>;
  attachReceiver: ReturnType<typeof vi.fn<FrameE2ee["attachReceiver"]>>;
};

function fakeE2ee(sends = true, receives = true): FakeE2ee {
  return {
    peerConfig: { encodedInsertableStreams: true } as RTCConfiguration,
    attachSender: vi.fn<FrameE2ee["attachSender"]>((sender, media) => {
      log.push(`seal:${media}:${(sender as unknown as FakeSender).id}`);
      return sends;
    }),
    attachReceiver: vi.fn<FrameE2ee["attachReceiver"]>((_r, _p, media) => {
      log.push(`open:${media}`);
      return receives;
    }),
  };
}

async function flush(): Promise<void> {
  for (let i = 0; i < 4; i += 1) {
    for (let j = 0; j < 8; j += 1) await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

function setup(
  extra: Partial<RecordMeshOpts> = {},
  { headerControl = true } = {},
) {
  const created: FakePC[] = [];
  const sent: Array<{ description?: RTCSessionDescriptionInit }> = [];
  const onError = vi.fn();
  const onRemoteTrack = vi.fn((peerId: string) => log.push(`play:${peerId}`));
  const onRemoteVideo = vi.fn((peerId: string, s: MediaStream | null) => {
    if (s) log.push(`show:${peerId}`);
  });
  const mesh = new RecordMesh({
    localId: "A",
    role: "guest",
    localStream: new FakeStream([track("audio")]) as unknown as MediaStream,
    send: (payload) => sent.push(payload),
    onRemoteTrack,
    onRemoteGone: () => undefined,
    onRemoteVideo,
    onError,
    createPeer: (config) => {
      const pc = new FakePC(config, headerControl);
      created.push(pc);
      return pc as unknown as RTCPeerConnection;
    },
    ...extra,
  });
  const pc = (i = 0): FakePC => {
    const found = created[i];
    if (!found) throw new Error(`no peer ${i}`);
    return found;
  };
  return { mesh, created, sent, onError, onRemoteTrack, onRemoteVideo, pc };
}

const answer = (from = "B", to = "A") => ({
  type: "Signal" as const,
  from,
  to,
  description: { type: "answer" as RTCSdpType, sdp: OFFER_SDP },
});

const offer = (from = "B", to = "A") => ({
  type: "Signal" as const,
  from,
  to,
  description: { type: "offer" as RTCSdpType, sdp: OFFER_SDP },
});

/** A track arrives on `receiver` (`null`: an engine that gave none). */
function remoteTrack(pc: FakePC, kind: Kind, receiver: object | null) {
  pc.ontrack?.({
    track: track(kind),
    streams: [],
    receiver: receiver ?? undefined,
  });
}

const seals = (e2ee: FakeE2ee) =>
  e2ee.attachSender.mock.calls.map(
    ([s, media]) => `${media}:${(s as unknown as FakeSender).id}`,
  );

beforeEach(() => {
  log = [];
  ids = 0;
  vi.stubGlobal("MediaStream", FakeStream);
  vi.stubGlobal("RTCRtpSender", {
    getCapabilities: (kind: Kind) => ({
      codecs:
        kind === "audio"
          ? [{ mimeType: "audio/opus" }, { mimeType: "audio/red" }]
          : [{ mimeType: "video/VP8" }, { mimeType: "video/H264" }],
      headerExtensions: [],
    }),
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("RecordMesh with end-to-end encryption (#6557)", () => {
  it("seals the mic and camera once each, codecs narrowed, before the offer carries them", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, sent } = setup({ e2ee });
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.syncPeers(["B"]);
    await flush();
    const first = pc();
    expect(first.config).toMatchObject({ encodedInsertableStreams: true });
    expect(seals(e2ee)).toEqual([
      `audio:${first.transceivers[0]?.sender.id}`,
      `video:${first.transceivers[1]?.sender.id}`,
    ]);
    expect(e2ee.attachSender.mock.calls.map((c) => c[2])).toEqual([true, true]);
    const offerAt = log.indexOf("createOffer");
    expect(log.slice(0, offerAt)).toEqual([
      "prefer:audio",
      "hide:audio",
      "seal:audio:s1",
      "prefer:video",
      "seal:video:s2",
    ]);
    expect(first.transceivers.map((t) => t.preferred)).toEqual([
      ["audio/opus"],
      ["video/VP8"],
    ]);
    // The level header is left out by the engine, not by editing the offer.
    expect(first.transceivers[0]?.extensions[0]?.direction).toBe("stopped");
    expect(first.localSdps[0]).toContain(LEVEL);

    // Renegotiation, a new mic and camera, a mute, an ICE restart: same senders.
    await mesh.handleSignal(answer());
    await flush();
    mesh.setLocalStream(
      new FakeStream([track("audio")]) as unknown as MediaStream,
    );
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.setSendEnabled(false);
    mesh.setSendEnabled(true);
    await flush();
    expect(await mesh.restartPeerIce("B")).toBe(true);
    await mesh.handleSignal(answer());
    mesh.setLocalVideo(null);
    await flush();
    mesh.setLocalVideo({ track: track("video"), caps });
    await flush();
    expect(e2ee.attachSender).toHaveBeenCalledTimes(2);
    expect(first.transceivers).toHaveLength(2);
    expect(sent.filter((s) => s.description?.type === "offer").length).toBe(3);
    mesh.dispose();
  });

  it("seals the audio line made for a first offer without a mic", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc } = setup({ e2ee, localStream: null });
    mesh.syncPeers(["B"]);
    await flush();
    const line = pc().transceivers[0];
    expect(line?.direction).toBe("sendrecv");
    expect(seals(e2ee)).toEqual([`audio:${line?.sender.id}`]);
    expect(log.indexOf(`seal:audio:${line?.sender.id}`)).toBeLessThan(
      log.indexOf("createOffer"),
    );
    // The mic arriving later goes onto that same sealed sender.
    await mesh.handleSignal(answer());
    mesh.setLocalStream(
      new FakeStream([track("audio")]) as unknown as MediaStream,
    );
    await flush();
    expect(line?.sender.track?.kind).toBe("audio");
    expect(e2ee.attachSender).toHaveBeenCalledTimes(1);
    mesh.dispose();
  });

  it("answers on the mic line it sealed when it opened", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, sent } = setup({ e2ee, localId: "Z" });
    mesh.syncPeers(["B"]);
    await flush();
    await mesh.handleSignal(offer("B", "Z"));
    await flush();
    // The offer's audio m-line took the line `addTrack` made: no second one.
    expect(pc().transceivers).toHaveLength(1);
    const mic = pc().transceivers[0];
    expect(mic?.sender.track?.kind).toBe("audio");
    expect(seals(e2ee)).toEqual([`audio:${mic?.sender.id}`]);
    expect(log.indexOf(`seal:audio:${mic?.sender.id}`)).toBeLessThan(
      log.indexOf("createAnswer"),
    );
    expect(sent.some((s) => s.description?.type === "answer")).toBe(true);
    mesh.dispose();
  });

  it("seals a remote offer's audio line before the answer that sends on it", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, sent } = setup({ e2ee, localId: "Z", localStream: null });
    mesh.syncPeers(["B"]);
    await flush();
    expect(pc().transceivers).toHaveLength(0);
    // The mic arrives while the offer is being taken, so the answer sends on
    // the receive-only line the offer made.
    const taking = mesh.handleSignal(offer("B", "Z"));
    mesh.setLocalStream(
      new FakeStream([track("audio")]) as unknown as MediaStream,
    );
    await taking;
    await flush();
    expect(pc().transceivers).toHaveLength(1);
    const line = pc().transceivers[0];
    expect(line?.sender.track?.kind).toBe("audio");
    expect(line?.direction).toBe("sendrecv");
    expect(seals(e2ee)).toEqual([`audio:${line?.sender.id}`]);
    const answerAt = log.indexOf("createAnswer");
    expect(log.slice(0, answerAt)).toEqual([
      "prefer:audio",
      "hide:audio",
      `seal:audio:${line?.sender.id}`,
    ]);
    expect(line?.extensions[0]?.direction).toBe("stopped");
    expect(line?.preferred).toEqual(["audio/opus"]);
    expect(sent.some((s) => s.description?.type === "answer")).toBe(true);
    expect(e2ee.attachSender).toHaveBeenCalledTimes(1);
    mesh.dispose();
  });

  it("opens each receiver once, before its track plays", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, onRemoteTrack, onRemoteVideo } = setup({ e2ee });
    mesh.syncPeers(["B"]);
    await flush();
    const mic = {};
    const cam = {};
    remoteTrack(pc(), "audio", mic);
    remoteTrack(pc(), "video", cam);
    expect(log.filter((e) => /^(open|play|show)/.test(e))).toEqual([
      "open:audio",
      "play:B",
      "open:video",
      "show:B",
    ]);
    expect(e2ee.attachReceiver.mock.calls).toEqual([
      [mic, "B", "audio"],
      [cam, "B", "video"],
    ]);
    // The same receiver again (sending resumed): played, not opened twice.
    remoteTrack(pc(), "audio", mic);
    expect(e2ee.attachReceiver).toHaveBeenCalledTimes(2);
    expect(onRemoteTrack).toHaveBeenCalledTimes(2);
    expect(onRemoteVideo).toHaveBeenCalledTimes(1);
    mesh.dispose();
  });

  it("never sends a track encryption can't be put on, and says so", async () => {
    const e2ee = fakeE2ee(false);
    const { mesh, pc, onError } = setup({ e2ee });
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.syncPeers(["B"]);
    await flush();
    const [mic, camera] = pc().transceivers;
    expect(mic?.sender.track).toBeNull();
    expect(camera?.sender.track).toBeNull();
    expect(camera?.direction).toBe("recvonly");
    expect(onError).toHaveBeenCalledTimes(2);
    expect(
      onError.mock.calls.every(([err]) => err instanceof E2eeRefusedError),
    ).toBe(true);
    // A new mic or camera doesn't put a track back, nor try again.
    await mesh.handleSignal(answer());
    mesh.setLocalStream(
      new FakeStream([track("audio")]) as unknown as MediaStream,
    );
    mesh.setLocalVideo({ track: track("video"), caps });
    await flush();
    expect(
      pc()
        .getSenders()
        .every((s) => s.track === null),
    ).toBe(true);
    expect(e2ee.attachSender).toHaveBeenCalledTimes(2);
    expect(onError).toHaveBeenCalledTimes(2);
    mesh.dispose();
  });

  it("never plays a track encryption can't be put on, and says so", async () => {
    const e2ee = fakeE2ee(true, false);
    const { mesh, pc, onError, onRemoteTrack, onRemoteVideo } = setup({
      e2ee,
    });
    mesh.syncPeers(["B"]);
    await flush();
    const mic = {};
    remoteTrack(pc(), "audio", mic);
    remoteTrack(pc(), "video", {});
    remoteTrack(pc(), "audio", mic);
    remoteTrack(pc(), "audio", null);
    expect(onRemoteTrack).not.toHaveBeenCalled();
    expect(onRemoteVideo).not.toHaveBeenCalled();
    expect(e2ee.attachReceiver).toHaveBeenCalledTimes(2);
    expect(onError).toHaveBeenCalledTimes(2);
    expect(
      onError.mock.calls.every(([err]) => err instanceof E2eeRefusedError),
    ).toBe(true);
    mesh.dispose();
  });

  it("takes a track off when the other browser agrees a codec it can't seal", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, onError } = setup({ e2ee });
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.syncPeers(["B"]);
    await flush();
    pc().agreed = { audio: "audio/opus", video: "video/H264" };
    await mesh.handleSignal(answer());
    await flush();
    const [mic, camera] = pc().transceivers;
    expect(mic?.sender.track?.kind).toBe("audio");
    expect(camera?.sender.track).toBeNull();
    expect(onError).toHaveBeenCalledTimes(1);
    expect(
      onError.mock.calls.every(([err]) => err instanceof E2eeRefusedError),
    ).toBe(true);
    // Refused for good on this connection.
    mesh.setLocalVideo({ track: track("video"), caps });
    await flush();
    expect(camera?.sender.track).toBeNull();
    mesh.dispose();
  });

  it("puts encryption on a rebuilt connection's new senders", async () => {
    const e2ee = fakeE2ee();
    const { mesh, created } = setup({ e2ee });
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.syncPeers([{ id: "B", gen: 1 }]);
    await flush();
    mesh.syncPeers([{ id: "B", gen: 2 }]);
    await flush();
    expect(created).toHaveLength(2);
    const senders = created.flatMap((pc) => pc.getSenders().map((s) => s.id));
    expect(seals(e2ee).map((s) => s.split(":")[1])).toEqual(senders);
    expect(e2ee.attachSender).toHaveBeenCalledTimes(4);
    // Gone and back: a new connection, sealed again.
    mesh.syncPeers([]);
    mesh.syncPeers([{ id: "B", gen: 3 }]);
    await flush();
    expect(created).toHaveLength(3);
    expect(e2ee.attachSender).toHaveBeenCalledTimes(6);
    mesh.dispose();
  });

  it("drops the level header from its own descriptions where the engine can't", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc } = setup({ e2ee }, { headerControl: false });
    mesh.syncPeers(["B"]);
    await flush();
    await mesh.handleSignal(answer());
    await flush();
    expect(await mesh.restartPeerIce("B")).toBe(true);
    await mesh.handleSignal(answer());
    await mesh.handleSignal(offer());
    await flush();
    // Its first offer, the ICE restart's offer, and an answer.
    expect(pc().localTypes).toEqual(["offer", "offer", "answer"]);
    expect(pc().localSdps.every((sdp) => !sdp.includes(LEVEL))).toBe(true);
    mesh.dispose();
  });

  it("keeps every sender sealed once through glare, and checks the codec after", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, onError } = setup({ e2ee, localId: "Z" });
    mesh.syncPeers(["B"]);
    await flush();
    await mesh.handleSignal(offer("B", "Z"));
    await flush();
    // Its own offer for the camera goes out; the peer's offer crosses it.
    mesh.setLocalVideo({ track: track("video"), caps });
    await flush();
    expect(pc().signalingState).toBe("have-local-offer");
    const sealedBefore = seals(e2ee);
    expect(sealedBefore).toHaveLength(2);
    pc().agreed = { audio: "audio/opus", video: "video/H264" };
    await mesh.handleSignal(offer("B", "Z"));
    await flush();
    expect(log).toContain("rollback");
    expect(pc().localTypes.filter((t) => t === "answer")).toHaveLength(2);
    expect(seals(e2ee)).toEqual(sealedBefore);
    const sealedIds = new Set(sealedBefore.map((s) => s.split(":")[1]));
    for (const sender of pc().getSenders()) {
      if (sender.track) expect(sealedIds.has(sender.id)).toBe(true);
    }
    // The answer settled a codec the camera can't be sealed in: taken off.
    const camera = pc().transceivers.find(
      (t) => t.receiver.track.kind === "video",
    );
    expect(camera?.sender.track).toBeNull();
    expect(pc().transceivers[0]?.sender.track?.kind).toBe("audio");
    expect(onError).toHaveBeenCalledTimes(1);
    mesh.dispose();
  });

  it("keeps a producer's listen-only line, opening what it hears", async () => {
    const e2ee = fakeE2ee();
    const { mesh, pc, onRemoteTrack } = setup({ e2ee, role: "producer" });
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.syncPeers(["B"]);
    await flush();
    expect(pc().transceivers.map((t) => t.direction)).toEqual(["recvonly"]);
    expect(
      pc()
        .getSenders()
        .every((s) => s.track === null),
    ).toBe(true);
    expect(e2ee.attachSender).not.toHaveBeenCalled();
    remoteTrack(pc(), "audio", {});
    expect(e2ee.attachReceiver).toHaveBeenCalledTimes(1);
    expect(onRemoteTrack).toHaveBeenCalledTimes(1);
    mesh.dispose();
  });

  it("changes nothing without encryption", async () => {
    const { mesh, pc, onRemoteTrack } = setup({}, { headerControl: false });
    mesh.setLocalVideo({ track: track("video"), caps });
    mesh.syncPeers(["B"]);
    await flush();
    expect(Object.keys(pc().config)).toEqual(["iceServers"]);
    expect(pc().transceivers.map((t) => t.preferred)).toEqual([null, null]);
    expect(pc().localSdps[0]).toContain(LEVEL);
    expect(
      pc()
        .getSenders()
        .map((s) => s.track?.kind),
    ).toEqual(["audio", "video"]);
    remoteTrack(pc(), "audio", null);
    expect(onRemoteTrack).toHaveBeenCalledTimes(1);
    mesh.dispose();
  });
});

describe("MeshSeal on an engine that names no transceivers", () => {
  it("checks only senders a codec was agreed for, so an unnegotiated camera stays", async () => {
    const mic = new FakeSender(track("audio"));
    mic.mime = "audio/PCMU";
    const camera = new FakeSender(track("video"));
    const pc = {
      signalingState: "stable",
      getSenders: () => [mic, camera],
    } as unknown as RTCPeerConnection;
    const onError = vi.fn();
    const e2ee = fakeE2ee();
    const seal = new MeshSeal(e2ee, onError);
    expect(seal.seal(pc, mic as unknown as RTCRtpSender, "audio")).toBe(true);
    expect(seal.seal(pc, camera as unknown as RTCRtpSender, "video")).toBe(
      true,
    );
    await seal.checkAgreed(pc);
    expect(camera.track?.kind).toBe("video");
    expect(mic.track).toBeNull();
    expect(onError).toHaveBeenCalledTimes(1);
    // Once its codec is agreed, the camera is checked too.
    camera.mime = "video/VP8";
    await seal.checkAgreed(pc);
    expect(camera.track?.kind).toBe("video");
    camera.mime = "video/H264";
    await seal.checkAgreed(pc);
    expect(camera.track).toBeNull();
    expect(onError).toHaveBeenCalledTimes(2);
  });
});
