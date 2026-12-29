import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { at, first } from "../../test/at";
import { directVideoKeys } from "../e2ee/directVideoKeys";
import { E2eeRefusedError } from "../e2ee/refused";
import { emitRecordLive, subscribeRecordLive } from "./liveBus";
import {
  LIVE_CLOSED_CODE,
  type LiveChannel,
  type LiveReply,
  LiveRequestError,
} from "./liveChannel";
import { HELLO_RETRY_MS, startLiveKeys } from "./liveKeys";
import { createLiveTransport, type LiveTransportOpts } from "./liveTransport";
import type { IceServerRefreshResult, RecordMeshOpts } from "./mesh";
import type { RecordSfuOpts } from "./sfu";
import { emitRecordSignal, type RecordSignal } from "./signalBus";

const made = vi.hoisted(() => ({
  meshes: [] as Array<{ opts: RecordMeshOpts; calls: unknown[][] }>,
  sfus: [] as Array<{
    opts: RecordSfuOpts;
    calls: unknown[][];
    sfu: { link: string };
  }>,
  /** What the next media connection's `start` resolves with. */
  start: undefined as Promise<void> | undefined,
}));

/** `undefined`: the real `MESH_E2EE_ON`. */
const meshE2ee = vi.hoisted(() => ({ on: undefined as boolean | undefined }));

vi.mock("../e2ee/liveSetup", async (importOriginal) => {
  const real = await importOriginal<typeof import("../e2ee/liveSetup")>();
  return {
    ...real,
    get MESH_E2EE_ON() {
      return meshE2ee.on ?? real.MESH_E2EE_ON;
    },
  };
});

// The real key exchange, watched, so a test can tell it never started.
vi.mock("./liveKeys", async (importOriginal) => {
  const real = await importOriginal<typeof import("./liveKeys")>();
  return { ...real, startLiveKeys: vi.fn(real.startLiveKeys) };
});

vi.mock("./mesh", () => ({
  RecordMesh: class {
    calls: unknown[][] = [];
    constructor(opts: RecordMeshOpts) {
      made.meshes.push({ opts, calls: this.calls });
    }
    handleSignal(msg: unknown) {
      this.calls.push(["signal", msg]);
      return Promise.resolve();
    }
    syncPeers(peers: unknown, selfGen: unknown) {
      this.calls.push(["peers", peers, selfGen]);
    }
    setLocalStream() {}
    setLocalVideo() {}
    setSendEnabled() {}
    updateIceServers(servers: unknown, expiresAtMs: unknown) {
      this.calls.push(["ice", servers, expiresAtMs]);
    }
    getDiagnostics() {
      return { peers: {}, viaRelay: true, restartCount: 0 };
    }
    dispose() {
      this.calls.push(["dispose"]);
    }
  },
}));

vi.mock("./sfu", () => ({
  RecordSfu: class {
    calls: unknown[][] = [];
    link = "idle";
    constructor(opts: RecordSfuOpts) {
      made.sfus.push({ opts, calls: this.calls, sfu: this });
    }
    start() {
      this.calls.push(["start"]);
      return made.start ?? Promise.resolve();
    }
    handleLiveTracks(event: unknown) {
      this.calls.push(["tracks", event]);
    }
    syncPeers(ids: unknown) {
      this.calls.push(["peers", ids]);
    }
    setLocalStream() {}
    setLocalVideo(video: unknown) {
      this.calls.push(["video", video]);
    }
    setVideoWants(wants: unknown) {
      this.calls.push(["wants", wants]);
    }
    setSendEnabled(enabled: unknown) {
      this.calls.push(["send", enabled]);
    }
    dispose() {
      this.calls.push(["dispose"]);
    }
  },
}));

function opts(overrides: Partial<LiveTransportOpts> = {}): LiveTransportOpts {
  return {
    mode: "mesh",
    localId: "p_a",
    role: "guest",
    localStream: null,
    send: vi.fn(),
    onRemoteTrack: vi.fn(),
    onRemoteGone: vi.fn(),
    onRemoteVideo: vi.fn(),
    onError: vi.fn(),
    ...overrides,
  };
}

const signal: RecordSignal = {
  type: "Signal",
  from: "p_b",
  to: "p_a",
  candidate: { candidate: "c" },
};

afterEach(() => {
  made.meshes.length = 0;
  made.sfus.length = 0;
  meshE2ee.on = undefined;
  vi.mocked(startLiveKeys).mockClear();
});

const personSetup = (fingerprint: string, linkSecret: Uint8Array) =>
  ({
    role: "person",
    roomId: "s_1",
    hostFingerprint: fingerprint,
    linkSecret,
  }) as const;

describe("createLiveTransport", () => {
  it("runs the mesh by default and hears signals only once started", () => {
    const transport = createLiveTransport(opts());
    expect(made.meshes).toHaveLength(1);
    expect(made.sfus).toHaveLength(0);
    const mesh = at(made.meshes, 0);
    emitRecordSignal(signal); // held until someone listens
    expect(mesh.calls).toEqual([]);
    transport.start();
    expect(mesh.calls).toEqual([["signal", signal]]);
    transport.syncPeers([{ id: "p_b", gen: 3 }], 2);
    transport.updateIceServers([], 5);
    expect(transport.getDiagnostics()?.viaRelay).toBe(true);
    transport.dispose();
    emitRecordSignal({ ...signal, candidate: { candidate: "late" } });
    expect(mesh.calls).toEqual([
      ["signal", signal],
      ["peers", [{ id: "p_b", gen: 3 }], 2],
      ["ice", [], 5],
      ["dispose"],
    ]);
    // The next room hears what this one stopped listening to.
    const next = createLiveTransport(opts());
    next.start();
    expect(at(made.meshes, 1).calls).toEqual([
      ["signal", { ...signal, candidate: { candidate: "late" } }],
    ]);
    next.dispose();
  });

  it("stays on the mesh when it can't send to the media server", () => {
    createLiveTransport(opts({ mode: "sfu" }));
    expect(made.meshes).toHaveLength(1);
    expect(made.sfus).toHaveLength(0);
  });

  it("goes through the media server when the room has one", async () => {
    const sendLive = vi.fn<(payload: Record<string, unknown>) => boolean>(
      () => true,
    );
    const transport = createLiveTransport(opts({ mode: "sfu", sendLive }));
    expect(made.meshes).toHaveLength(0);
    const sfu = at(made.sfus, 0);
    expect(sfu.calls).toEqual([]);
    transport.start();
    expect(sfu.calls).toEqual([["start"]]);

    const channel = sfu.opts.channel as Pick<LiveChannel, "request">;
    const reply = channel.request("list");
    const sent = first(first(sendLive.mock.calls));
    expect(sent).toMatchObject({ op: "list" });
    const answer: LiveReply = {
      type: "Echo",
      command_type: "Live",
      op: "list",
      request_id: String(sent.request_id),
      published: {},
    };
    emitRecordLive(answer);
    await expect(reply).resolves.toEqual(answer);

    const tracks = {
      type: "LiveTracks" as const,
      participant_id: "p_b",
      tracks: { mic: 1 },
    };
    emitRecordLive(tracks);
    transport.syncPeers([{ id: "p_b", gen: 1 }]);
    transport.updateIceServers([], 1);
    expect(transport.getDiagnostics()).toBeUndefined();
    expect(sfu.calls).toEqual([
      ["start"],
      ["tracks", tracks],
      ["peers", ["p_b"]],
    ]);

    const waiting = channel.request("list");
    transport.dispose();
    await expect(waiting).rejects.toMatchObject({
      code: "live_channel_closed",
    });
    emitRecordLive({ ...tracks, tracks: {} });
    expect(sfu.calls.at(-1)).toEqual(["dispose"]);
  });

  it("with encryption, the connection carries it and the key exchange runs (#6557)", async () => {
    const { hostRoomKeys } = await import("../e2ee/hostRoomKeys");
    const keys = await hostRoomKeys("s_1", {
      get: async () => undefined,
      set: async () => undefined,
    });
    const sendE2ee = vi.fn(() => true);
    const transport = createLiveTransport(
      opts({
        mode: "sfu",
        localId: "p_ava",
        sendLive: () => true,
        e2ee: {
          role: "person",
          roomId: "s_1",
          hostFingerprint: keys.fingerprint,
          linkSecret: keys.linkSecret,
        },
        sendE2ee,
      }),
    );
    const sfu = at(made.sfus, 0);
    expect(sfu.opts.e2ee).toBeDefined();
    expect(sendE2ee).not.toHaveBeenCalled();
    transport.start();
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    expect(first(first(sendE2ee.mock.calls))).toMatchObject({ kind: "hello" });
    transport.dispose();
  });

  it("without a way to send keys, the connection carries no encryption", () => {
    createLiveTransport(
      opts({
        mode: "sfu",
        sendLive: () => true,
        e2ee: {
          role: "person",
          roomId: "s_1",
          hostFingerprint: "x".repeat(43),
          linkSecret: new Uint8Array(32),
        },
      }),
    );
    expect(at(made.sfus, 0).opts.e2ee).toBeUndefined();
  });

  it("gives the mesh no encryption while MESH_E2EE_ON is off", () => {
    meshE2ee.on = false;
    const sendE2ee = vi.fn(() => true);
    const transport = createLiveTransport(
      opts({ e2ee: personSetup("x".repeat(43), new Uint8Array(32)), sendE2ee }),
    );
    expect(at(made.meshes, 0).opts.e2ee).toBeUndefined();
    transport.start();
    transport.syncPeers([{ id: "p_b", gen: 1 }]);
    // Keys go out later, so watch the exchange itself: it never starts.
    expect(startLiveKeys).not.toHaveBeenCalled();
    transport.dispose();
    expect(sendE2ee).not.toHaveBeenCalled();
  });

  it("once MESH_E2EE_ON is on, each pair carries encryption and the keys run", async () => {
    meshE2ee.on = true;
    const { hostRoomKeys } = await import("../e2ee/hostRoomKeys");
    const keys = await hostRoomKeys("s_1", {
      get: async () => undefined,
      set: async () => undefined,
    });
    const sendE2ee = vi.fn(() => true);
    const transport = createLiveTransport(
      opts({
        localId: "p_ava",
        e2ee: personSetup(keys.fingerprint, keys.linkSecret),
        sendE2ee,
      }),
    );
    expect(at(made.meshes, 0).opts.e2ee).toBeDefined();
    transport.start();
    expect(startLiveKeys).toHaveBeenCalledTimes(1);
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    expect(first(first(sendE2ee.mock.calls))).toMatchObject({ kind: "hello" });
    // The room's keys seal its camera video too, for as long as it is open.
    const { sink } = first(first(vi.mocked(startLiveKeys).mock.calls));
    await sink.addRoomKey(1, new Uint8Array(32).fill(1));
    await sink.setSendEpoch(1);
    expect((await directVideoKeys.sendKey("p_ava"))?.epoch).toBe(1);
    transport.dispose();
    expect(await directVideoKeys.sendKey("p_ava")).toBeNull();
    // Without a way to send keys, still none.
    createLiveTransport(
      opts({ e2ee: personSetup(keys.fingerprint, keys.linkSecret) }),
    );
    expect(at(made.meshes, 1).opts.e2ee).toBeUndefined();
  });

  it("keeps the mesh and says hello for the room key at once on a replaced socket", async () => {
    meshE2ee.on = true;
    const { hostRoomKeys } = await import("../e2ee/hostRoomKeys");
    const keys = await hostRoomKeys("s_3", {
      get: async () => undefined,
      set: async () => undefined,
    });
    const sendE2ee = vi.fn(() => true);
    const transport = createLiveTransport(
      opts({
        localId: "p_cal",
        e2ee: {
          role: "person",
          roomId: "s_3",
          hostFingerprint: keys.fingerprint,
          linkSecret: keys.linkSecret,
        },
        sendE2ee,
      }),
    );
    transport.start();
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    sendE2ee.mockClear();
    expect(transport.relink()).toBe(false);
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled(), {
      timeout: HELLO_RETRY_MS / 2,
    });
    expect(first(first(sendE2ee.mock.calls))).toMatchObject({ kind: "hello" });
    expect(made.meshes).toHaveLength(1);
    transport.dispose();
  });

  it("says hello for the room key again as soon as it replaces the media connection", async () => {
    const { hostRoomKeys } = await import("../e2ee/hostRoomKeys");
    const keys = await hostRoomKeys("s_2", {
      get: async () => undefined,
      set: async () => undefined,
    });
    const sendE2ee = vi.fn(() => true);
    const transport = createLiveTransport(
      opts({
        mode: "sfu",
        localId: "p_bea",
        sendLive: () => true,
        e2ee: {
          role: "person",
          roomId: "s_2",
          hostFingerprint: keys.fingerprint,
          linkSecret: keys.linkSecret,
        },
        sendE2ee,
      }),
    );
    transport.start();
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    sendE2ee.mockClear();
    transport.relink();
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled(), {
      timeout: HELLO_RETRY_MS / 2,
    });
    expect(first(first(sendE2ee.mock.calls))).toMatchObject({ kind: "hello" });
    transport.dispose();
  });

  it("keeps the media connection encrypted when it replaces it", () => {
    const transport = createLiveTransport(
      opts({
        mode: "sfu",
        sendLive: () => true,
        e2ee: {
          role: "person",
          roomId: "s_1",
          hostFingerprint: "x".repeat(43),
          linkSecret: new Uint8Array(32),
        },
        sendE2ee: () => true,
      }),
    );
    transport.start();
    expect(transport.relink()).toBe(true);
    expect(at(made.sfus, 1).opts.e2ee).toBeDefined();
    expect(at(made.sfus, 1).opts.e2ee).toBe(at(made.sfus, 0).opts.e2ee);
    transport.dispose();
  });

  it("keeps the room key and says hello again when it rebuilds a failed connection", async () => {
    vi.useFakeTimers();
    const sendE2ee = vi.fn(() => true);
    const { hostRoomKeys } = await import("../e2ee/hostRoomKeys");
    const keys = await hostRoomKeys("s_4", {
      get: async () => undefined,
      set: async () => undefined,
    });
    const transport = createLiveTransport(
      opts({
        mode: "sfu",
        localId: "p_dee",
        sendLive: () => true,
        e2ee: personSetup(keys.fingerprint, keys.linkSecret),
        sendE2ee,
      }),
    );
    transport.start();
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    sendE2ee.mockClear();
    const first = at(made.sfus, 0);
    first.sfu.link = "failed";
    first.opts.onStateChange?.();
    await vi.advanceTimersByTimeAsync(16_000);
    expect(at(made.sfus, 1).opts.e2ee).toBe(first.opts.e2ee);
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    transport.dispose();
    vi.useRealTimers();
  });

  it("carries mute, camera, wants and roster over to a rebuilt connection", async () => {
    vi.useFakeTimers();
    const transport = createLiveTransport(
      opts({ mode: "sfu", sendLive: () => true }),
    );
    transport.start();
    const video = { track: {} } as Parameters<
      typeof transport.setLocalVideo
    >[0];
    const wants = new Map([["p_b", "off" as const]]);
    transport.setSendEnabled(false);
    transport.setLocalVideo(video);
    transport.setVideoWants(wants);
    transport.syncPeers([{ id: "p_b", gen: 1 }]);
    const failed = at(made.sfus, 0);
    failed.sfu.link = "failed";
    failed.opts.onStateChange?.();
    await vi.advanceTimersByTimeAsync(16_000);
    expect(at(made.sfus, 1).calls).toEqual([
      ["send", false],
      ["video", video],
      ["wants", wants],
      ["peers", ["p_b"]],
      ["start"],
    ]);
    transport.dispose();
    vi.useRealTimers();
  });

  it("refuses a request at once when the room's socket is down", async () => {
    const transport = createLiveTransport(
      opts({ mode: "sfu", sendLive: () => false }),
    );
    transport.start();
    const channel = at(made.sfus, 0).opts.channel as Pick<
      LiveChannel,
      "request"
    >;
    await expect(channel.request("list")).rejects.toMatchObject({
      code: "live_channel_closed",
    });
    transport.dispose();
  });
});

describe("rebuilding the media connection", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000_000);
    vi.spyOn(Math, "random").mockReturnValue(0);
    made.sfus.length = 0;
  });

  afterEach(() => {
    made.start = undefined;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

  function open(overrides: Partial<LiveTransportOpts> = {}) {
    const transport = createLiveTransport(
      opts({ mode: "sfu", sendLive: () => true, ...overrides }),
    );
    transport.start();
    return transport;
  }

  function move(i: number, link: string) {
    const media = at(made.sfus, i);
    media.sfu.link = link;
    media.opts.onStateChange?.();
  }

  it("doesn't retry what encryption refused", async () => {
    const transport = open();
    at(made.sfus, 0).opts.onError?.(new E2eeRefusedError("no"));
    await wait(120_000);
    expect(made.sfus).toHaveLength(1);
    move(0, "failed");
    await wait(8_000);
    expect(made.sfus).toHaveLength(2);
    transport.dispose();
  });

  it("isn't recovered until the rebuild has listed the room", async () => {
    const onRecovered = vi.fn();
    const onError = vi.fn();
    const transport = open({ onRecovered, onError });
    await wait(0);
    at(made.sfus, 0).opts.onError?.(new Error("lost"));
    move(0, "failed");
    let listed = () => {};
    made.start = new Promise<void>((done) => {
      listed = done;
    });
    await wait(8_000);
    move(1, "connected");
    expect(onRecovered).not.toHaveBeenCalled();
    listed();
    await wait(0);
    expect(onRecovered).toHaveBeenCalledTimes(1);
    transport.dispose();
  });

  it("leaves a slow rebuild that is still connecting alone", async () => {
    const transport = open();
    await wait(0);
    move(0, "failed");
    made.start = new Promise<void>(() => {});
    await wait(8_000);
    move(1, "connecting");
    await wait(300_000);
    expect(made.sfus).toHaveLength(2);
    transport.dispose();
  });

  const turn = (credential: string) => [
    { urls: "turn:turn.example:3478", username: "u", credential },
  ];

  it("asks for new relay credentials before a rebuild uses expired ones", async () => {
    const refreshIceServers = vi.fn(async () => ({
      ok: true,
      iceServers: turn("new"),
      expiresAtMs: 9_000_000,
    }));
    const transport = open({
      iceServers: turn("old"),
      iceExpiresAtMs: 1_001_000,
      refreshIceServers,
    });
    await wait(0);
    move(0, "failed");
    await wait(8_000);
    expect(refreshIceServers).toHaveBeenCalledTimes(1);
    expect(at(made.sfus, 1).opts.iceServers).toEqual(turn("new"));
    transport.dispose();
  });

  it("leaves expired credentials out when it can't get new ones", async () => {
    const transport = open({
      iceServers: [{ urls: "stun:stun.example:3478" }, ...turn("old")],
      iceExpiresAtMs: 1_001_000,
      refreshIceServers: () => Promise.reject(new Error("offline")),
    });
    await wait(0);
    move(0, "failed");
    await wait(8_000);
    expect(at(made.sfus, 1).opts.iceServers).toEqual([
      { urls: "stun:stun.example:3478" },
    ]);
    transport.dispose();
  });

  /** A failed connection, waiting for new credentials, and their answer. */
  async function awaitingIce() {
    let answer = (_: IceServerRefreshResult) => {};
    const refreshIceServers = vi.fn(
      () =>
        new Promise<IceServerRefreshResult>((done) => {
          answer = done;
        }),
    );
    const transport = open({
      iceServers: turn("old"),
      iceExpiresAtMs: 1_001_000,
      refreshIceServers,
    });
    await wait(0);
    move(0, "disconnected");
    await wait(8_000);
    return {
      transport,
      refreshIceServers,
      answer: (next: IceServerRefreshResult) => answer(next),
    };
  }

  it("keeps a connection that recovers while credentials are on the way", async () => {
    const r = await awaitingIce();
    move(0, "connected");
    r.answer({ iceServers: turn("new"), expiresAtMs: 9_000_000 });
    await wait(120_000);
    expect(made.sfus).toHaveLength(1);
    r.transport.dispose();
  });

  it("rebuilds without credentials that don't come", async () => {
    const r = await awaitingIce();
    await wait(8_000);
    expect(made.sfus).toHaveLength(2);
    r.transport.dispose();
  });

  it("keeps relay servers when new ones come without any, and asks again", async () => {
    const stun = [{ urls: "stun:stun.example:3478" }];
    const r = await awaitingIce();
    r.answer({ iceServers: stun, expiresAtMs: null });
    await wait(0);
    r.transport.updateIceServers(stun, null);
    move(1, "failed");
    await wait(16_000);
    expect(r.refreshIceServers).toHaveBeenCalledTimes(2);
    r.transport.dispose();
  });

  it("opens nothing when the room closes while credentials are on the way", async () => {
    let answer = (_: null) => {};
    const transport = open({
      iceServers: turn("old"),
      iceExpiresAtMs: 1_001_000,
      refreshIceServers: () =>
        new Promise<null>((done) => {
          answer = done;
        }),
    });
    await wait(0);
    move(0, "failed");
    await wait(8_000);
    transport.dispose();
    answer(null);
    await wait(120_000);
    expect(made.sfus).toHaveLength(1);
  });
});

it("keeps a closed socket's refusals quiet and passes on the rest", () => {
  const onError = vi.fn();
  createLiveTransport(opts({ mode: "sfu", sendLive: () => true, onError }));
  const report = at(made.sfus, 0).opts.onError;
  report?.(new LiveRequestError(LIVE_CLOSED_CODE, "Live media stopped."));
  expect(onError).not.toHaveBeenCalled();
  const refused = new LiveRequestError("live_media_off", "No media server.");
  report?.(refused);
  expect(onError).toHaveBeenCalledWith(refused);
});

describe("the live bus", () => {
  it("hands frames to whoever listens and stops when they leave", () => {
    const heard: unknown[] = [];
    const stop = subscribeRecordLive((msg) => heard.push(msg));
    const frame = {
      type: "LiveTracks" as const,
      participant_id: "p_b",
      tracks: {},
    };
    emitRecordLive(frame);
    stop();
    emitRecordLive(frame);
    expect(heard).toEqual([frame]);
  });
});
