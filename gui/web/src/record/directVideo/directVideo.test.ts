import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeNetwork, signalFrom } from "../../test/directVideo";
import { ApiError } from "../../utils/apiError";
import { DirectVideoKeys } from "../e2ee/directVideoKeys";
import { DIRECT_CHANNEL_MAX_CHUNK_BYTES } from "../keeper/directChannelSend";
import { emitRecordSignal, type SignalPayload } from "../monitor/signalBus";
import { VideoHeldError, VideoPartRefusedError } from "../upload/videoHttp";
import { QUIET_MS, type VideoArrival } from "./arrivals";
import {
  CONNECT_MS,
  DirectVideoSender,
  IDLE_MS,
  KEY_WAIT_MS,
} from "./guestSender";
import { DISK_FULL_MS, DirectVideoReceiver } from "./hostReceiver";
import { PING_MS } from "./link";

const MIB = 1024 * 1024;
const ICE: RTCIceServer[] = [
  { urls: ["stun:stun.example:3478", "turn:turn.example:3478"] },
  { urls: "turns:turn.example:443", username: "u", credential: "c" },
];

const roomKey = (fill: number) => new Uint8Array(32).fill(fill);
const video = (bytes: number, seed = 1) =>
  Uint8Array.from({ length: bytes }, (_, i) => (i * 31 + seed) % 251);
const NO_DIRECT = new VideoHeldError("no_direct");
const never = () => new AbortController().signal;

type Stored = { ticket: string; bytes: Uint8Array };

function makeRoom() {
  const net = new FakeNetwork();
  const guestKeys = new DirectVideoKeys();
  const hostKeys = new DirectVideoKeys();
  const stored: Stored[] = [];
  const signals: SignalPayload[] = [];
  let shown: readonly VideoArrival[] = [];
  const store = vi.fn(async (ticket: string, bytes: Uint8Array) => {
    stored.push({ ticket, bytes });
  });
  const host = new DirectVideoReceiver({
    keys: hostKeys,
    store: (ticket, bytes) => store(ticket, bytes),
    iceServers: () => ICE,
    createPeer: net.create,
    send: (payload) => {
      signals.push(payload);
      emitRecordSignal(signalFrom("p_host", payload));
      return true;
    },
    onArrivals: (arrivals) => {
      shown = arrivals;
    },
  });
  host.syncGuests(["g1", "g2"]);
  hostKeys.subscribe(() => host.keysChanged());
  const options = { hostThere: true, socketUp: true };
  const senders: DirectVideoSender[] = [];
  const guest = (id: string) => {
    const sender = new DirectVideoSender({
      keys: guestKeys,
      localId: () => id,
      iceServers: () => ICE,
      createPeer: net.create,
      send: (payload) => {
        signals.push(payload);
        if (options.hostThere) host.handleSignal(signalFrom(id, payload));
        return options.socketUp;
      },
    });
    senders.push(sender);
    return sender;
  };
  const useKey = async (epoch: number) => {
    for (const keys of [guestKeys, hostKeys]) {
      await keys.addRoomKey(epoch, roomKey(epoch));
      await keys.setSendEpoch(epoch);
    }
  };
  return {
    net,
    host,
    hostKeys,
    guestKeys,
    store,
    stored,
    signals,
    options,
    guest,
    useKey,
    arrivals: () => shown,
    close: () => {
      for (const sender of senders) sender.close();
      host.close();
    },
  };
}

let room: ReturnType<typeof makeRoom>;

beforeEach(() => {
  room = makeRoom();
});

afterEach(() => {
  room.close();
  vi.useRealTimers();
});

const send = (
  sender: DirectVideoSender,
  bytes: Uint8Array,
  ticket = "ticket-1",
  signal = never(),
) => sender.sendPart(ticket, bytes, 180_000, signal);

/** The two ends of the newest connection: the guest's page, then the host's. */
const channels = () => {
  const [guest, host] = room.net.peers.slice(-2);
  if (!guest?.channel || !host?.channel) throw new Error("not connected");
  return { guest: guest.channel, host: host.channel };
};

describe("a guest's page and the host's page, joined", () => {
  it("brings a part over whole, on STUN servers alone, over one connection", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    const first = video(3 * MIB + 5);
    await send(ann, first, "ticket-1");
    await send(ann, video(10, 9), "ticket-2");

    expect(room.stored.map((part) => part.ticket)).toEqual([
      "ticket-1",
      "ticket-2",
    ]);
    expect(room.stored[0]?.bytes).toEqual(first);
    expect(room.net.peers).toHaveLength(2);
    for (const peer of room.net.peers) {
      expect(peer.config).toEqual({
        iceServers: [{ urls: ["stun:stun.example:3478"] }],
      });
      await vi.waitFor(() => expect(peer.candidates).toHaveLength(1));
    }
    expect(room.signals.map((signal) => signal.purpose)).toEqual(
      room.signals.map(() => "video"),
    );
    expect(room.arrivals()).toEqual([
      {
        participantId: "g1",
        bytes: first.byteLength + 10,
        state: "arriving",
        diskFull: false,
        again: false,
      },
    ]);
  });

  it("sends only sealed bytes, in frames of at most 64 KiB", async () => {
    await room.useKey(1);
    const plain = new Uint8Array(200_000);
    await send(room.guest("g1"), plain);
    const { guest } = channels();
    const binary = guest.sent.filter((data) => data instanceof ArrayBuffer);
    expect(guest.binaryBytes()).toBe(plain.byteLength + 16);
    for (const frame of binary) {
      expect(frame.byteLength).toBeLessThanOrEqual(
        DIRECT_CHANNEL_MAX_CHUNK_BYTES,
      );
      expect(new Uint8Array(frame).every((byte) => byte === 0)).toBe(false);
    }
  });

  it("takes parts from two guests at the same time", async () => {
    await room.useKey(1);
    const parts = [video(2 * MIB, 3), video(2 * MIB, 4)] as const;
    await Promise.all([
      send(room.guest("g1"), parts[0], "ann"),
      send(room.guest("g2"), parts[1], "bob"),
    ]);
    const byTicket = new Map(room.stored.map((p) => [p.ticket, p.bytes]));
    expect(byTicket.get("ann")).toEqual(parts[0]);
    expect(byTicket.get("bob")).toEqual(parts[1]);
    expect(new Set(room.arrivals().map((a) => a.participantId))).toEqual(
      new Set(["g1", "g2"]),
    );
  });

  it("follows a new room key, and still opens a part whose key was dropped on its way", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    channels().guest.beforeSend = (data) => {
      if (typeof data !== "string") void room.hostKeys.dropEpoch(1);
    };
    await send(ann, video(MIB), "under-1");
    channels().guest.beforeSend = () => undefined;

    await expect(send(ann, video(10), "gone")).rejects.toThrow("room key");
    await room.useKey(2);
    await send(ann, video(10), "under-2");
    expect(room.stored.map((part) => part.ticket)).toEqual([
      "ticket-1",
      "under-1",
      "under-2",
    ]);
    expect(
      channels()
        .guest.frames()
        .filter((frame) => frame.t === "part")
        .map((frame) => frame.epoch),
    ).toEqual([1, 1, 1, 2]);
  });

  it("refuses a part it can't open, and stores nothing", async () => {
    await room.guestKeys.addRoomKey(1, roomKey(1));
    await room.guestKeys.setSendEpoch(1);
    await room.hostKeys.addRoomKey(1, roomKey(7));
    await expect(send(room.guest("g1"), video(10))).rejects.toBeInstanceOf(
      VideoPartRefusedError,
    );
    expect(room.store).not.toHaveBeenCalled();
  });

  it.each([
    ["take_discarded", 409, "take_discarded", 409],
    ["video_upload_gone", 409, "video_upload_gone", 409],
    ["video_store_error", 503, "video_store_error", 503],
    [null, 401, "video_store_error", 503],
  ])("passes on the host server's %s", async (code, status, seen, as) => {
    await room.useKey(1);
    room.store.mockRejectedValue(
      new ApiError("no", code, status, null, null, 15),
    );
    await expect(send(room.guest("g1"), video(10))).rejects.toMatchObject({
      name: "ApiError",
      code: seen,
      status: as,
      retryAfterSec: 15,
    });
  });

  it("asks for a new ticket when the host's server refuses one", async () => {
    await room.useKey(1);
    room.store.mockRejectedValue(
      new ApiError("no", "video_ticket_invalid", 400),
    );
    await expect(send(room.guest("g1"), video(10))).rejects.toBeInstanceOf(
      VideoPartRefusedError,
    );
  });

  it("fails the part when the connection drops mid part, and sends it again over a new one", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest } = channels();
    guest.beforeSend = () => {
      if (guest.binaryBytes() > MIB) guest.close();
    };
    await expect(send(ann, video(3 * MIB), "again")).rejects.toThrow("dropped");
    expect(ann.waitsFor()).toBeNull();
    await send(ann, video(3 * MIB), "again");
    expect(room.stored.map((part) => part.ticket)).toEqual([
      "ticket-1",
      "again",
    ]);
    expect(room.net.peers).toHaveLength(4);
  });

  it("leaves a part for audio and starts the next one on the same connection", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest } = channels();
    const audioFirst = new AbortController();
    guest.beforeSend = () => {
      if (guest.binaryBytes() > MIB) audioFirst.abort(new Error("audio"));
    };
    await expect(
      send(ann, video(3 * MIB), "left", audioFirst.signal),
    ).rejects.toThrow("audio");
    guest.beforeSend = () => undefined;
    await send(ann, video(MIB), "next");
    expect(room.stored.map((part) => part.ticket)).toEqual([
      "ticket-1",
      "next",
    ]);
    expect(room.net.peers).toHaveLength(2);
  });

  it("sends nothing over a relayed pair", async () => {
    await room.useKey(1);
    room.net.route = { local: "host", remote: "relay" };
    const ann = room.guest("g1");
    await expect(send(ann, video(MIB))).rejects.toEqual(NO_DIRECT);
    expect(room.net.peers[0]?.channel?.binaryBytes()).toBe(0);
    expect(room.store).not.toHaveBeenCalled();
    expect(ann.waitsFor()).toBe("no_direct");

    room.net.route = { local: "host", remote: "srflx" };
    await send(ann, video(MIB));
    expect(ann.waitsFor()).toBeNull();
  });

  it("stops within a couple of MiB when the pair moves onto a relay", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest } = channels();
    guest.beforeSend = () => {
      if (guest.binaryBytes() > MIB) {
        room.net.route = { local: "relay", remote: "host" };
      }
    };
    await expect(send(ann, video(8 * MIB), "moved")).rejects.toEqual(NO_DIRECT);
    expect(guest.binaryBytes()).toBeLessThan(3 * MIB);
    expect(room.stored).toHaveLength(1);
  });

  it("keeps the host from storing a part that ended on a relay", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest } = channels();
    guest.beforeSend = (data) => {
      if (typeof data !== "string") {
        room.net.route = { local: "relay", remote: "host" };
      }
    };
    await expect(send(ann, video(1000), "ended")).rejects.toEqual(NO_DIRECT);
    expect(room.stored).toHaveLength(1);
  });

  it("closes the connection of a guest who sends more than they said", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest, host } = channels();
    guest.send(
      JSON.stringify({
        t: "part",
        id: 9,
        ticket: "t",
        bytes: 20,
        epoch: 1,
        iv: btoa("123456789012"),
      }),
    );
    guest.send(new Uint8Array(21));
    await vi.waitFor(() => expect(host.readyState).toBe("closed"));
    expect(room.stored).toHaveLength(1);
  });

  it("ignores frames it doesn't know", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest, host } = channels();
    guest.send("not json");
    guest.send(JSON.stringify({ t: "later" }));
    guest.send(JSON.stringify({ t: "part", id: 1, bytes: 10 ** 12 }));
    host.send(JSON.stringify({ t: "stored", id: 77 }));
    await send(ann, video(10), "after");
    expect(room.stored).toHaveLength(2);
  });

  it("answers only the room's recorded guests, and lets go of one who was removed", async () => {
    await room.useKey(1);
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { host } = channels();
    room.host.syncGuests(["g2"]);
    expect(host.readyState).toBe("closed");
    expect(room.arrivals()).toEqual([]);
    room.host.handleSignal(
      signalFrom("p_9", {
        to: "p_host",
        purpose: "video",
        connection_id: "c9",
        description: { type: "offer", sdp: "peer 0" },
      }),
    );
    expect(room.net.peers).toHaveLength(2);
  });
});

describe("waiting", () => {
  const failsWith = (work: Promise<void>) =>
    work.then(
      () => null,
      (error: unknown) => error,
    );

  beforeEach(async () => {
    await room.useKey(1);
    vi.useFakeTimers();
  });

  it("holds when the two computers can't connect", async () => {
    room.net.connects = false;
    const ann = room.guest("g1");
    const failure = failsWith(send(ann, video(10)));
    await vi.advanceTimersByTimeAsync(CONNECT_MS);
    expect(await failure).toEqual(NO_DIRECT);
    expect(ann.waitsFor()).toBe("no_direct");
  });

  it("holds when the host's page never answers, as one without WebRTC", async () => {
    room.options.hostThere = false;
    const ann = room.guest("g1");
    const failure = failsWith(send(ann, video(10)));
    await vi.advanceTimersByTimeAsync(CONNECT_MS);
    expect(await failure).toEqual(new VideoHeldError("no_bucket"));
    expect(ann.waitsFor()).toBe("no_bucket");
  });

  it("offers again at once when the host's page is back, within the same part", async () => {
    room.options.hostThere = false;
    const ann = room.guest("g1");
    const done = send(ann, video(10));
    await vi.advanceTimersByTimeAsync(1_000);
    ann.hostIsBack();
    await vi.advanceTimersByTimeAsync(0);
    expect(room.stored).toEqual([]);
    room.options.hostThere = true;
    ann.hostIsBack();
    await vi.advanceTimersByTimeAsync(0);
    await done;
    expect(room.stored).toHaveLength(1);
    const { guest } = channels();
    ann.hostIsBack();
    expect(guest.readyState).toBe("open");
  });

  it("fails at once when the room's socket is down", async () => {
    room.options.socketUp = false;
    room.options.hostThere = false;
    const failure = failsWith(send(room.guest("g1"), video(10)));
    expect(await failure).toMatchObject({
      message: "The room's connection is down.",
    });
  });

  it("holds without a room key, and never sends plain", async () => {
    room.guestKeys.clear();
    const failure = failsWith(send(room.guest("g1"), video(10)));
    await vi.advanceTimersByTimeAsync(KEY_WAIT_MS);
    expect(await failure).toEqual(new VideoHeldError("no_key"));
    expect(room.net.peers).toEqual([]);
  });

  it("waits for the room's first key", async () => {
    room.guestKeys.clear();
    room.hostKeys.clear();
    const done = send(room.guest("g1"), video(10));
    await vi.advanceTimersByTimeAsync(1_000);
    await room.useKey(4);
    await done;
    expect(room.stored).toHaveLength(1);
  });

  it("notices within 15 seconds that the host's page has gone silent", async () => {
    room.store.mockImplementation(() => new Promise(() => undefined));
    const failure = failsWith(send(room.guest("g1"), video(10)));
    await vi.waitFor(() => expect(room.store).toHaveBeenCalled());
    channels().guest.other = null;
    channels().host.other = null;
    await vi.advanceTimersByTimeAsync(3 * PING_MS);
    expect(await failure).toMatchObject({
      message: "The direct connection to the host dropped",
    });
  });

  it("keeps a slow store alive with pings", async () => {
    let finish = () => undefined as void;
    room.store.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const done = send(room.guest("g1"), video(10));
    await vi.waitFor(() => expect(room.store).toHaveBeenCalled());
    await vi.advanceTimersByTimeAsync(10 * PING_MS);
    finish();
    await done;
    expect(room.net.peers).toHaveLength(2);
  });

  it("gives up a part after its time, like an upload", async () => {
    room.store.mockImplementation(() => new Promise(() => undefined));
    const failure = failsWith(
      room.guest("g1").sendPart("t", video(10), 60_000, never()),
    );
    await vi.waitFor(() => expect(room.store).toHaveBeenCalled());
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await failure).toMatchObject({ name: "TimeoutError" });
  });

  it("closes a connection that has been quiet for a minute", async () => {
    await send(room.guest("g1"), video(10));
    const { host } = channels();
    await vi.advanceTimersByTimeAsync(IDLE_MS - 1);
    expect(host.readyState).toBe("open");
    await vi.advanceTimersByTimeAsync(1);
    expect(host.readyState).toBe("closed");
  });

  it("says who is sending, for as long as it is so", async () => {
    const ann = room.guest("g1");
    await send(ann, video(10));
    expect(room.arrivals()).toMatchObject([{ state: "arriving", bytes: 10 }]);
    await vi.advanceTimersByTimeAsync(QUIET_MS);
    expect(room.arrivals()).toMatchObject([{ state: "quiet", again: false }]);

    room.store.mockImplementation(() => new Promise(() => undefined));
    const failure = failsWith(send(ann, video(20)));
    await vi.waitFor(() => expect(room.store).toHaveBeenCalledTimes(2));
    channels().guest.close();
    await failure;
    expect(room.arrivals()).toMatchObject([
      { state: "arriving", bytes: 10, again: true },
    ]);
    await vi.advanceTimersByTimeAsync(QUIET_MS);
    expect(room.arrivals()).toMatchObject([{ state: "stopped", bytes: 10 }]);
  });

  it("goes on after a wobble in the connection, on the same part", async () => {
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest } = channels();
    const [ours, theirs] = room.net.peers;
    guest.beforeSend = () => {
      if (guest.binaryBytes() < MIB) return;
      guest.beforeSend = () => undefined;
      for (const peer of [ours!, theirs!]) {
        peer.connectionState = "disconnected";
        setTimeout(() => {
          peer.connectionState = "connected";
        }, 3_000);
      }
    };
    const done = send(ann, video(3 * MIB), "wobbled");
    await vi.waitFor(() => expect(guest.binaryBytes()).toBeGreaterThan(MIB));
    await vi.advanceTimersByTimeAsync(1_000);
    const atTheWobble = guest.binaryBytes();
    expect(atTheWobble).toBeLessThan(3 * MIB);
    await vi.advanceTimersByTimeAsync(500);
    expect(guest.binaryBytes()).toBe(atTheWobble);
    await vi.advanceTimersByTimeAsync(3_000);
    await done;
    expect(room.stored.map((part) => part.ticket)).toEqual([
      "ticket-1",
      "wobbled",
    ]);
    expect(room.net.peers).toHaveLength(2);
  });

  it("gives up a connection that stays down for seconds", async () => {
    const ann = room.guest("g1");
    await send(ann, video(10));
    room.net.peers[0]!.connectionState = "disconnected";
    const parts = () => channels().guest.frames().length;
    const before = parts();
    const failure = failsWith(send(ann, video(10)));
    await vi.waitFor(() => expect(parts()).toBeGreaterThan(before));
    await vi.advanceTimersByTimeAsync(3_000);
    expect(channels().guest.readyState).toBe("open");
    await vi.advanceTimersByTimeAsync(2_000);
    expect(await failure).toMatchObject({
      message: "Peer connectionState is disconnected.",
    });
    expect(channels().guest.readyState).toBe("closed");
  });

  it("tries a full computer with one part, not one from each guest each time", async () => {
    const full = new ApiError("full", "disk_full", 507);
    room.store.mockRejectedValue(full);
    const ann = room.guest("g1");
    const bob = room.guest("g2");
    expect(await failsWith(send(ann, video(MIB)))).toMatchObject({
      code: "disk_full",
      status: 507,
      retryAfterSec: DISK_FULL_MS / 1000,
    });
    await vi.advanceTimersByTimeAsync(30_000);
    for (const guest of [ann, bob]) {
      expect(await failsWith(send(guest, video(MIB)))).toMatchObject({
        code: "disk_full",
        retryAfterSec: DISK_FULL_MS / 1000 - 30,
      });
    }
    expect(room.store).toHaveBeenCalledTimes(1);
    expect(room.arrivals()).toMatchObject([
      { participantId: "g1", state: "stopped", diskFull: true },
      { participantId: "g2", state: "stopped", diskFull: true },
    ]);

    await vi.advanceTimersByTimeAsync(DISK_FULL_MS - 30_000);
    room.store.mockImplementation(() => new Promise(() => undefined));
    void failsWith(send(ann, video(MIB)));
    await vi.waitFor(() => expect(room.store).toHaveBeenCalledTimes(2));
    expect(await failsWith(send(bob, video(MIB)))).toMatchObject({
      code: "disk_full",
    });
    expect(room.store).toHaveBeenCalledTimes(2);
  });

  it("goes on for everyone once a part fits again", async () => {
    room.store.mockRejectedValueOnce(new ApiError("full", "disk_full", 507));
    await failsWith(send(room.guest("g1"), video(10)));
    await vi.advanceTimersByTimeAsync(DISK_FULL_MS);
    await send(room.guest("g1"), video(10));
    await send(room.guest("g2"), video(10));
    expect(room.stored).toHaveLength(2);
  });

  it("says nothing more of a take that was discarded", async () => {
    const ann = room.guest("g1");
    await send(ann, video(10));
    room.store.mockRejectedValue(new ApiError("gone", "take_discarded", 409));
    await failsWith(send(ann, video(10)));
    expect(room.arrivals()).toMatchObject([{ state: "quiet" }]);
    await vi.advanceTimersByTimeAsync(10 * QUIET_MS);
    expect(room.arrivals()).toMatchObject([{ state: "quiet" }]);
  });

  it("reads as no stop when the guest's page lets audio go first, however long", async () => {
    const ann = room.guest("g1");
    await send(ann, video(10));
    const { guest, host } = channels();
    const audioFirst = new AbortController();
    guest.beforeSend = () => {
      if (guest.binaryBytes() > MIB) audioFirst.abort(new Error("audio"));
    };
    const left = failsWith(
      send(ann, video(3 * MIB), "left", audioFirst.signal),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(await left).toMatchObject({ message: "audio" });
    const states = new Set<string>();
    for (let waited = 0; waited < IDLE_MS + 2 * QUIET_MS; waited += 5_000) {
      await vi.advanceTimersByTimeAsync(5_000);
      states.add(room.arrivals()[0]!.state);
    }
    expect(host.readyState).toBe("closed");
    expect([...states]).toEqual(["arriving", "quiet"]);
  });

  it("reads as stopped when a part ran out of time and the page lets go", async () => {
    room.store.mockImplementation(() => new Promise(() => undefined));
    const ann = room.guest("g1");
    const failure = failsWith(ann.sendPart("t", video(10), 10_000, never()));
    await vi.waitFor(() => expect(room.store).toHaveBeenCalled());
    await vi.advanceTimersByTimeAsync(10_000 + IDLE_MS + QUIET_MS);
    expect(await failure).toMatchObject({ name: "TimeoutError" });
    expect(room.arrivals()).toMatchObject([{ state: "stopped" }]);
  });

  it("still stores a part that was here whole as audio went first", async () => {
    let finish = () => undefined as void;
    room.store.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const audioFirst = new AbortController();
    const left = failsWith(
      send(room.guest("g1"), video(10), "whole", audioFirst.signal),
    );
    await vi.waitFor(() => expect(room.store).toHaveBeenCalled());
    audioFirst.abort(new Error("audio"));
    await left;
    await vi.advanceTimersByTimeAsync(0);
    finish();
    await vi.advanceTimersByTimeAsync(0);
    expect(room.arrivals()).toMatchObject([{ state: "arriving", bytes: 10 }]);
  });

  it("says nothing more of a guest whose page has nothing left to send", async () => {
    const [ann, bob] = [room.guest("g1"), room.guest("g2")];
    room.store.mockImplementation(() => new Promise(() => undefined));
    const cut = [ann, bob].map((guest) => failsWith(send(guest, video(10))));
    await vi.waitFor(() => expect(room.store).toHaveBeenCalledTimes(2));
    ann.close();
    bob.close();
    await Promise.all(cut);
    // The two sends race, so either guest may be listed first.
    const byGuest = () =>
      [...room.arrivals()].sort((x, y) =>
        x.participantId.localeCompare(y.participantId),
      );
    room.host.nothingLeft(["g1", "g3"]);
    await vi.advanceTimersByTimeAsync(QUIET_MS);
    expect(byGuest()).toMatchObject([
      { participantId: "g1", state: "quiet" },
      { participantId: "g2", state: "stopped" },
    ]);
    room.host.nothingLeft(["g1", "g2"]);
    expect(byGuest()).toMatchObject([
      { participantId: "g1", state: "quiet" },
      { participantId: "g2", state: "quiet" },
    ]);
  });

  it("never takes a late answer to an older offer for the new one's", async () => {
    const late: SignalPayload[] = [];
    const host = new DirectVideoReceiver({
      keys: room.hostKeys,
      store: (ticket, bytes) => room.store(ticket, bytes),
      iceServers: () => ICE,
      createPeer: room.net.create,
      send: (payload) => {
        late.push(payload);
        return true;
      },
      onArrivals: () => undefined,
    });
    host.syncGuests(["g1"]);
    const ann = new DirectVideoSender({
      keys: room.guestKeys,
      localId: () => "g1",
      iceServers: () => ICE,
      createPeer: room.net.create,
      send: (payload) => {
        host.handleSignal(signalFrom("g1", payload));
        return true;
      },
    });
    const first = failsWith(send(ann, video(10), "first"));
    await vi.advanceTimersByTimeAsync(CONNECT_MS);
    expect(await first).toEqual(new VideoHeldError("no_bucket"));
    const toTheFirst = late.splice(0);
    const second = send(ann, video(10), "second");
    await vi.advanceTimersByTimeAsync(0);
    for (const payload of [...toTheFirst, ...late]) {
      emitRecordSignal(signalFrom("p_host", payload));
      await vi.advanceTimersByTimeAsync(0);
    }
    await second;
    expect(room.stored.map((part) => part.ticket)).toEqual(["second"]);
    ann.close();
    host.close();
  });

  it("answers an offer once it has the room's key", async () => {
    room.hostKeys.clear();
    const done = send(room.guest("g1"), video(10));
    await vi.advanceTimersByTimeAsync(2_000);
    expect(room.net.peers).toHaveLength(1);
    await room.useKey(1);
    await vi.advanceTimersByTimeAsync(0);
    await done;
    expect(room.stored).toHaveLength(1);
  });

  it("finds the one of two host pages that has the room's key", async () => {
    // The page made above keeps the older key and always answers first.
    const newerKeys = new DirectVideoKeys();
    await newerKeys.addRoomKey(2, roomKey(2));
    await room.guestKeys.addRoomKey(2, roomKey(2));
    await room.guestKeys.setSendEpoch(2);
    const newer = new DirectVideoReceiver({
      keys: newerKeys,
      store: (ticket, bytes) => room.store(`newer ${ticket}`, bytes),
      iceServers: () => ICE,
      createPeer: room.net.create,
      send: (payload) => {
        emitRecordSignal(signalFrom("p_host", payload));
        return true;
      },
      onArrivals: () => undefined,
    });
    newer.syncGuests(["g1"]);
    const ann = new DirectVideoSender({
      keys: room.guestKeys,
      localId: () => "g1",
      iceServers: () => ICE,
      createPeer: room.net.create,
      send: (payload) => {
        room.host.handleSignal(signalFrom("g1", payload));
        newer.handleSignal(signalFrom("g1", payload));
        return true;
      },
    });
    for (const ticket of ["once", "twice"]) {
      expect(await failsWith(send(ann, video(10), ticket))).toMatchObject({
        message: "The host doesn't hold this room key yet",
      });
    }
    await send(ann, video(10), "third");
    expect(room.stored.map((part) => part.ticket)).toEqual(["newer third"]);
    expect(room.arrivals()).toEqual([]);
    ann.close();
    newer.close();
  });

  it("keeps saying that this computer is full until a part fits", async () => {
    const ann = room.guest("g1");
    room.store.mockRejectedValue(new ApiError("full", "disk_full", 507));
    await failsWith(send(ann, video(10)));
    await failsWith(send(ann, video(10)));
    expect(room.arrivals()).toMatchObject([
      { state: "stopped", diskFull: true },
    ]);
    room.store.mockResolvedValue(undefined);
    await vi.advanceTimersByTimeAsync(DISK_FULL_MS);
    await send(ann, video(10));
    expect(room.arrivals()).toMatchObject([
      { state: "arriving", bytes: 10, diskFull: false },
    ]);
  });
});
