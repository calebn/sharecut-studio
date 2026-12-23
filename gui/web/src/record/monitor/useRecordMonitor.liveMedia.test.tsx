import { act, renderHook } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { at } from "../../test/at";
import type { RecordSnapshot } from "../types";
import type { LiveChannel } from "./liveChannel";
import type { RecordSfuOpts } from "./sfu";
import { useRecordMonitor } from "./useRecordMonitor";

const fixture = vi.hoisted(() => ({
  meshes: 0,
  sfus: [] as RecordSfuOpts[],
  sfuCalls: [] as unknown[][],
  addRemote: vi.fn(),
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
    async start() {
      fixture.sfuCalls.push(["start"]);
    }
    syncPeers(ids: string[]) {
      fixture.sfuCalls.push(["peers", ids]);
    }
    setLocalStream() {}
    setLocalVideo() {}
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
  vi.clearAllMocks();
});

type Props = {
  liveMedia: "mesh" | "sfu";
  sendLive: (payload: Record<string, unknown>) => boolean;
};

function renderMonitor(initialProps: Props) {
  return renderHook(
    ({ liveMedia, sendLive }: Props) =>
      useRecordMonitor({
        enabled: true,
        localId: "me",
        role: "guest",
        snapshot,
        localStream: null,
        muted: false,
        send: vi.fn(),
        liveMedia,
        sendLive,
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

it("switches to browser to browser when the room says so", () => {
  const sendLive = vi.fn(() => true);
  const { rerender, unmount } = renderMonitor({ liveMedia: "sfu", sendLive });
  rerender({ liveMedia: "mesh", sendLive });
  expect(fixture.sfuCalls).toContainEqual(["dispose"]);
  expect(fixture.meshes).toBe(1);
  unmount();
});

it("reopens the media server connection when this person reconnects", () => {
  const sendLive = vi.fn(() => true);
  const me = (gen: number): RecordSnapshot => ({
    ...snapshot,
    participants: [
      ...snapshot.participants,
      {
        participant_id: "me",
        role: "guest",
        display_name: "Me",
        connected: true,
        consented: true,
        muted: false,
        headphones_ack: true,
        connected_wall_ms: gen,
      },
    ],
  });
  const view = renderHook(
    ({
      room,
      liveMedia,
    }: {
      room: RecordSnapshot;
      liveMedia: "mesh" | "sfu";
    }) =>
      useRecordMonitor({
        enabled: true,
        localId: "me",
        role: "guest",
        snapshot: room,
        localStream: null,
        muted: false,
        send: vi.fn(),
        liveMedia,
        sendLive,
      }),
    { initialProps: { room: me(1), liveMedia: "sfu" as "mesh" | "sfu" } },
  );
  expect(fixture.sfus).toHaveLength(1);
  view.rerender({ room: me(1), liveMedia: "sfu" });
  expect(fixture.sfus).toHaveLength(1);
  view.rerender({ room: me(2), liveMedia: "sfu" });
  expect(fixture.sfus).toHaveLength(2);
  // The mesh follows reconnects itself, so it stays open.
  view.rerender({ room: me(2), liveMedia: "mesh" });
  view.rerender({ room: me(3), liveMedia: "mesh" });
  expect(fixture.meshes).toBe(1);
  view.unmount();
});
