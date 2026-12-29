import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { E2eeRefusedError } from "../e2ee/refused";
import { emitRecordLive } from "./liveBus";
import { type LiveOp, type LiveReply, LiveRequestError } from "./liveChannel";
import { createLiveTransport } from "./liveTransport";
import {
  CAMERA_TRACK,
  LAYER_FULL,
  LAYER_SMALL,
  MIC_TRACK,
  RecordSfu,
  type SfuE2ee,
} from "./sfu";

type FakeTrack = { kind: "audio" | "video"; enabled: boolean };

type FakeSender = {
  track: FakeTrack | null;
  params: { encodings: RTCRtpEncodingParameters[] };
  replaceTrack: (track: FakeTrack | null) => Promise<void>;
  getParameters: () => {
    encodings: RTCRtpEncodingParameters[];
    codecs: Array<{ mimeType: string }>;
  };
  setParameters: (p: {
    encodings: RTCRtpEncodingParameters[];
  }) => Promise<void>;
};

type FakeHeaderExtension = { uri: string; direction: string };

type FakeTransceiver = {
  mid: string | null;
  sender: FakeSender;
  direction: string;
  stopped: boolean;
  stop: () => void;
  headerExtensions: FakeHeaderExtension[];
  getHeaderExtensionsToNegotiate: () => FakeHeaderExtension[];
  setHeaderExtensionsToNegotiate: (exts: FakeHeaderExtension[]) => void;
};

const AUDIO_LEVEL = "urn:ietf:params:rtp-hdrext:ssrc-audio-level";

/** A sending microphone and a received voice, each with the level header. */
const LEVEL_SECTIONS = [
  "m=audio 9 UDP/TLS/RTP/SAVPF 111",
  "a=sendonly",
  "a=extmap:1 urn:ietf:params:rtp-hdrext:sdes:mid",
  `a=extmap:2 ${AUDIO_LEVEL}`,
  "m=audio 9 UDP/TLS/RTP/SAVPF 111",
  "a=recvonly",
  `a=extmap:2 ${AUDIO_LEVEL}`,
  "",
].join("\r\n");

/** How many times the level header appears: 1 means only on received audio. */
const levelLines = (sdp: unknown) => String(sdp).split(AUDIO_LEVEL).length - 1;

/** How the fake engine treats header extensions; reset before each test. */
const engine = {
  /** Whether transceivers have get/setHeaderExtensionsToNegotiate. */
  control: true,
  /** Whether offers carry the audio level extmap line. */
  levelLines: false,
  /** Whether setLocalDescription refuses an offer that was edited. */
  refuseEdits: false,
};

class FakePC {
  config: RTCConfiguration;
  transceivers: FakeTransceiver[] = [];
  localDescription: { type: string; sdp: string } | null = null;
  remoteDescriptions: Array<{ type: string; sdp: string }> = [];
  /** Tracks the next remote offer brings: mid and kind. */
  incoming: Array<{ mid: string; kind: "audio" | "video" }> = [];
  closed = false;
  signalingState: RTCSignalingState = "stable";
  rollbacks = 0;
  /** What a rollback goes back to: the last negotiated description. */
  private negotiated: FakePC["localDescription"] = null;
  ontrack: ((ev: unknown) => void) | null = null;
  connectionState: RTCPeerConnectionState = "new";
  onconnectionstatechange: (() => void) | null = null;
  become(state: RTCPeerConnectionState) {
    this.connectionState = state;
    this.onconnectionstatechange?.();
  }
  /** The codec the answer agrees for each kind of track sent. */
  agreed = { audio: "audio/opus", video: "video/VP8" };
  private nextMid = 0;

  constructor(config: RTCConfiguration) {
    this.config = config;
  }

  addTransceiver(
    track: FakeTrack,
    init: { direction: string; sendEncodings?: RTCRtpEncodingParameters[] },
  ) {
    const sender: FakeSender = {
      track,
      params: { encodings: init.sendEncodings ?? [{}] },
      replaceTrack: async (next) => {
        sender.track = next;
      },
      getParameters: () => ({
        encodings: sender.params.encodings.map((e) => ({ ...e })),
        codecs: [{ mimeType: this.agreed[track.kind as "audio" | "video"] }],
      }),
      setParameters: async (p) => {
        sender.params = p;
      },
    };
    const t = fakeTransceiver(null, sender, init.direction);
    this.transceivers.push(t);
    return t;
  }

  getTransceivers() {
    return this.transceivers;
  }

  /** Every offer the browser made, as made. */
  offers: string[] = [];

  async createOffer() {
    const sdp = engine.levelLines
      ? `offer-${this.transceivers.length}\r\n${LEVEL_SECTIONS}`
      : `offer-${this.transceivers.length}`;
    this.offers.push(sdp);
    return { type: "offer", sdp };
  }

  async createAnswer() {
    const sdp = engine.levelLines
      ? `answer-sdp\r\n${LEVEL_SECTIONS}`
      : "answer-sdp";
    this.offers.push(sdp);
    return { type: "answer", sdp };
  }

  async setLocalDescription(desc: { type: string; sdp?: string }) {
    if (desc.type === "rollback") {
      this.rollbacks += 1;
      this.signalingState = "stable";
      this.localDescription = this.negotiated;
      return;
    }
    if (
      engine.refuseEdits &&
      (desc.type === "offer" || desc.type === "answer") &&
      desc.sdp !== this.offers.at(-1)
    ) {
      throw new Error("InvalidModificationError");
    }
    for (const t of this.transceivers) {
      if (t.mid === null) t.mid = String(this.nextMid++);
    }
    this.localDescription = { type: desc.type, sdp: desc.sdp ?? "" };
    this.signalingState = desc.type === "offer" ? "have-local-offer" : "stable";
    if (desc.type === "answer") this.negotiated = this.localDescription;
  }

  async setRemoteDescription(desc: { type: string; sdp: string }) {
    // A real connection refuses a description in the wrong state: the queue must prevent it.
    if (desc.type === "offer" && this.signalingState !== "stable") {
      throw new Error(`offer in ${this.signalingState}`);
    }
    if (desc.type === "answer" && this.signalingState !== "have-local-offer") {
      throw new Error(`answer in ${this.signalingState}`);
    }
    this.remoteDescriptions.push(desc);
    this.signalingState =
      desc.type === "offer" ? "have-remote-offer" : "stable";
    if (desc.type === "answer") this.negotiated = this.localDescription;
    if (desc.type === "offer") {
      const arriving = this.incoming;
      this.incoming = [];
      for (const { mid, kind } of arriving) {
        this.transceivers.push(fakeTransceiver(mid, null, "recvonly"));
        this.ontrack?.({
          transceiver: { mid },
          receiver: { mid },
          track: { kind, enabled: true },
        });
      }
    }
  }

  close() {
    this.closed = true;
  }
}

function fakeTransceiver(
  mid: string | null,
  sender: FakeSender | null,
  direction: string,
): FakeTransceiver {
  const t: FakeTransceiver = {
    mid,
    sender: sender as FakeSender,
    direction,
    stopped: false,
    stop: () => {
      t.stopped = true;
    },
    headerExtensions: [{ uri: AUDIO_LEVEL, direction: "sendrecv" }],
    getHeaderExtensionsToNegotiate: () => t.headerExtensions,
    setHeaderExtensionsToNegotiate: (exts) => {
      t.headerExtensions = exts;
    },
  };
  if (!engine.control) {
    const bare = t as Partial<FakeTransceiver>;
    delete bare.getHeaderExtensionsToNegotiate;
    delete bare.setHeaderExtensionsToNegotiate;
  }
  return t;
}

type Handler = (
  op: LiveOp,
  fields: Record<string, unknown>,
) => LiveReply | Error;

function setup(
  opts: {
    role?: "guest" | "producer" | "host";
    handler?: Handler;
    e2ee?: SfuE2ee;
  } = {},
) {
  const calls: Array<[LiveOp, Record<string, unknown>]> = [];
  let pc: FakePC | null = null;
  let mid = 100;
  const pending: Array<{ mid: string; kind: "audio" | "video" }> = [];
  const defaultHandler: Handler = (op, fields) => {
    const base = { type: "Echo", command_type: "Live", op } as const;
    if (op === "publish")
      return { ...base, sdp_type: "answer", sdp: "srv-answer" };
    if (op === "pull") {
      const tracks = (
        fields.tracks as Array<{ participant_id: string; name: string }>
      ).map((t) => {
        mid += 1;
        pending.push({
          mid: String(mid),
          kind: t.name === CAMERA_TRACK ? "video" : "audio",
        });
        return {
          mid: String(mid),
          name: t.name,
          participant_id: t.participant_id,
        };
      });
      return {
        ...base,
        sdp_type: "offer",
        sdp: "srv-offer",
        renegotiate: true,
        tracks,
      };
    }
    if (op === "list") return { ...base, published: {} };
    return base;
  };
  const handler = opts.handler ?? defaultHandler;
  const channel = {
    request: vi.fn(async (op: LiveOp, fields: Record<string, unknown> = {}) => {
      calls.push([op, fields]);
      const out = handler(op, fields) ?? defaultHandler(op, fields);
      if (out instanceof Error) throw out;
      if (op === "pull" && pc) {
        pc.incoming.push(...pending.splice(0));
      }
      return out;
    }),
  };
  const remote = vi.fn();
  const gone = vi.fn();
  const video = vi.fn();
  const errors = vi.fn();
  const sfu = new RecordSfu({
    localId: "p_me",
    role: opts.role ?? "guest",
    localStream: null,
    channel,
    onRemoteTrack: remote,
    onRemoteGone: gone,
    onRemoteVideo: video,
    onError: errors,
    iceServers: [{ urls: "turn:relay.example" }],
    e2ee: opts.e2ee,
    createPeer: (config) => {
      pc = new FakePC(config);
      return pc as unknown as RTCPeerConnection;
    },
    makeStream: (tracks) => ({ tracks }) as unknown as MediaStream,
  });
  return {
    sfu,
    calls,
    remote,
    gone,
    video,
    errors,
    pc: () => pc as unknown as FakePC,
  };
}

function micStream(): { stream: MediaStream; track: FakeTrack } {
  const track: FakeTrack = { kind: "audio", enabled: true };
  return {
    stream: { getAudioTracks: () => [track] } as unknown as MediaStream,
    track,
  };
}

async function settle(sfu: RecordSfu): Promise<void> {
  await sfu.setLayer("nobody", LAYER_FULL); // runs after everything queued before it
}

describe("RecordSfu", () => {
  beforeEach(() => {
    engine.control = true;
    engine.levelLines = false;
    engine.refuseEdits = false;
  });

  it("opens one connection to the media server with the room's ICE servers", () => {
    const { pc } = setup();
    expect(pc().config).toEqual({
      iceServers: [{ urls: "turn:relay.example" }],
      bundlePolicy: "max-bundle",
    });
  });

  it("publishes the microphone with its mid and takes the server's answer", async () => {
    const { sfu, calls, pc } = setup();
    const { stream } = micStream();
    sfu.setLocalStream(stream);
    await settle(sfu);
    expect(calls[0]).toEqual([
      "publish",
      { offer: "offer-1", tracks: [{ mid: "0", name: MIC_TRACK }] },
    ]);
    expect(pc().transceivers[0]?.direction).toBe("sendonly");
    expect(pc().remoteDescriptions).toEqual([
      { type: "answer", sdp: "srv-answer" },
    ]);
    // A new microphone swaps the track without a new publish.
    const next = micStream();
    sfu.setLocalStream(next.stream);
    await settle(sfu);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(1);
    expect(pc().transceivers[0]?.sender.track).toBe(next.track);
    // Unencrypted, the negotiation is left as the browser makes it.
    expect(pc().transceivers[0]?.headerExtensions[0]?.direction).toBe(
      "sendrecv",
    );
  });

  it("sends the camera in a full and a small layer at the plan's caps", async () => {
    const { sfu, calls, pc } = setup();
    const camera = {
      kind: "video",
      enabled: true,
      getSettings: () => ({ width: 1280, height: 720 }),
    } as unknown as MediaStreamTrack;
    sfu.setLocalVideo({
      track: camera,
      caps: { maxBitrateBps: 600_000, maxFramerate: 15, maxHeight: 360 },
    });
    await settle(sfu);
    expect(calls[0]?.[1].tracks).toEqual([{ mid: "0", name: CAMERA_TRACK }]);
    expect(pc().transceivers[0]?.sender.params.encodings).toEqual([
      {
        rid: LAYER_FULL,
        scaleResolutionDownBy: 2,
        maxBitrate: 600_000,
        maxFramerate: 15,
      },
      {
        rid: LAYER_SMALL,
        scaleResolutionDownBy: 4,
        maxBitrate: 200_000,
        maxFramerate: 15,
      },
    ]);
    // Camera off: it stops on the server too, so the room hears it stopped.
    sfu.setLocalVideo(null);
    await settle(sfu);
    expect(pc().transceivers[0]?.stopped).toBe(true);
    expect(calls.at(-1)).toEqual(["close", { mids: ["0"] }]);
  });

  it("producers only watch and listen", async () => {
    const { sfu, calls } = setup({ role: "producer" });
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(0);
  });

  it("pulls what the room already publishes, answers, and hands each track to its person", async () => {
    const { sfu, calls, remote, video, pc } = setup({
      handler: (op) =>
        op === "list"
          ? {
              type: "Echo",
              command_type: "Live",
              published: { p_ava: { cam: 1, mic: 1 }, p_me: { mic: 1 } },
            }
          : (undefined as unknown as LiveReply),
    });
    await sfu.start();
    expect(calls.map(([op]) => op)).toEqual(["list", "pull", "answer"]);
    expect(calls[1]?.[1]).toEqual({
      tracks: [
        { participant_id: "p_ava", name: "cam" },
        { participant_id: "p_ava", name: "mic" },
      ],
    });
    expect(calls[2]?.[1]).toEqual({ answer: "answer-sdp" });
    expect(pc().remoteDescriptions[0]).toEqual({
      type: "offer",
      sdp: "srv-offer",
    });
    expect(remote).toHaveBeenCalledWith("p_ava", {
      tracks: [{ kind: "audio", enabled: true }],
    });
    expect(video).toHaveBeenCalledWith("p_ava", {
      tracks: [{ kind: "video", enabled: true }],
    });
  });

  it("drops someone's tracks when they stop, and pulls new ones when they start", async () => {
    const { sfu, calls, gone, video } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1, cam: 1 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(1);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(video).toHaveBeenLastCalledWith("p_bea", null);
    expect(calls.at(-1)).toEqual(["close", { mids: ["102"] }]); // the camera, pulled second
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: {},
    });
    await settle(sfu);
    expect(gone).toHaveBeenCalledWith("p_bea");
    // Its own tracks are never pulled.
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_me",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(1);
  });

  it("pulls a republished microphone when the empty update lands while busy (#6511)", async () => {
    const { sfu, calls, remote } = setup();
    const say = (tracks: Record<string, number>) =>
      sfu.handleLiveTracks({
        type: "LiveTracks",
        participant_id: "p_bea",
        tracks,
      });
    say({ mic: 1 });
    await settle(sfu);
    say({});
    say({ mic: 2 });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(2);
    expect(calls).toContainEqual(["close", { mids: ["101"] }]);
    expect(remote).toHaveBeenCalledTimes(2);
  });

  it("pulls a track again when it is republished under the same name (#6511)", async () => {
    const { sfu, calls, gone, video } = setup();
    const say = (tracks: Record<string, number>) =>
      sfu.handleLiveTracks({
        type: "LiveTracks",
        participant_id: "p_bea",
        tracks,
      });
    const pulled = () =>
      calls
        .filter(([op]) => op === "pull")
        .map(([, f]) =>
          (f.tracks as Array<{ name: string }>).map((x) => x.name),
        );
    say({ mic: 1 });
    await settle(sfu);
    say({ mic: 1, cam: 2 });
    await settle(sfu);
    say({ mic: 3, cam: 2 });
    await settle(sfu);
    say({ mic: 3, cam: 4 });
    await settle(sfu);
    expect(pulled()).toEqual([["mic"], ["cam"], ["mic"], ["cam"]]);
    expect(calls.filter(([op]) => op === "close")).toEqual([
      ["close", { mids: ["101"] }],
      ["close", { mids: ["102"] }],
    ]);
    expect(gone).toHaveBeenCalledTimes(1);
    expect(video).toHaveBeenCalledTimes(3);
  });

  it("pulls a camera again on its tile's layer when it is republished (#6511)", async () => {
    const { sfu, calls } = setup();
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    for (const cam of [1, 2]) {
      sfu.handleLiveTracks({
        type: "LiveTracks",
        participant_id: "p_bea",
        tracks: { cam },
      });
      await settle(sfu);
    }
    const pulls = calls.filter(([op]) => op === "pull");
    expect(pulls.map(([, f]) => f.rid)).toEqual([LAYER_SMALL, LAYER_SMALL]);
  });

  it("someone who leaves the roster is dropped, and nobody outside it is pulled", async () => {
    const { sfu, calls, gone } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    sfu.syncPeers(["p_me"]);
    await settle(sfu);
    expect(gone).toHaveBeenCalledWith("p_bea");
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_cal",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(1);
  });

  it("a track that stopped before the pull is skipped quietly", async () => {
    const { sfu, errors } = setup({
      handler: (op) =>
        op === "pull"
          ? new LiveRequestError("live_track_gone", "stopped")
          : (undefined as unknown as LiveReply),
    });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(errors).not.toHaveBeenCalled();
  });

  it("reports other failures and keeps going", async () => {
    let fail = true;
    const { sfu, errors, calls } = setup({
      handler: (op) => {
        if (op === "pull" && fail) {
          fail = false;
          return new LiveRequestError("live_media_unavailable", "down");
        }
        return undefined as unknown as LiveReply;
      },
    });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(errors).toHaveBeenCalledTimes(1);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(2);
    expect(errors).toHaveBeenCalledTimes(1); // the second pull went through
  });

  it("a mute only disables the microphone track", async () => {
    const { sfu } = setup();
    const { stream, track } = micStream();
    sfu.setLocalStream(stream);
    await settle(sfu);
    sfu.setSendEnabled(false);
    expect(track.enabled).toBe(false);
    sfu.setSendEnabled(true);
    expect(track.enabled).toBe(true);
  });

  it("switches a person's camera layer", async () => {
    const { sfu, calls } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { cam: 1 },
    });
    await settle(sfu);
    await sfu.setLayer("p_bea", LAYER_SMALL);
    expect(calls.at(-1)).toEqual(["layer", { mid: "101", rid: LAYER_SMALL }]);
  });

  it("takes each camera on the layer this screen wants, and none it hides (#6557)", async () => {
    const { sfu, calls, video } = setup();
    sfu.setVideoWants(
      new Map([
        ["p_bea", "small"],
        ["p_cy", "off"],
      ]),
    );
    for (const id of ["p_bea", "p_cy"]) {
      sfu.handleLiveTracks({
        type: "LiveTracks",
        participant_id: id,
        tracks: { mic: 1, cam: 1 },
      });
    }
    await settle(sfu);
    const pulls = calls.filter(([op]) => op === "pull").map(([, f]) => f);
    expect(pulls).toEqual([
      { tracks: [{ participant_id: "p_bea", name: "mic" }] },
      { tracks: [{ participant_id: "p_bea", name: "cam" }], rid: LAYER_SMALL },
      { tracks: [{ participant_id: "p_cy", name: "mic" }] },
    ]);
    expect(video).toHaveBeenCalledTimes(1);
    expect(video).toHaveBeenCalledWith("p_bea", expect.anything());
  });

  it("a bigger tile switches the layer, and a hidden camera is let go (#6557)", async () => {
    const { sfu, calls, video } = setup();
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1, cam: 1 },
    });
    await settle(sfu);
    const camMid = "102"; // the camera, pulled after the microphone
    sfu.setVideoWants(new Map([["p_bea", "full"]]));
    await settle(sfu);
    expect(calls.at(-1)).toEqual(["layer", { mid: camMid, rid: LAYER_FULL }]);
    const asked = calls.length;
    sfu.setVideoWants(new Map([["p_bea", "full"]]));
    await settle(sfu);
    expect(calls).toHaveLength(asked); // the same layer is not asked again
    sfu.setVideoWants(new Map([["p_bea", "off"]]));
    await settle(sfu);
    expect(calls.at(-1)).toEqual(["close", { mids: [camMid] }]);
    expect(video).toHaveBeenLastCalledWith("p_bea", null);
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    await settle(sfu);
    expect(calls.at(-2)).toEqual([
      "pull",
      { tracks: [{ participant_id: "p_bea", name: "cam" }], rid: LAYER_SMALL },
    ]);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(3);
  });

  it("without wants a camera goes back to the full picture, and a refused layer is quiet (#6557)", async () => {
    let refuse = false;
    const { sfu, calls, errors } = setup({
      handler: (op) =>
        op === "layer" && refuse
          ? new LiveRequestError(
              "That live track has stopped.",
              "live_track_gone",
            )
          : (undefined as unknown as LiveReply),
    });
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1, cam: 1 },
    });
    await settle(sfu);
    sfu.setVideoWants(null);
    await settle(sfu);
    expect(calls.at(-1)).toEqual(["layer", { mid: "102", rid: LAYER_FULL }]);
    refuse = true;
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    await settle(sfu);
    expect(errors).not.toHaveBeenCalled();
    // Not taken as done: the next change asks again.
    refuse = false;
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    await settle(sfu);
    expect(calls.at(-1)).toEqual(["layer", { mid: "102", rid: LAYER_SMALL }]);
  });

  it("a camera pull that fails is pulled again on the next change (#6557)", async () => {
    let failCamera = true;
    const { sfu, calls, pc } = setup();
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { cam: 1 },
    });
    const real = pc().setRemoteDescription.bind(pc());
    pc().setRemoteDescription = async (desc) => {
      if (failCamera && desc.type === "offer") throw new Error("bad offer");
      return real(desc);
    };
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(1);
    failCamera = false;
    sfu.setVideoWants(new Map([["p_bea", "small"]]));
    await settle(sfu);
    const pulls = calls.filter(([op]) => op === "pull");
    expect(pulls).toHaveLength(2);
    expect(pulls[1]?.[1]).toEqual({
      tracks: [{ participant_id: "p_bea", name: "cam" }],
      rid: LAYER_SMALL,
    });
    expect(calls.filter(([op]) => op === "layer")).toHaveLength(0);
  });

  it("with encryption, every track sent and received carries it (#6557)", async () => {
    const e2ee = {
      peerConfig: {
        encodedInsertableStreams: true,
      } as Partial<RTCConfiguration>,
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const { sfu, pc, video, remote } = setup({ e2ee });
    expect(
      (pc().config as { encodedInsertableStreams?: boolean })
        .encodedInsertableStreams,
    ).toBe(true);
    sfu.setLocalStream(micStream().stream);
    sfu.setLocalVideo({
      track: { kind: "video", enabled: true } as unknown as MediaStreamTrack,
      caps: { maxBitrateBps: 500_000, maxFramerate: 15, maxHeight: 360 },
    });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1, cam: 1 },
    });
    await settle(sfu);
    expect(e2ee.attachSender.mock.calls.map((c) => [c[1], c[2]])).toEqual([
      ["audio", false],
      ["video", false],
    ]);
    // The mic's speaking level stays off the wire to the media server.
    const levelOf = (kind: string) =>
      pc()
        .transceivers.find((t) => t.sender?.track?.kind === kind)
        ?.headerExtensions.find((ext) => ext.uri === AUDIO_LEVEL)?.direction;
    expect(levelOf("audio")).toBe("stopped");
    expect(levelOf("video")).toBe("sendrecv");
    expect(
      e2ee.attachReceiver.mock.calls
        .map((c) => `${c[1]}:${c[2]}`)
        .sort((x, y) => x.localeCompare(y)),
    ).toEqual(["p_bea:audio", "p_bea:video"]);
    expect(remote).toHaveBeenCalledWith("p_bea", expect.anything());
    expect(video).toHaveBeenCalledWith("p_bea", expect.anything());
  });

  it("drops the level header from the audio sent where the engine can't (#6557)", async () => {
    engine.control = false;
    engine.levelLines = true;
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const { sfu, pc, calls } = setup({ e2ee });
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    const sent = calls.find(([op]) => op === "publish")?.[1].offer;
    expect(levelLines(sent)).toBe(1);
    expect(String(sent)).toContain("sdes:mid");
    // The camera's offer describes the mic again: still without it.
    sfu.setLocalVideo({
      track: { kind: "video", enabled: true } as unknown as MediaStreamTrack,
      caps: { maxBitrateBps: 500_000, maxFramerate: 15, maxHeight: 360 },
    });
    await settle(sfu);
    expect(levelLines(pc().localDescription?.sdp)).toBe(1);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(2);
    // So does the answer to the server's offer when someone is pulled.
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    const answer = calls.find(([op]) => op === "answer")?.[1].answer;
    expect(levelLines(answer)).toBe(1);
  });

  it("an engine that refuses the edit sends its own offer (#6557)", async () => {
    engine.control = false;
    engine.levelLines = true;
    engine.refuseEdits = true;
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const { sfu, calls, errors } = setup({ e2ee });
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    expect(errors).not.toHaveBeenCalled();
    expect(levelLines(calls.find(([op]) => op === "publish")?.[1].offer)).toBe(
      2,
    );
  });

  it("leaves offers alone unencrypted, or where the engine has the control", async () => {
    engine.levelLines = true;
    engine.control = false;
    const plain = setup();
    plain.sfu.setLocalStream(micStream().stream);
    await settle(plain.sfu);
    expect(
      levelLines(plain.calls.find(([op]) => op === "publish")?.[1].offer),
    ).toBe(2);
    engine.control = true;
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const controlled = setup({ e2ee });
    controlled.sfu.setLocalStream(micStream().stream);
    await settle(controlled.sfu);
    // The engine left it out itself (its extension list), so the offer isn't edited.
    expect(
      levelLines(controlled.calls.find(([op]) => op === "publish")?.[1].offer),
    ).toBe(2);
  });

  it("a track encryption can't be put on is neither sent nor played (#6557)", async () => {
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => false),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => false),
    };
    const { sfu, calls, errors, remote, pc } = setup({ e2ee });
    sfu.setLocalStream(micStream().stream);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(0);
    const sent = pc().transceivers.find((t) => t.sender);
    expect(sent?.stopped).toBe(true);
    expect(errors.mock.calls.length).toBeGreaterThan(0);
    // Each a refusal, which the guest's page tells the host (#6557).
    expect(
      errors.mock.calls.every(([err]) => err instanceof E2eeRefusedError),
    ).toBe(true);
    expect(e2ee.attachReceiver).toHaveBeenCalled();
    expect(remote).not.toHaveBeenCalled();
    // Forgotten and closed on the server, so the next word pulls it again.
    expect(calls.some(([op]) => op === "close")).toBe(true);
  });

  it("an engine that throws putting encryption on a track plays nothing (#6557)", async () => {
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => {
        throw new Error("createEncodedStreams called twice");
      }),
    };
    const { sfu, errors, remote } = setup({ e2ee });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(remote).not.toHaveBeenCalled();
    expect(errors.mock.calls.length).toBeGreaterThan(0);
    // Each a refusal, which the guest's page tells the host (#6557).
    expect(
      errors.mock.calls.every(([err]) => err instanceof E2eeRefusedError),
    ).toBe(true);
  });

  it("a codec encryption can't seal is taken back, not sent as silence (#6557)", async () => {
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const { sfu, calls, errors, pc } = setup({ e2ee });
    pc().agreed.audio = "audio/red";
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(1);
    expect(calls.filter(([op]) => op === "close")).toHaveLength(1);
    expect(pc().transceivers[0]?.stopped).toBe(true);
    expect(errors.mock.calls.length).toBeGreaterThan(0);
    // Each a refusal, which the guest's page tells the host (#6557).
    expect(
      errors.mock.calls.every(([err]) => err instanceof E2eeRefusedError),
    ).toBe(true);
    // Not published again on the next change, and the camera still goes out.
    sfu.setLocalVideo({
      track: { kind: "video", enabled: true } as unknown as MediaStreamTrack,
      caps: { maxBitrateBps: 500_000, maxFramerate: 15, maxHeight: 360 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(2);
    expect(e2ee.attachSender.mock.calls.at(-1)?.[1]).toBe("video");
  });

  it("an engine that doesn't name the agreed codec is trusted only if it was pinned (#6557)", async () => {
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const { sfu, calls, errors, pc } = setup({ e2ee });
    pc().agreed.audio = "";
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    // jsdom has no capabilities, so nothing was pinned: refused.
    expect(calls.filter(([op]) => op === "close")).toHaveLength(1);
    expect(errors).toHaveBeenCalled();
  });

  it("a track that fires twice is decrypted once (#6557)", async () => {
    const e2ee = {
      peerConfig: {},
      attachSender: vi.fn<SfuE2ee["attachSender"]>(() => true),
      attachReceiver: vi.fn<SfuE2ee["attachReceiver"]>(() => true),
    };
    const { sfu, pc } = setup({ e2ee });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    const mid = pc().transceivers.find((t) => !t.sender)?.mid;
    pc().ontrack?.({
      transceiver: { mid },
      receiver: { mid },
      track: { kind: "audio", enabled: true },
    });
    expect(e2ee.attachReceiver).toHaveBeenCalledTimes(1);
  });

  it("closing tells the room everyone's tracks ended and stops all work", async () => {
    const { sfu, gone, video, calls, pc } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1, cam: 1 },
    });
    await settle(sfu);
    sfu.dispose();
    expect(gone).toHaveBeenCalledWith("p_bea");
    expect(video).toHaveBeenLastCalledWith("p_bea", null);
    expect(pc().closed).toBe(true);
    const before = calls.length;
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_cal",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(calls.length).toBe(before);
  });

  it("a refused publish rolls back, and the next change publishes again", async () => {
    let refuse = true;
    const { sfu, calls, errors, pc } = setup({
      handler: (op) => {
        if (op === "publish" && refuse) {
          refuse = false;
          return new LiveRequestError("live_media_unavailable", "down");
        }
        return undefined as unknown as LiveReply;
      },
    });
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    expect(errors).toHaveBeenCalledTimes(1);
    expect(pc().rollbacks).toBe(1);
    expect(pc().signalingState).toBe("stable");
    expect(pc().transceivers[0]?.stopped).toBe(true);
    // Receiving still works on the rolled-back connection.
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    sfu.setLocalStream(micStream().stream);
    await settle(sfu);
    expect(calls.filter(([op]) => op === "publish")).toHaveLength(2);
    expect(errors).toHaveBeenCalledTimes(1);
  });

  it("a failed answer forgets the tracks, so the room's next word pulls them again", async () => {
    let refuse = true;
    const { sfu, calls, errors, remote } = setup({
      handler: (op) => {
        if (op === "answer" && refuse) {
          refuse = false;
          return new LiveRequestError("live_media_refused", "no");
        }
        return undefined as unknown as LiveReply;
      },
    });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(errors).toHaveBeenCalledTimes(1);
    expect(calls.at(-1)).toEqual(["close", { mids: ["101"] }]);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(2);
    expect(remote).toHaveBeenCalledTimes(2);
  });

  it("a stopped track's receiver is stopped too", async () => {
    const { sfu, pc } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    await settle(sfu);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: {},
    });
    await settle(sfu);
    expect(pc().transceivers.find((t) => t.mid === "101")?.stopped).toBe(true);
  });

  it("work still queued when it closes never runs", async () => {
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const { sfu, calls } = setup();
    const channel = (
      sfu as unknown as { channel: { request: (...a: unknown[]) => unknown } }
    ).channel;
    const original = channel.request;
    channel.request = async (...args: unknown[]) => {
      await held;
      return original(...args);
    };
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: { mic: 1 },
    });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_cal",
      tracks: { mic: 1 },
    });
    sfu.dispose();
    release();
    await settle(sfu);
    // The first step was already running; the second never starts.
    expect(
      calls.filter(([, f]) => JSON.stringify(f).includes("p_cal")),
    ).toHaveLength(0);
  });
});

describe("the room's media connection recovers (#6557)", () => {
  function room(published: Record<string, Record<string, number>> = {}) {
    const peers: FakePC[] = [];
    const asked: Array<Record<string, unknown>> = [];
    /** Refuses every request, or only the `only` ones. */
    const host = {
      refuse: null as string | null,
      only: null as string | null,
      silent: null as string | null,
    };
    vi.stubGlobal(
      "RTCPeerConnection",
      class extends FakePC {
        constructor(config: RTCConfiguration) {
          super(config);
          peers.push(this);
        }
      },
    );
    const onError = vi.fn();
    const onRecovered = vi.fn();
    const transport = createLiveTransport({
      mode: "sfu",
      localId: "p_me",
      role: "guest",
      localStream: micStream().stream,
      send: vi.fn(),
      sendLive: (payload) => {
        asked.push(payload);
        if (payload.op === host.silent) return true;
        const reply = {
          type: "Echo",
          command_type: "Live",
          op: payload.op,
          request_id: payload.request_id,
          ...(host.refuse && (host.only === null || host.only === payload.op)
            ? { error: { code: host.refuse, detail: "refused" } }
            : payload.op === "publish"
              ? { sdp_type: "answer", sdp: "srv-answer" }
              : { published }),
        };
        queueMicrotask(() => emitRecordLive(reply as LiveReply));
        return true;
      },
      onRemoteTrack: vi.fn(),
      onRemoteGone: vi.fn(),
      onRemoteVideo: vi.fn(),
      onError,
      onRecovered,
    });
    transport.start();
    const pc = (i: number) => peers[i] as FakePC;
    return { transport, peers, pc, asked, host, onError, onRecovered };
  }

  const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

  async function connected() {
    const r = room();
    await wait(0);
    r.pc(0).become("connected");
    return r;
  }

  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("rebuilds a failed connection with a new peer id, publishing and listing again", async () => {
    const r = await connected();
    r.asked.length = 0;
    r.pc(0).become("failed");
    await wait(7_999);
    expect(r.peers).toHaveLength(1);
    await wait(1);
    expect(r.peers).toHaveLength(2);
    expect(r.pc(0).closed).toBe(true);
    expect(r.asked.map((a) => a.op)).toEqual(["publish", "list"]);
    r.pc(1).become("connected");
    await wait(120_000);
    expect(r.peers).toHaveLength(2);
    expect(r.onRecovered).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
    r.transport.dispose();
  });

  it("leaves a connection that is only disconnected for a moment", async () => {
    const r = await connected();
    r.pc(0).become("disconnected");
    await wait(5_000);
    r.pc(0).become("connected");
    await wait(60_000);
    expect(r.peers).toHaveLength(1);
    r.pc(0).become("disconnected");
    await wait(8_000);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("spreads the room's rebuilds out at random", async () => {
    vi.mocked(Math.random).mockReturnValue(0.999);
    const r = await connected();
    r.pc(0).become("failed");
    await wait(15_900);
    expect(r.peers).toHaveLength(1);
    await wait(100);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("rebuilds again, more slowly, while the rebuild's requests fail", async () => {
    const r = await connected();
    r.host.refuse = "live_media_unavailable";
    r.pc(0).become("failed");
    await wait(8_000);
    expect(r.peers).toHaveLength(2);
    await wait(15_999);
    expect(r.peers).toHaveLength(2);
    await wait(1);
    expect(r.peers).toHaveLength(3);
    await wait(30_000);
    expect(r.peers).toHaveLength(4);
    expect(r.onRecovered).not.toHaveBeenCalled();
    r.host.refuse = null;
    await wait(30_000);
    r.pc(4).become("connected");
    await wait(120_000);
    expect(r.peers).toHaveLength(5);
    expect(r.onRecovered).toHaveBeenCalledTimes(1);
    r.transport.dispose();
  });

  it("rebuilds again when the new connection never connects", async () => {
    const r = await connected();
    r.pc(0).become("failed");
    await wait(8_000);
    r.pc(1).become("connecting");
    await wait(16_000);
    expect(r.peers).toHaveLength(3);
    r.transport.dispose();
  });

  it("never rebuilds a working connection because one person can't be pulled", async () => {
    const r = room({ p_b: { mic: 1 } });
    r.host.refuse = "live_media_unavailable";
    r.host.only = "pull";
    await wait(0);
    r.pc(0).become("connected");
    await wait(600_000);
    expect(r.peers).toHaveLength(1);
    r.pc(0).become("failed");
    await wait(8_000);
    r.pc(1).become("connected");
    await wait(600_000);
    expect(r.peers).toHaveLength(2);
    expect(r.onRecovered).not.toHaveBeenCalled();
    r.transport.dispose();
  });

  it("rebuilds again after a rebuild that had one pull refused then failed", async () => {
    const r = room({ p_b: { mic: 1 } });
    await wait(0);
    r.pc(0).become("connected");
    r.host.refuse = "live_media_refused";
    r.host.only = "pull";
    r.pc(0).become("failed");
    await wait(8_000);
    r.pc(1).become("connected");
    r.host.refuse = null;
    r.pc(1).become("failed");
    await wait(16_000);
    expect(r.peers).toHaveLength(3);
    r.pc(2).become("connected");
    await wait(120_000);
    expect(r.peers).toHaveLength(3);
    expect(r.onRecovered).toHaveBeenCalledTimes(1);
    r.transport.dispose();
  });

  it("pulls the others when one person can't be pulled", async () => {
    const pulled: unknown[] = [];
    const r = room({ p_b: { mic: 1 }, p_c: { mic: 1 } });
    r.host.refuse = "live_media_refused";
    r.host.only = "pull";
    await wait(0);
    for (const a of r.asked) {
      if (a.op === "pull") pulled.push(a.tracks);
    }
    expect(pulled).toEqual([
      [{ participant_id: "p_b", name: "mic" }],
      [{ participant_id: "p_c", name: "mic" }],
    ]);
    r.transport.dispose();
  });

  it("leaves a rebuild that is still pulling after a refused request", async () => {
    const r = room({ p_b: { mic: 1 }, p_c: { mic: 1 } });
    await wait(0);
    r.pc(0).become("connected");
    // The new connection's publish is refused, and each pull goes unanswered
    // until it times out.
    r.host.refuse = "live_media_refused";
    r.host.only = "publish";
    r.host.silent = "pull";
    r.pc(0).become("failed");
    await wait(8_000);
    r.pc(1).become("connecting");
    await wait(16_000);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("keeps trying while a rebuild's own requests are refused for now", async () => {
    const r = await connected();
    r.host.refuse = "live_media_refused";
    r.pc(0).become("failed");
    await wait(120_000);
    expect(r.peers.length).toBeGreaterThan(3);
    expect(r.onRecovered).not.toHaveBeenCalled();
    r.host.refuse = null;
    await wait(40_000);
    r.pc(r.peers.length - 1).become("connected");
    expect(r.onRecovered).toHaveBeenCalledTimes(1);
    r.transport.dispose();
  });

  it("stops when the media server is off", async () => {
    const r = await connected();
    r.host.refuse = "live_media_off";
    r.pc(0).become("failed");
    await wait(120_000);
    expect(r.peers).toHaveLength(2);
    expect(r.onError).toHaveBeenCalled();
    expect(r.onRecovered).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
    // A socket reconnect still rebuilds.
    r.host.refuse = null;
    r.transport.relink();
    await wait(0);
    r.pc(2).become("connected");
    await wait(60_000);
    expect(r.peers).toHaveLength(3);
    r.transport.dispose();
  });

  it("still rebuilds a connection that fails after a final refusal", async () => {
    const r = await connected();
    r.host.refuse = "live_media_off";
    emitRecordLive({
      type: "LiveTracks",
      participant_id: "p_b",
      tracks: { mic: 1 },
    });
    await wait(0);
    expect(r.onError).toHaveBeenCalled();
    r.host.refuse = null;
    r.pc(0).become("failed");
    await wait(8_000);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("rebuilds a first connection that never connects", async () => {
    const r = room();
    await wait(8_000);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("rebuilds a first connection whose own requests failed", async () => {
    const r = room();
    r.host.refuse = "live_media_unavailable";
    await wait(8_000);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("starts the wait over when the socket reconnect replaces the connection", async () => {
    const r = await connected();
    r.pc(0).become("disconnected");
    r.transport.relink();
    await wait(0);
    r.pc(1).become("connected");
    await wait(60_000);
    expect(r.peers).toHaveLength(2);
    r.transport.dispose();
  });

  it("leaves no connection or timer behind when the room closes mid-recovery", async () => {
    const r = await connected();
    r.host.refuse = "live_media_unavailable";
    r.pc(0).become("failed");
    await wait(8_000);
    r.transport.dispose();
    await wait(120_000);
    expect(r.peers).toHaveLength(2);
    expect(r.peers.every((p) => p.closed)).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });
});
