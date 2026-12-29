import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { at } from "../../test/at";
import { E2eeRefusedError } from "../e2ee/refused";
import type { RecordSnapshot } from "../types";
import type { CantHearReason } from "./e2eeBus";
import type { LiveChannel } from "./liveChannel";
import type { LiveE2eeSetup, SendE2ee } from "./liveKeys";
import { setLiveVideoWants } from "./liveVideoBridge";
import type { RecordSfuOpts } from "./sfu";
import { CANT_HEAR_LAPSE_MS, useRecordMonitor } from "./useRecordMonitor";

const fixture = vi.hoisted(() => ({
  meshes: 0,
  sfus: [] as RecordSfuOpts[],
  sfuCalls: [] as unknown[][],
  addRemote: vi.fn(),
  keys: [] as {
    setup: LiveE2eeSetup;
    send: SendE2ee;
    onError: (err: unknown) => void;
    onLinkKeys?: (id: string, ok: boolean) => void;
    onCantHear?: (id: string, reason: CantHearReason) => void;
  }[],
  hellos: vi.fn(),
  link: "idle",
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

vi.mock("../e2ee/liveE2ee", () => ({
  LiveE2ee: class {
    dispose() {}
  },
}));
vi.mock("./liveKeys", () => ({
  startLiveKeys: (deps: (typeof fixture.keys)[number]) => {
    fixture.keys.push(deps);
    return { syncPeers() {}, hello: fixture.hellos, stop() {} };
  },
}));

vi.mock("./mesh", () => ({
  RecordMesh: class {
    constructor() {
      fixture.meshes += 1;
    }
    dispose() {}
    syncPeers() {}
    setLocalStream() {}
    setLocalVideo() {}
    setSendEnabled() {}
    async handleSignal() {}
  },
}));
vi.mock("./sfu", () => ({
  RecordSfu: class {
    constructor(opts: RecordSfuOpts) {
      fixture.sfus.push(opts);
    }
    get link() {
      return fixture.link;
    }
    async start() {
      fixture.sfuCalls.push(["start"]);
    }
    syncPeers(ids: string[]) {
      fixture.sfuCalls.push(["peers", ids]);
    }
    setLocalStream() {}
    setLocalVideo() {}
    setVideoWants(wants: ReadonlyMap<string, string> | null) {
      fixture.sfuCalls.push(["wants", wants && Object.fromEntries(wants)]);
    }
    setSendEnabled(on: boolean) {
      fixture.sfuCalls.push(["send", on]);
    }
    handleLiveTracks() {}
    dispose() {
      fixture.sfuCalls.push(["dispose"]);
    }
  },
}));
vi.mock("../../audio/mixMinus", () => ({
  MIX_MINUS_RAMP_S: 0,
  MixMinusGraph: class {
    setRemoteMuted() {}
    disconnectLocal() {}
    addRemote = fixture.addRemote;
    removeRemote() {}
    dispose() {}
  },
}));
vi.mock("../../utils/audio", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../utils/audio")>()),
  audioContextCtor: () =>
    class {
      async resume() {}
      async close() {}
      createMediaStreamSource() {
        return { disconnect() {}, connect() {} };
      }
      createAnalyser() {
        return { fftSize: 0, connect() {}, disconnect() {} };
      }
    },
}));

const snapshot: RecordSnapshot = {
  session_id: "room",
  state: "lobby",
  take_index: 0,
  caps: { recorded: 4, producers: 2 },
  participants: [
    {
      participant_id: "peer",
      role: "guest",
      display_name: "Ava",
      connected: true,
      consented: true,
      muted: false,
      headphones_ack: true,
    },
  ],
};

beforeEach(() => {
  fixture.meshes = 0;
  fixture.sfus.length = 0;
  fixture.sfuCalls.length = 0;
  fixture.keys.length = 0;
  meshE2ee.on = undefined;
  vi.clearAllMocks();
});

afterEach(() => {
  vi.useRealTimers();
});

type Props = {
  liveMedia: "mesh" | "sfu";
  sendLive: (payload: Record<string, unknown>) => boolean;
  e2ee?: LiveE2eeSetup | null;
  sendE2ee?: SendE2ee;
  e2eeRequired?: boolean;
  room?: RecordSnapshot;
  relinks?: number;
};

function renderMonitor(initialProps: Props) {
  return renderHook(
    ({
      liveMedia,
      sendLive,
      e2ee,
      sendE2ee,
      e2eeRequired,
      room,
      relinks,
    }: Props) =>
      useRecordMonitor({
        enabled: true,
        localId: "me",
        role: "guest",
        snapshot: room ?? snapshot,
        localStream: null,
        muted: false,
        send: vi.fn(),
        liveMedia,
        sendLive,
        e2ee,
        sendE2ee,
        e2eeRequired,
        relinks,
      }),
    { initialProps },
  );
}

it("opens the room through the media server when the room has one", () => {
  const first = vi.fn(() => true);
  const second = vi.fn(() => true);
  const { rerender, result, unmount } = renderMonitor({
    liveMedia: "sfu",
    sendLive: first,
  });
  expect(fixture.meshes).toBe(0);
  expect(fixture.sfus).toHaveLength(1);
  expect(fixture.sfuCalls).toContainEqual(["start"]);
  expect(fixture.sfuCalls).toContainEqual(["peers", ["peer"]]);
  expect(fixture.sfuCalls).toContainEqual(["send", true]);
  expect(fixture.sfuCalls).toContainEqual(["wants", null]);

  // What the camera tiles show reaches the media server connection.
  act(() => setLiveVideoWants(new Map([["peer", "small"]])));
  expect(fixture.sfuCalls.at(-1)).toEqual(["wants", { peer: "small" }]);
  act(() => setLiveVideoWants(null));

  // Requests go out on the sender the latest render committed.
  rerender({ liveMedia: "sfu", sendLive: second });
  expect(fixture.sfus).toHaveLength(1);
  const channel = at(fixture.sfus, 0).channel as Pick<LiveChannel, "request">;
  void channel.request("list").catch(() => undefined);
  expect(first).not.toHaveBeenCalled();
  expect(second).toHaveBeenCalledWith(expect.objectContaining({ op: "list" }));

  // Someone's audio from the media server joins the room's mix.
  const stream = {} as MediaStream;
  act(() => at(fixture.sfus, 0).onRemoteTrack("peer", stream));
  expect(fixture.addRemote).toHaveBeenCalledWith("peer", expect.anything());
  expect(result.current.remoteCount).toBe(1);
  unmount();
  expect(fixture.sfuCalls.at(-1)).toEqual(["dispose"]);
});

it("drops a rebuild's failure once the rebuilt connection works (#6557)", async () => {
  vi.useFakeTimers();
  const { result, unmount } = renderMonitor({
    liveMedia: "sfu",
    sendLive: () => true,
  });
  fixture.link = "failed";
  act(() => at(fixture.sfus, 0).onStateChange?.());
  await act(() => vi.advanceTimersByTimeAsync(16_000));
  act(() => at(fixture.sfus, 1).onError?.(new Error("no answer")));
  expect(result.current.error).toBe("no answer");
  await act(() => vi.advanceTimersByTimeAsync(24_000));
  fixture.link = "connected";
  act(() => at(fixture.sfus, 2).onStateChange?.());
  expect(result.current.error).toBeNull();
  unmount();
  fixture.link = "idle";
  vi.useRealTimers();
});

it("keeps another error up when the media connection recovers (#6557)", async () => {
  vi.useFakeTimers();
  const { result, unmount } = renderMonitor({
    liveMedia: "sfu",
    sendLive: () => true,
    e2ee: personSetup("A"),
    sendE2ee: () => true,
  });
  act(() => at(fixture.sfus, 0).onError?.(new Error("media down")));
  fixture.link = "failed";
  act(() => at(fixture.sfus, 0).onStateChange?.());
  await act(() => vi.advanceTimersByTimeAsync(16_000));
  act(() => at(fixture.keys, 0).onError(new Error("no key")));
  fixture.link = "connected";
  await act(async () => at(fixture.sfus, 1).onStateChange?.());
  expect(result.current.error).toBe("no key");
  unmount();
  fixture.link = "idle";
  vi.useRealTimers();
});

it("switches to browser to browser when the room says so", () => {
  const sendLive = vi.fn(() => true);
  const { rerender, unmount } = renderMonitor({ liveMedia: "sfu", sendLive });
  rerender({ liveMedia: "mesh", sendLive });
  expect(fixture.sfuCalls).toContainEqual(["dispose"]);
  expect(fixture.meshes).toBe(1);
  unmount();
});

const personSetup = (hostFingerprint: string): LiveE2eeSetup => ({
  role: "person",
  roomId: "room",
  hostFingerprint,
  linkSecret: new Uint8Array(32).fill(1),
});

it("encrypts through the media server with the setup it was given (#6557)", () => {
  const sendLive = vi.fn(() => true);
  const first = vi.fn(() => true);
  const second = vi.fn(() => true);
  const { rerender, unmount } = renderMonitor({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee: first,
  });
  expect(at(fixture.sfus, 0).e2ee).toBeDefined();
  expect(at(fixture.keys, 0).setup).toEqual(personSetup("A"));

  // Key messages go out on the sender the latest render committed.
  rerender({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee: second,
  });
  expect(fixture.sfus).toHaveLength(1);
  at(fixture.keys, 0).send({ kind: "hello" });
  expect(first).not.toHaveBeenCalled();
  expect(second).toHaveBeenCalledWith({ kind: "hello" });

  // Other keys start the room again with them.
  rerender({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("B"),
    sendE2ee: second,
  });
  expect(fixture.sfus).toHaveLength(2);
  expect(at(fixture.keys, 1).setup).toEqual(personSetup("B"));
  unmount();
});

it("tells who can't hear the room because their link is out of date, while it runs (#6557)", () => {
  const sendLive = vi.fn(() => true);
  const { rerender, result, unmount } = renderMonitor({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
  });
  const linkKeys = at(fixture.keys, 0).onLinkKeys;
  expect(result.current.staleLinks).toEqual([]);
  act(() => linkKeys?.("peer", false));
  expect(result.current.staleLinks).toEqual(["peer"]);
  // A new link that checks out takes the mark off.
  act(() => linkKeys?.("peer", true));
  expect(result.current.staleLinks).toEqual([]);
  act(() => linkKeys?.("peer", false));
  // The room started again: the old one's word is no news, and the mark goes.
  rerender({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("B"),
    sendE2ee: vi.fn(() => true),
  });
  expect(result.current.staleLinks).toEqual([]);
  act(() => linkKeys?.("peer", false));
  expect(result.current.staleLinks).toEqual([]);
  unmount();
});

it("forgets an out-of-date link once that person leaves the room (#6557)", () => {
  const props = {
    liveMedia: "sfu" as const,
    sendLive: vi.fn(() => true),
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
  };
  const { rerender, result, unmount } = renderMonitor(props);
  act(() => at(fixture.keys, 0).onLinkKeys?.("peer", false));
  expect(result.current.staleLinks).toEqual(["peer"]);
  const gone = {
    ...snapshot,
    participants: snapshot.participants.map((person) => ({
      ...person,
      connected: false,
    })),
  };
  rerender({ ...props, room: gone });
  expect(result.current.staleLinks).toEqual([]);
  unmount();
});

it("keeps encryption and asks for the key again when it replaces the media connection", () => {
  const sendLive = vi.fn(() => true);
  const first = vi.fn(() => true);
  const second = vi.fn(() => true);
  const props = {
    liveMedia: "sfu" as const,
    sendLive,
    e2ee: personSetup("A"),
  };
  const { rerender, unmount } = renderMonitor({ ...props, sendE2ee: first });

  rerender({
    ...props,
    e2ee: personSetup("A"),
    sendE2ee: second,
    relinks: 1,
  });

  expect(fixture.sfus).toHaveLength(2);
  expect(at(fixture.sfus, 1).e2ee).toBe(at(fixture.sfus, 0).e2ee);
  expect(at(fixture.sfus, 1).e2ee).toBeDefined();
  expect(fixture.keys).toHaveLength(1);
  expect(fixture.hellos).toHaveBeenCalledTimes(1);
  at(fixture.keys, 0).send({ kind: "hello" });
  expect(first).not.toHaveBeenCalled();
  expect(second).toHaveBeenCalledWith({ kind: "hello" });
  unmount();
});

it("never encrypts browser to browser while that is off, or without a setup", () => {
  meshE2ee.on = false;
  const sendLive = vi.fn(() => true);
  const sendE2ee = vi.fn(() => true);
  const { unmount } = renderMonitor({
    liveMedia: "mesh",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee,
  });
  expect(fixture.meshes).toBe(1);
  expect(fixture.keys).toHaveLength(0);
  unmount();
  const plain = renderMonitor({
    liveMedia: "sfu",
    sendLive,
    e2ee: null,
    sendE2ee,
  });
  expect(at(fixture.sfus, 0).e2ee).toBeUndefined();
  expect(fixture.keys).toHaveLength(0);
  plain.unmount();
});

it("never opens an encrypted room through the media server without its setup", () => {
  const sendLive = vi.fn(() => true);
  const sendE2ee = vi.fn(() => true);
  const { rerender, unmount } = renderMonitor({
    liveMedia: "sfu",
    sendLive,
    e2ee: null,
    sendE2ee,
    e2eeRequired: true,
  });
  expect(fixture.sfus).toHaveLength(0);
  expect(fixture.meshes).toBe(0);
  // A setup with no way to send its key messages opens nothing either.
  rerender({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee: undefined,
    e2eeRequired: true,
  });
  expect(fixture.sfus).toHaveLength(0);
  expect(fixture.meshes).toBe(0);
  // Through the media server again, now with the setup: encrypted.
  rerender({
    liveMedia: "sfu",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee,
    e2eeRequired: true,
  });
  expect(fixture.sfus).toHaveLength(1);
  expect(at(fixture.sfus, 0).e2ee).toBeDefined();
  unmount();
});

it("encrypts browser to browser too while that is on (#6557)", () => {
  meshE2ee.on = true;
  const sendLive = vi.fn(() => true);
  const sendE2ee = vi.fn(() => true);
  const { rerender, unmount } = renderMonitor({
    liveMedia: "mesh",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee,
    e2eeRequired: true,
  });
  expect(fixture.meshes).toBe(1);
  expect(fixture.keys).toHaveLength(1);
  expect(at(fixture.keys, 0).setup).toEqual(personSetup("A"));
  // Key messages go out on the sender the latest render committed.
  const later = vi.fn(() => true);
  rerender({
    liveMedia: "mesh",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee: later,
    e2eeRequired: true,
  });
  at(fixture.keys, 0).send({ kind: "hello" });
  expect(later).toHaveBeenCalledWith({ kind: "hello" });
  expect(sendE2ee).not.toHaveBeenCalled();
  unmount();
});

it("never opens an encrypted browser-to-browser room without its setup (#6557)", () => {
  meshE2ee.on = true;
  const sendLive = vi.fn(() => true);
  const sendE2ee = vi.fn(() => true);
  const { rerender, unmount } = renderMonitor({
    liveMedia: "mesh",
    sendLive,
    e2ee: null,
    sendE2ee,
    e2eeRequired: true,
  });
  expect(fixture.meshes).toBe(0);
  // Without a way to send its key messages, nothing either.
  rerender({
    liveMedia: "mesh",
    sendLive,
    e2ee: personSetup("A"),
    sendE2ee: undefined,
    e2eeRequired: true,
  });
  expect(fixture.meshes).toBe(0);
  unmount();
});

it("opens nothing in a browser-to-browser room meant to be encrypted while that is off (#6557)", () => {
  // It could only go plain; nothing asks for this today, but nothing sends plain media if it did.
  meshE2ee.on = false;
  const { unmount } = renderMonitor({
    liveMedia: "mesh",
    sendLive: vi.fn(() => true),
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
    e2eeRequired: true,
  });
  expect(fixture.meshes).toBe(0);
  expect(fixture.keys).toHaveLength(0);
  unmount();
});

it("treats a media server room with no way to reach the server as browser to browser (#6557)", () => {
  meshE2ee.on = false;
  const { unmount } = renderHook(() =>
    useRecordMonitor({
      enabled: true,
      localId: "me",
      role: "guest",
      snapshot,
      localStream: null,
      muted: false,
      send: vi.fn(),
      liveMedia: "sfu",
      e2ee: personSetup("A"),
      sendE2ee: vi.fn(() => true),
      e2eeRequired: true,
    }),
  );
  // It would fall back to a plain mesh, so it opens nothing.
  expect(fixture.meshes).toBe(0);
  expect(fixture.sfus).toHaveLength(0);
  unmount();
});

it("tells who says their page can't hear the room, and why, until it can or they leave (#6557)", () => {
  const props = {
    liveMedia: "sfu" as const,
    sendLive: vi.fn(() => true),
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
  };
  const { rerender, result, unmount } = renderMonitor(props);
  const keys = at(fixture.keys, 0);
  expect(result.current.cantHear).toEqual({});
  act(() => keys.onCantHear?.("peer", "unsupported"));
  expect(result.current.cantHear).toEqual({ peer: "unsupported" });
  // A link without keys is a stale link no more, and the other way round.
  act(() => keys.onLinkKeys?.("peer", false));
  expect(result.current.cantHear).toEqual({});
  expect(result.current.staleLinks).toEqual(["peer"]);
  act(() => keys.onCantHear?.("peer", "no-link-keys"));
  expect(result.current.cantHear).toEqual({ peer: "no-link-keys" });
  expect(result.current.staleLinks).toEqual([]);
  // A hello that checks out clears it.
  act(() => keys.onLinkKeys?.("peer", true));
  expect(result.current.cantHear).toEqual({});
  // So does leaving the room.
  act(() => keys.onCantHear?.("peer", "unsupported"));
  const gone = {
    ...snapshot,
    participants: snapshot.participants.map((person) => ({
      ...person,
      connected: false,
    })),
  };
  rerender({ ...props, room: gone });
  expect(result.current.cantHear).toEqual({});
  unmount();
});

it("forgets who can't hear when the room starts again (#6557)", () => {
  const props = {
    liveMedia: "sfu" as const,
    sendLive: vi.fn(() => true),
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
  };
  const { rerender, result, unmount } = renderMonitor(props);
  const first = at(fixture.keys, 0);
  act(() => first.onCantHear?.("peer", "unsupported"));
  expect(result.current.cantHear).toEqual({ peer: "unsupported" });
  rerender({ ...props, e2ee: personSetup("B") });
  expect(result.current.cantHear).toEqual({});
  // The old room's word is no news.
  act(() => first.onCantHear?.("peer", "unsupported"));
  expect(result.current.cantHear).toEqual({});
  unmount();
});

it("says when this browser refuses to encrypt a track, until the room starts again (#6557)", () => {
  const props = {
    liveMedia: "sfu" as const,
    sendLive: vi.fn(() => true),
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
  };
  const { rerender, result, unmount } = renderMonitor(props);
  const sfu = at(fixture.sfus, 0);
  expect(result.current.refused).toBe(false);
  // Any other failure is no refusal.
  act(() => sfu.onError?.(new Error("the media server sent no answer")));
  expect(result.current.refused).toBe(false);
  act(() =>
    sfu.onError?.(
      new E2eeRefusedError("encryption could not be put on the track"),
    ),
  );
  expect(result.current.refused).toBe(true);
  expect(result.current.error).toBe("encryption could not be put on the track");
  // A new start has new senders and receivers, which may take it.
  rerender({ ...props, e2ee: personSetup("B") });
  expect(result.current.refused).toBe(false);
  // The old connection's word is no news.
  act(() => sfu.onError?.(new E2eeRefusedError("late")));
  expect(result.current.refused).toBe(false);
  unmount();
});

it("keeps a refused browser's mark through its hellos, until it stops saying so, leaves or the room starts again (#6557)", () => {
  vi.useFakeTimers();
  const props = {
    liveMedia: "sfu" as const,
    sendLive: vi.fn(() => true),
    e2ee: personSetup("A"),
    sendE2ee: vi.fn(() => true),
  };
  const { rerender, result, unmount } = renderMonitor(props);
  const keys = at(fixture.keys, 0);
  act(() => keys.onCantHear?.("peer", "encrypt-failed"));
  expect(result.current.cantHear).toEqual({ peer: "encrypt-failed" });
  // That page still says hello: its keys are fine, its browser isn't.
  act(() => keys.onLinkKeys?.("peer", true));
  expect(result.current.cantHear).toEqual({ peer: "encrypt-failed" });
  // Said again in time, it stays.
  act(() => {
    vi.advanceTimersByTime(CANT_HEAR_LAPSE_MS - 1);
  });
  act(() => keys.onCantHear?.("peer", "encrypt-failed"));
  act(() => {
    vi.advanceTimersByTime(CANT_HEAR_LAPSE_MS - 1);
  });
  expect(result.current.cantHear).toEqual({ peer: "encrypt-failed" });
  // Not said again: it lapses.
  act(() => {
    vi.advanceTimersByTime(1);
  });
  expect(result.current.cantHear).toEqual({});
  // A reason known before joining never lapses; a hello clears it.
  act(() => keys.onCantHear?.("peer", "unsupported"));
  act(() => {
    vi.advanceTimersByTime(CANT_HEAR_LAPSE_MS * 2);
  });
  expect(result.current.cantHear).toEqual({ peer: "unsupported" });
  act(() => keys.onCantHear?.("peer", "encrypt-failed"));
  // Leaving clears it at once.
  const gone = {
    ...snapshot,
    participants: snapshot.participants.map((person) => ({
      ...person,
      connected: false,
    })),
  };
  rerender({ ...props, room: gone });
  expect(result.current.cantHear).toEqual({});
  rerender({ ...props, room: snapshot });
  act(() => keys.onCantHear?.("peer", "encrypt-failed"));
  expect(result.current.cantHear).toEqual({ peer: "encrypt-failed" });
  // So does the room starting again.
  rerender({ ...props, e2ee: personSetup("B") });
  expect(result.current.cantHear).toEqual({});
  act(() => {
    vi.advanceTimersByTime(CANT_HEAR_LAPSE_MS * 2);
  });
  expect(result.current.cantHear).toEqual({});
  unmount();
});
