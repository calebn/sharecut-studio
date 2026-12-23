import { describe, expect, it, vi } from "vitest";
import { type LiveOp, type LiveReply, LiveRequestError } from "./liveChannel";
import {
  CAMERA_TRACK,
  LAYER_FULL,
  LAYER_SMALL,
  MIC_TRACK,
  RecordSfu,
} from "./sfu";

type FakeTrack = { kind: "audio" | "video"; enabled: boolean };

type FakeSender = {
  track: FakeTrack | null;
  params: { encodings: RTCRtpEncodingParameters[] };
  replaceTrack: (track: FakeTrack | null) => Promise<void>;
  getParameters: () => { encodings: RTCRtpEncodingParameters[] };
  setParameters: (p: {
    encodings: RTCRtpEncodingParameters[];
  }) => Promise<void>;
};

type FakeTransceiver = {
  mid: string | null;
  sender: FakeSender;
  direction: string;
  stopped: boolean;
  stop: () => void;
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
  ontrack: ((ev: unknown) => void) | null = null;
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

  async createOffer() {
    return { type: "offer", sdp: `offer-${this.transceivers.length}` };
  }

  async createAnswer() {
    return { type: "answer", sdp: "answer-sdp" };
  }

  async setLocalDescription(desc: { type: string; sdp?: string }) {
    if (desc.type === "rollback") {
      this.rollbacks += 1;
      this.signalingState = "stable";
      return;
    }
    for (const t of this.transceivers) {
      if (t.mid === null) t.mid = String(this.nextMid++);
    }
    this.localDescription = { type: desc.type, sdp: desc.sdp ?? "" };
    this.signalingState = desc.type === "offer" ? "have-local-offer" : "stable";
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
    if (desc.type === "offer") {
      const arriving = this.incoming;
      this.incoming = [];
      for (const { mid, kind } of arriving) {
        this.transceivers.push(fakeTransceiver(mid, null, "recvonly"));
        this.ontrack?.({
          transceiver: { mid },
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
  const t = {
    mid,
    sender: sender as FakeSender,
    direction,
    stopped: false,
    stop: () => {
      t.stopped = true;
    },
  };
  return t;
}

type Handler = (
  op: LiveOp,
  fields: Record<string, unknown>,
) => LiveReply | Error;

function setup(
  opts: { role?: "guest" | "producer" | "host"; handler?: Handler } = {},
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
              published: { p_ava: ["cam", "mic"], p_me: ["mic"] },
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
      tracks: ["mic", "cam"],
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(1);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: ["mic"],
    });
    await settle(sfu);
    expect(video).toHaveBeenLastCalledWith("p_bea", null);
    expect(calls.at(-1)).toEqual(["close", { mids: ["102"] }]); // the camera, pulled second
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: [],
    });
    await settle(sfu);
    expect(gone).toHaveBeenCalledWith("p_bea");
    // Its own tracks are never pulled.
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_me",
      tracks: ["mic"],
    });
    await settle(sfu);
    expect(calls.filter(([op]) => op === "pull")).toHaveLength(1);
  });

  it("someone who leaves the roster is dropped, and nobody outside it is pulled", async () => {
    const { sfu, calls, gone } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: ["mic"],
    });
    await settle(sfu);
    sfu.syncPeers(["p_me"]);
    await settle(sfu);
    expect(gone).toHaveBeenCalledWith("p_bea");
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_cal",
      tracks: ["mic"],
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
      tracks: ["mic"],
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
      tracks: ["mic"],
    });
    await settle(sfu);
    expect(errors).toHaveBeenCalledTimes(1);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: ["mic"],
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
      tracks: ["cam"],
    });
    await settle(sfu);
    await sfu.setLayer("p_bea", LAYER_SMALL);
    expect(calls.at(-1)).toEqual(["layer", { mid: "101", rid: LAYER_SMALL }]);
  });

  it("closing tells the room everyone's tracks ended and stops all work", async () => {
    const { sfu, gone, video, calls, pc } = setup();
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: ["mic", "cam"],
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
      tracks: ["mic"],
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
      tracks: ["mic"],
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
      tracks: ["mic"],
    });
    await settle(sfu);
    expect(errors).toHaveBeenCalledTimes(1);
    expect(calls.at(-1)).toEqual(["close", { mids: ["101"] }]);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: ["mic"],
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
      tracks: ["mic"],
    });
    await settle(sfu);
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_bea",
      tracks: [],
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
      tracks: ["mic"],
    });
    sfu.handleLiveTracks({
      type: "LiveTracks",
      participant_id: "p_cal",
      tracks: ["mic"],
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
