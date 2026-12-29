import { afterEach, describe, expect, it, vi } from "vitest";
import { at, first } from "../../test/at";
import { directVideoKeys } from "../e2ee/directVideoKeys";
import { emitRecordLive, subscribeRecordLive } from "./liveBus";
import {
  LIVE_CLOSED_CODE,
  type LiveChannel,
  type LiveReply,
  LiveRequestError,
} from "./liveChannel";
import { HELLO_RETRY_MS, startLiveKeys } from "./liveKeys";
import { createLiveTransport, type LiveTransportOpts } from "./liveTransport";
import type { RecordMeshOpts } from "./mesh";
import type { RecordSfuOpts } from "./sfu";
import { emitRecordSignal, type RecordSignal } from "./signalBus";

const made = vi.hoisted(() => ({
  meshes: [] as Array<{ opts: RecordMeshOpts; calls: unknown[][] }>,
  sfus: [] as Array<{
    opts: RecordSfuOpts;
    calls: unknown[][];
    sfu: object;
  }>,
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
      return Promise.resolve();
    }
    handleLiveTracks(event: unknown) {
      this.calls.push(["tracks", event]);
    }
    syncPeers(ids: unknown) {
      this.calls.push(["peers", ids]);
    }
    setLocalStream() {}
    setLocalVideo() {}
    setVideoWants(wants: unknown) {
      this.calls.push(["wants", wants]);
    }
    setSendEnabled() {}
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
    (first.sfu as { link: string }).link = "failed";
    first.opts.onStateChange?.();
    await vi.advanceTimersByTimeAsync(16_000);
    expect(at(made.sfus, 1).opts.e2ee).toBe(first.opts.e2ee);
    await vi.waitFor(() => expect(sendE2ee).toHaveBeenCalled());
    transport.dispose();
    vi.useRealTimers();
  });

  it("keeps the cameras this screen takes when it replaces the media connection", () => {
    const transport = createLiveTransport(
      opts({ mode: "sfu", sendLive: () => true }),
    );
    transport.start();
    const wants = new Map([["p_b", "off" as const]]);
    transport.setVideoWants(wants);
    expect(transport.relink()).toBe(true);
    expect(at(made.sfus, 1).calls).toEqual([["wants", wants], ["start"]]);
    transport.dispose();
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
