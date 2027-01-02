import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  loadRecordParticipant,
  saveRecordParticipant,
} from "../services/offlineQueue/offlineStore";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import { commandLocks } from "../test/commandLocks";
import { deferred } from "../test/deferred";
import { createFakeSyncOpfs, loopbackSyncWriter } from "../test/fakeSyncOpfs";
import { seedKeeper } from "../test/inbox/keeperRig";
import { seedPendingKeeper } from "../test/keepers";
import { urlOf } from "../test/urlOf";
import { GuestRoomApp } from "./GuestRoomApp";
import {
  createOpfsSink,
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  OpfsUnavailableError,
  parseKeeperMeta,
} from "./keeper/store";
import type { SyncWriterClient } from "./keeper/syncWriterClient";
import { SyncWriterUnavailableError } from "./keeper/syncWriterProtocol";
import { useKeeperCapture } from "./keeper/useKeeperCapture";
import { MIC_SAVED_DEVICE_MISSING_COPY } from "./micPermission";
import { useRecordMonitor } from "./monitor/useRecordMonitor";
import {
  OPFS_UNAVAILABLE_COPY,
  type RecordParticipant,
  UPLOAD_SINK_ERROR_COPY,
} from "./types";
import { useRecordUpload } from "./upload/useRecordUpload";
import { requestedRecordMode, useGuestRoom } from "./useGuestRoom";
import { useRoomToneCapture } from "./useRoomToneCapture";

vi.mock("./encodeRoomTone", () => ({
  encodeRoomToneWav: (
    _stream: MediaStream,
    { signal }: { signal: AbortSignal },
  ) =>
    new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason));
    }),
}));

vi.mock("../desktop/useDesktopCloseGuard", () => ({
  useDesktopCloseGuard: () => undefined,
}));

const idleMonitor = vi.hoisted(() => () => ({
  hearing: false,
  remoteCount: 0,
  error: null,
}));

vi.mock("./monitor/useRecordMonitor", () => ({
  useRecordMonitor: vi.fn(idleMonitor),
}));

/** `undefined`: the real `detectE2eeMode` (jsdom can't transform frames). */
const frameE2ee = vi.hoisted(() => ({ mode: undefined as string | undefined }));

vi.mock("./e2ee/liveE2ee", async (importOriginal) => {
  const real = await importOriginal<typeof import("./e2ee/liveE2ee")>();
  return {
    ...real,
    detectE2eeMode: (...args: Parameters<typeof real.detectE2eeMode>) =>
      frameE2ee.mode ?? real.detectE2eeMode(...args),
  };
});

vi.mock("./keeper/useKeeperCapture", async (importActual) => {
  const actual =
    await importActual<typeof import("./keeper/useKeeperCapture")>();
  return { ...actual, useKeeperCapture: vi.fn(actual.useKeeperCapture) };
});

vi.mock("./upload/useRecordUpload", async (importActual) => {
  const actual =
    await importActual<typeof import("./upload/useRecordUpload")>();
  return { ...actual, useRecordUpload: vi.fn(actual.useRecordUpload) };
});

vi.mock("./useRoomToneCapture", async (importActual) => {
  const actual = await importActual<typeof import("./useRoomToneCapture")>();
  return { ...actual, useRoomToneCapture: vi.fn(actual.useRoomToneCapture) };
});

vi.mock("./keeper/graph", () => ({
  subscribeMicPcm: vi.fn(async () => ({
    stop: () => undefined,
    resume: async () => "running",
  })),
}));

vi.mock("./keeper/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./keeper/store")>();
  return {
    ...actual,
    createOpfsSink: vi.fn(async () => new actual.MemorySink()),
  };
});

vi.mock("../services/offlineQueue/offlineStore", () => ({
  loadRecordParticipant: vi.fn(async () => undefined),
  saveRecordParticipant: vi.fn(async () => undefined),
  clearRecordParticipant: vi.fn(async () => undefined),
}));

const guestBootstrap = {
  mode: "record",
  kind: "record",
  token: "guest-tok",
  role: "guest",
  session_id: "room1",
  capabilities: ["join", "monitor", "comment"],
  episode: { name: "Shot of Truth" },
  room: { recorded_cap: 4, producer_cap: 2 },
  build: { capture: true, monitor: true, upload: false },
  expires_at: null,
};

const producerBootstrap = {
  ...guestBootstrap,
  token: "prod-tok",
  role: "producer",
  capabilities: ["monitor", "comment"],
};

const guest = {
  participant_id: "p_g",
  role: "guest" as const,
  display_name: "Ava",
  connected: true,
  consented: null as boolean | null,
  muted: false,
  headphones_ack: false,
};

const snapshotOf = (over: Record<string, unknown> = {}) => ({
  session_id: "room1",
  state: "lobby",
  take_index: -1,
  recording_ms: 0,
  start_blockers: [],
  caps: { recorded: 4, producers: 2 },
  participants: [guest],
  ...over,
});

let joinedAs: Partial<RecordParticipant> = {};
let firstReply: "join" | "silent" = "join";

class FakeSocket {
  static OPEN = 1;
  readyState = FakeSocket.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  sent: string[] = [];
  reply: "join" | "full" | "silent" = firstReply;

  send(data: string) {
    this.sent.push(data);
    const msg = JSON.parse(data) as {
      command_type?: string;
      payload?: { op?: string; request_id?: string };
    };
    if (msg.command_type === "Live") {
      const { op, request_id } = msg.payload ?? {};
      queueMicrotask(() =>
        this.emit({
          type: "Echo",
          command_type: "Live",
          request_id,
          ...(op === "publish" ? { sdp_type: "answer", sdp: "sdp" } : {}),
        }),
      );
      return;
    }
    if (msg.command_type !== "Join") {
      return;
    }
    if (this.reply === "silent") {
      return;
    }
    queueMicrotask(() => {
      if (this.reply === "full") {
        this.emit({ type: "Error", code: "room_full" });
        return;
      }
      this.emit({ type: "Echo", participant_id: "p_g", lease: "lease-1" });
      this.emit({
        type: "Snapshot",
        snapshot: snapshotOf({ participants: [{ ...guest, ...joinedAs }] }),
      });
    });
  }

  emit(frame: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify({ plane: "record", ...frame }) });
  }

  liveOps() {
    return this.sent
      .map(
        (row) =>
          JSON.parse(row) as {
            command_type?: string;
            payload?: { op?: string };
          },
      )
      .filter((row) => row.command_type === "Live")
      .map((row) => row.payload?.op);
  }

  commands(type: string) {
    return this.sent
      .map((row) => JSON.parse(row) as { command_type?: string })
      .filter((row) => row.command_type === type);
  }

  closed = false;

  close() {
    this.closed = true;
  }
}

describe("useGuestRoom", () => {
  let sockets: FakeSocket[];
  let socketUrls: string[];
  let holdOpen = false;
  let getUserMedia: ReturnType<typeof vi.fn>;

  function stubFetch(bootstrap: object, extra?: typeof fetch) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (urlOf(input).includes("/bootstrap")) {
          return new Response(JSON.stringify(bootstrap), { status: 200 });
        }
        return extra
          ? extra(input, init)
          : new Response("not found", { status: 404 });
      }),
    );
  }

  function stubSocket(reply: FakeSocket["reply"] = "join") {
    vi.stubGlobal(
      "WebSocket",
      Object.assign(
        vi.fn(function (url: string) {
          socketUrls.push(url);
          const ws = new FakeSocket();
          ws.reply = reply;
          sockets.push(ws);
          if (!holdOpen) queueMicrotask(() => ws.onopen?.());
          return ws;
        }),
        { OPEN: 1, CONNECTING: 0, CLOSING: 2, CLOSED: 3 },
      ),
    );
  }

  beforeEach(() => {
    joinedAs = {};
    firstReply = "join";
    holdOpen = false;
    window.location.hash = "";
    sockets = [];
    socketUrls = [];
    stubSocket();
    getUserMedia = vi.fn(async () => {
      const track = {
        stop: vi.fn(),
        getSettings: () => ({
          echoCancellation: false,
          autoGainControl: false,
          noiseSuppression: false,
        }),
      };
      return { getTracks: () => [track], getAudioTracks: () => [track] };
    });
    vi.stubGlobal("navigator", {
      mediaDevices: { getUserMedia, enumerateDevices: vi.fn(async () => []) },
    });
    vi.mocked(createOpfsSink).mockReset();
    vi.mocked(createOpfsSink).mockResolvedValue(new MemorySink());
    localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("boots into the lobby and reads the saved name", async () => {
    localStorage.setItem("sharecut.recordName", "Ava");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    expect(result.current.bootstrap).toBeNull();
    expect(result.current.name).toBe("Ava");
    await waitFor(() => expect(result.current.me?.participant_id).toBe("p_g"));
    expect(result.current.producer).toBe(false);
    expect(result.current.episodeName).toBe("Shot of Truth");
    expect(result.current.view).toBe("lobby");
    expect(sockets[0]?.commands("UpdateName")).toHaveLength(0);
  });

  it("keeps an upload in flight across unrelated roster updates and replaces credentials on lease or identity change", async () => {
    const reads: {
      signal: AbortSignal | null | undefined;
      headers: Headers;
      finish: (response: Response) => void;
    }[] = [];
    stubFetch(
      {
        ...guestBootstrap,
        build: { capture: false, monitor: false, upload: true },
      },
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (!urlOf(input).includes("/upload"))
          return new Response("not found", { status: 404 });
        return new Promise<Response>((finish) => {
          reads.push({
            signal: init?.signal,
            headers: new Headers(init?.headers),
            finish,
          });
        });
      },
    );
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me?.participant_id).toBe("p_g"));
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({ participants: [{ ...guest, consented: true }] }),
      }),
    );
    await waitFor(() => expect(reads).toHaveLength(1));
    const first = result.current.uploadTransport;
    expect(first).not.toBeNull();
    expect(reads[0]?.signal?.aborted).toBe(false);
    expect(reads[0]?.headers.get("X-Record-Lease")).toBe("lease-1");
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [
            {
              ...guest,
              consented: true,
              display_name: "Ava updated",
              muted: true,
            },
          ],
        }),
      }),
    );
    await waitFor(() =>
      expect(result.current.me?.display_name).toBe("Ava updated"),
    );
    expect(result.current.uploadTransport).toBe(first);
    expect(reads).toHaveLength(1);
    expect(reads[0]?.signal?.aborted).toBe(false);
    act(() =>
      sockets[0]?.emit({
        type: "Echo",
        participant_id: "p_g",
        lease: "lease-2",
      }),
    );
    await waitFor(() => expect(reads).toHaveLength(2));
    const second = result.current.uploadTransport;
    expect(second).not.toBe(first);
    expect(reads[0]?.signal?.aborted).toBe(true);
    expect(reads[1]?.headers.get("X-Record-Participant")).toBe("p_g");
    expect(reads[1]?.headers.get("X-Record-Lease")).toBe("lease-2");
    act(() => {
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [
            { ...guest, participant_id: "p_new", consented: true },
          ],
        }),
      });
      sockets[0]?.emit({
        type: "Echo",
        participant_id: "p_new",
        lease: "lease-2",
      });
    });
    await waitFor(() => expect(reads).toHaveLength(3));
    expect(result.current.uploadTransport).not.toBe(second);
    expect(reads[1]?.signal?.aborted).toBe(true);
    expect(reads[2]?.headers.get("X-Record-Participant")).toBe("p_new");
    expect(reads[2]?.headers.get("X-Record-Lease")).toBe("lease-2");
    await act(async () => {
      for (const read of reads)
        read.finish(
          new Response(JSON.stringify({ segments: [] }), { status: 200 }),
        );
    });
  });

  it.each(["resolve", "reject"])(
    "retires an old bootstrap through committed token ABA on late %s while retaining local input",
    async (settlement) => {
      const requests: {
        signal: AbortSignal | null | undefined;
        resolve: (response: Response) => void;
        reject: (reason: unknown) => void;
      }[] = [];
      localStorage.setItem("sharecut.recordName", "Retained name");
      localStorage.setItem("record:a:mic", "retained-mic");
      vi.stubGlobal(
        "fetch",
        vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
          if (!urlOf(input).includes("/bootstrap"))
            return Promise.resolve(new Response("not found", { status: 404 }));
          return new Promise<Response>((resolve, reject) =>
            requests.push({ signal: init?.signal, resolve, reject }),
          );
        }),
      );
      const { result, rerender, unmount } = renderHook(
        ({ token }) => useGuestRoom(token),
        { initialProps: { token: "a" } },
      );
      expect(requests).toHaveLength(1);
      rerender({ token: "b" });
      expect(requests).toHaveLength(2);
      expect(requests[0]?.signal?.aborted).toBe(true);
      const reply = (token: string, name: string) =>
        new Response(
          JSON.stringify({
            ...guestBootstrap,
            token,
            episode: { name },
            build: { capture: false, monitor: false, upload: false },
          }),
          { status: 200 },
        );
      await act(async () => {
        requests[1]?.resolve(reply("b", "Room B"));
      });
      await waitFor(() => expect(result.current.episodeName).toBe("Room B"));
      expect(result.current.name).toBe("Retained name");
      expect(result.current.deviceId).toBe("retained-mic");
      rerender({ token: "a" });
      expect(requests).toHaveLength(3);
      expect(requests[1]?.signal?.aborted).toBe(true);
      expect(result.current.bootstrap).toBeNull();
      await act(async () => {
        requests[2]?.resolve(reply("a", "Fresh room A"));
      });
      await waitFor(() =>
        expect(result.current.episodeName).toBe("Fresh room A"),
      );
      await act(async () => {
        if (settlement === "resolve")
          requests[0]?.resolve(reply("a", "Retired room A"));
        else requests[0]?.reject(new Error("Retired failure"));
      });
      expect(result.current.episodeName).toBe("Fresh room A");
      expect(result.current.bootError).toBeNull();
      expect(result.current.name).toBe("Retained name");
      expect(result.current.deviceId).toBe("retained-mic");
      expect(getUserMedia).not.toHaveBeenCalled();
      unmount();
      expect(requests[2]?.signal?.aborted).toBe(true);
    },
  );

  it("keeps talkback up through a silent room socket and stops it when the socket closes", async () => {
    vi.stubGlobal(
      "RTCRtpSender",
      class {
        createEncodedStreams() {}
      },
    );
    window.location.hash = `e2ee=${"A".repeat(43)}.${"A".repeat(43)}`;
    stubFetch(guestBootstrap);
    const enabled = () =>
      vi.mocked(useRecordMonitor).mock.lastCall?.[0].enabled;
    const { result, unmount } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(enabled()).toBe(true));
    vi.useFakeTimers();
    const tick = (seconds: number) =>
      act(() => vi.advanceTimersByTimeAsync(seconds * 1000));
    await act(async () => {
      sockets[0]?.emit({ type: "Keepalive" });
    });

    await tick(11);
    expect(result.current.connected).toBe(false);
    expect(enabled()).toBe(true);

    holdOpen = true;
    await tick(21);
    expect(sockets[0]?.closed).toBe(true);
    expect(sockets).toHaveLength(2);
    expect(enabled()).toBe(true);

    await act(async () => {
      sockets[1]?.onclose?.({ code: 1006 } as CloseEvent);
    });
    expect(enabled()).toBe(false);
    unmount();
  });

  it("keeps the encryption setup through a replaced room socket", async () => {
    vi.stubGlobal(
      "RTCRtpSender",
      class {
        createEncodedStreams() {}
      },
    );
    window.location.hash = `e2ee=${"A".repeat(43)}.${"A".repeat(43)}`;
    stubFetch({
      ...guestBootstrap,
      room: { ...guestBootstrap.room, live_media: "sfu" },
    });
    const inputs = () => vi.mocked(useRecordMonitor).mock.lastCall?.[0];
    const { unmount } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(inputs()?.enabled).toBe(true));
    const setup = inputs()?.e2ee;
    expect(setup).toMatchObject({ role: "person", roomId: "room1" });
    vi.useFakeTimers();
    const tick = (seconds: number) =>
      act(() => vi.advanceTimersByTimeAsync(seconds * 1000));
    await act(async () => {
      sockets[0]?.emit({ type: "Keepalive" });
    });

    holdOpen = true;
    await tick(32);
    expect(sockets).toHaveLength(2);
    expect(inputs()).toMatchObject({ enabled: true, e2ee: setup });

    await act(async () => {
      sockets[1]?.onopen?.();
    });
    await tick(0);
    expect(inputs()).toMatchObject({ enabled: true, e2ee: setup, relinks: 1 });
    inputs()?.sendE2ee?.({ kind: "hello" });
    expect(sockets[1]?.commands("E2ee")).toHaveLength(1);
    unmount();
  });

  it.each([
    ["publishes and lists again", false],
    ["still tells the host of a refusal to encrypt", true],
  ])(
    "%s on the socket that replaces a silent one in a media server room",
    async (_, refuses) => {
      const actual = await vi.importActual<
        typeof import("./monitor/useRecordMonitor")
      >("./monitor/useRecordMonitor");
      vi.mocked(useRecordMonitor).mockImplementation(actual.useRecordMonitor);
      const node: () => unknown = () =>
        new Proxy(
          {
            gain: {
              value: 1,
              setValueAtTime() {},
              linearRampToValueAtTime() {},
            },
          },
          {
            get: (target, key) =>
              key in target ? target[key as "gain"] : () => node(),
          },
        );
      const contexts: unknown[] = [];
      vi.stubGlobal(
        "AudioContext",
        vi.fn(function () {
          const ctx = new Proxy(
            { currentTime: 0, destination: {}, resume: async () => undefined },
            {
              get: (target, key) =>
                key in target
                  ? target[key as "destination"]
                  : key === "close"
                    ? async () => undefined
                    : () => node(),
            },
          );
          contexts.push(ctx);
          return ctx;
        }),
      );
      vi.stubGlobal(
        "RTCRtpSender",
        class {
          static getCapabilities() {
            return { codecs: [{ mimeType: "audio/opus" }] };
          }
          createEncodedStreams() {}
        },
      );
      window.location.hash = `e2ee=${"A".repeat(43)}.${"A".repeat(43)}`;
      const peers: Array<{ closed: boolean; sealed: number; config: unknown }> =
        [];
      vi.stubGlobal(
        "RTCPeerConnection",
        vi.fn(function (config: unknown) {
          const pc = {
            config,
            sealed: 0,
            closed: false,
            signalingState: "stable",
            localDescription: { sdp: "sdp" },
            addTransceiver: (track: unknown) => ({
              mid: "0",
              setCodecPreferences: () => undefined,
              sender: {
                track,
                replaceTrack: async () => undefined,
                createEncodedStreams: () => {
                  pc.sealed += 1;
                  if (refuses && peers.length === 1) throw new Error("refused");
                  return {
                    readable: new ReadableStream(),
                    writable: new WritableStream(),
                  };
                },
              },
            }),
            createOffer: async () => ({ type: "offer", sdp: "sdp" }),
            setLocalDescription: async () => undefined,
            setRemoteDescription: async () => undefined,
            close: () => {
              pc.closed = true;
            },
          };
          peers.push(pc);
          return pc;
        }),
      );
      joinedAs = { consented: true };
      stubFetch({
        ...guestBootstrap,
        room: { ...guestBootstrap.room, live_media: "sfu" },
      });
      const { result, unmount } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.me).not.toBeNull());
      act(() => result.current.mic.request());
      await waitFor(() =>
        expect(sockets[0]?.liveOps()).toEqual(
          expect.arrayContaining(refuses ? ["list"] : ["list", "publish"]),
        ),
      );
      await waitFor(() => expect(peers[0]?.sealed).toBe(1));
      vi.useFakeTimers();
      const tick = (seconds: number) =>
        act(() => vi.advanceTimersByTimeAsync(seconds * 1000));
      await act(async () => {
        sockets[0]?.emit({ type: "Keepalive" });
      });
      await tick(11);
      expect(peers).toHaveLength(1);
      expect(peers[0]?.closed).toBe(false);

      holdOpen = true;
      await tick(21);
      expect(sockets).toHaveLength(2);
      expect(peers[0]?.closed).toBe(false);

      await act(async () => {
        sockets[1]?.onopen?.();
      });
      await tick(0);
      expect(sockets[1]?.liveOps()).toEqual(
        expect.arrayContaining(["list", "publish"]),
      );
      expect(peers).toHaveLength(2);
      expect(peers[0]?.closed).toBe(true);
      for (const peer of peers) {
        expect(peer.config).toMatchObject({ encodedInsertableStreams: true });
        expect(peer.sealed).toBe(1);
      }
      expect(result.current.liveLock).toBeNull();
      const before = sockets[1]?.commands("E2ee").length;
      await tick(5);
      const cants = () =>
        sockets[1]
          ?.commands("E2ee")
          .slice(before)
          .map((row) => (row as { payload?: { kind?: string } }).payload)
          .filter((payload) => payload?.kind === "cant");
      await vi.waitFor(() =>
        expect(sockets[1]?.commands("E2ee").length).toBeGreaterThan(0),
      );
      if (refuses) {
        expect(cants()).toContainEqual({
          kind: "cant",
          reason: "encrypt-failed",
        });
      } else {
        expect(cants()).toEqual([]);
      }
      expect(peers[1]?.closed).toBe(false);
      expect(contexts).toHaveLength(1);
      unmount();
    },
  );

  it("reports a bootstrap failure", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("not found", { status: 404 })),
    );
    const { result } = renderHook(() => useGuestRoom("gone"));
    await waitFor(() => expect(result.current.bootError).toBe("not-found"));
    expect(result.current.bootstrap).toBeNull();
  });

  it("asks for the microphone only after request", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    expect(getUserMedia).not.toHaveBeenCalled();
    act(() => result.current.mic.request());
    await waitFor(() => expect(getUserMedia).toHaveBeenCalled());
    expect(getUserMedia.mock.calls[0]?.[0]).toMatchObject({
      audio: { echoCancellation: false, channelCount: 1 },
    });
    await waitFor(() => expect(result.current.mic.stream).not.toBeNull());
  });

  it("leave closes the room socket and releases the microphone", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.mic.request());
    await waitFor(() => expect(result.current.mic.stream).not.toBeNull());
    const stream = await getUserMedia.mock.results[0]?.value;
    expect(result.current.left).toBe(false);
    expect(sockets[0]?.closed).toBe(false);

    act(() => result.current.leave());
    act(() => result.current.leave());

    expect(result.current.left).toBe(true);
    await waitFor(() => expect(sockets[0]?.closed).toBe(true));
    expect(stream.getTracks()[0].stop).toHaveBeenCalled();
    expect(result.current.mic.stream).toBeNull();
    expect(result.current.connected).toBe(false);
  });

  it("has no keeper identity before the first take and one once a take exists", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me?.participant_id).toBe("p_g"));
    expect(result.current.keeperIdentity).toBeNull();
    await act(async () => {
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({ state: "stopped", take_index: 0 }),
      });
    });
    expect(result.current.keeperIdentity).toEqual({
      sessionId: "room1",
      participantId: "p_g",
      takeIndex: 0,
    });
  });

  describe("leaseFresh", () => {
    const DAY = 24 * 60 * 60 * 1000;

    async function leftRoom(entry: Record<string, unknown> | undefined) {
      vi.mocked(loadRecordParticipant).mockResolvedValue(
        entry as Awaited<ReturnType<typeof loadRecordParticipant>>,
      );
      stubFetch(guestBootstrap);
      const hook = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(hook.result.current.me).not.toBeNull());
      return hook;
    }

    afterEach(() => {
      vi.mocked(loadRecordParticipant).mockResolvedValue(undefined);
    });

    it("is false before the page has left, and until the cached lease is read", async () => {
      const { result } = await leftRoom({
        participant_id: "p_g",
        lease: "l",
        issuedAt: Date.now() - DAY,
      });
      expect(result.current.leaseFresh).toBe(false);
      const held =
        deferred<Awaited<ReturnType<typeof loadRecordParticipant>>>();
      vi.mocked(loadRecordParticipant).mockReturnValue(held.promise);
      act(() => result.current.leave());
      expect(result.current.leaseFresh).toBe(false);
      await act(async () =>
        held.resolve({
          participant_id: "p_g",
          lease: "l",
          issuedAt: Date.now() - DAY,
        }),
      );
      expect(result.current.leaseFresh).toBe(true);
    });

    it("is true after leaving with a lease minted five days ago", async () => {
      const { result } = await leftRoom({
        participant_id: "p_g",
        lease: "l",
        issuedAt: Date.now() - 5 * DAY,
      });
      act(() => result.current.leave());
      await waitFor(() => expect(result.current.leaseFresh).toBe(true));
    });

    it("stays false after leaving with a lease older than six days", async () => {
      const { result } = await leftRoom({
        participant_id: "p_g",
        lease: "l",
        issuedAt: Date.now() - 6 * DAY - 60_000,
      });
      act(() => result.current.leave());
      await waitFor(() => expect(loadRecordParticipant).toHaveBeenCalled());
      await act(async () => undefined);
      expect(result.current.leaseFresh).toBe(false);
    });

    it("stays false for a cached lease with no issue time", async () => {
      const { result } = await leftRoom({ participant_id: "p_g", lease: "l" });
      act(() => result.current.leave());
      await act(async () => undefined);
      expect(result.current.leaseFresh).toBe(false);
    });
  });

  it("falls back from a stale saved microphone and forgets it", async () => {
    localStorage.setItem("record:guest-tok:mic", "dead-id");
    stubFetch(guestBootstrap);
    const stale = new Error("gone");
    stale.name = "OverconstrainedError";
    getUserMedia.mockRejectedValueOnce(stale);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.mic.request());
    await waitFor(() => expect(result.current.staleMic).toBe(true));
    expect(result.current.mic.staleDeviceId).toBe("dead-id");
    await waitFor(() =>
      expect(localStorage.getItem("record:guest-tok:mic")).toBe(""),
    );
    expect(getUserMedia).toHaveBeenCalledTimes(2);
    expect(MIC_SAVED_DEVICE_MISSING_COPY).toBeTruthy();
  });

  it("sends the headphones choice once and the name once the participant is known", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    expect(result.current.headphones).toBe("unset");
    expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(0);
    act(() => result.current.setHeadphones("off"));
    await act(async () => undefined);
    expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(0);
    act(() => result.current.setHeadphones("on"));
    await waitFor(() =>
      expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(1),
    );
    expect(sockets[0]?.commands("HeadphonesAck")[0]).toMatchObject({
      payload: { ok: true },
    });
    act(() => result.current.setName("Bea"));
    await waitFor(() =>
      expect(sockets[0]?.commands("UpdateName")).toHaveLength(1),
    );
    expect(localStorage.getItem("sharecut.recordName")).toBeNull();
  });

  it("sends a no only when the room does not already hold it", async () => {
    joinedAs = { headphones_ack: true };
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.setHeadphones("off"));
    await waitFor(() =>
      expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(1),
    );
    expect(sockets[0]?.commands("HeadphonesAck")[0]).toMatchObject({
      payload: { ok: false },
    });
  });

  it.each([
    [true, "on"],
    [false, "off"],
  ] as const)(
    "seeds the choice from a consented guest's ack %s without sending",
    async (ack, choice) => {
      joinedAs = { consented: true, headphones_ack: ack };
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.headphones).toBe(choice));
      await act(async () => undefined);
      expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(0);
    },
  );

  it("resends an answer pressed while the socket was down", async () => {
    joinedAs = { consented: true, headphones_ack: false };
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.headphones).toBe("off"));
    act(() => {
      sockets[0]?.onclose?.({ code: 1006 });
    });
    act(() => result.current.setHeadphones("on"));
    await waitFor(() => expect(sockets).toHaveLength(2));
    await waitFor(() =>
      expect(sockets[1]?.commands("HeadphonesAck")).toEqual([
        expect.objectContaining({ payload: { ok: true } }),
      ]),
    );
    expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(0);
  });

  it("keeps a press made before the first snapshot over the seed", async () => {
    joinedAs = { consented: true, headphones_ack: false };
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    act(() => result.current.setHeadphones("on"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    expect(result.current.headphones).toBe("on");
    await waitFor(() =>
      expect(sockets[0]?.commands("HeadphonesAck")).toEqual([
        expect.objectContaining({ payload: { ok: true } }),
      ]),
    );
  });

  it("leaves the choice unset for a guest who has not consented", async () => {
    joinedAs = { consented: null, headphones_ack: true };
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    expect(result.current.headphones).toBe("unset");
    expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(0);
  });

  it("prefills the name this device joined another room with", () => {
    localStorage.setItem("sharecut.recordName", "Ava");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    expect(result.current.name).toBe("Ava");
  });

  it("ignores a name stored under the old per-link key", () => {
    localStorage.setItem("record:guest-tok:name", "Old");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    expect(result.current.name).toBe("");
  });

  it("keeps the name on this device only once the room confirms the join", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.setName("Bea"));
    expect(localStorage.getItem("sharecut.recordName")).toBeNull();
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [{ ...guest, consented: true }],
        }),
      }),
    );
    await waitFor(() =>
      expect(localStorage.getItem("sharecut.recordName")).toBe("Bea"),
    );
    expect(localStorage.getItem("podcast-mcp-guest-comment-name")).toBeNull();
  });

  it("keeps no name after Not now", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.setName("Bea"));
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [{ ...guest, consented: false }],
        }),
      }),
    );
    await waitFor(() => expect(result.current.me?.consented).toBe(false));
    expect(localStorage.getItem("sharecut.recordName")).toBeNull();
  });

  it("keeps a remembered name off the socket and the Join hello until the guest acts", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    expect(result.current.name).toBe("Ava Okafor");
    await waitFor(() => expect(result.current.me).not.toBeNull());
    expect(new URL(first(socketUrls)).searchParams.get("name")).toBe("Guest");
    expect(sockets[0]?.commands("Join")[0]).toMatchObject({
      payload: { display_name: "Guest" },
    });
    expect(sockets[0]?.commands("UpdateName")).toHaveLength(0);
  });

  it("sends the name typed in this room live", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.setName("Ava Okafor "));
    await waitFor(() =>
      expect(sockets[0]?.commands("UpdateName")).toEqual([
        expect.objectContaining({ payload: { display_name: "Ava Okafor" } }),
      ]),
    );
  });

  it("sends the remembered name when Join shares it", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => result.current.shareName());
    expect(sockets[0]?.commands("UpdateName")[0]).toMatchObject({
      payload: { display_name: "Ava Okafor" },
    });
  });

  it("sends the remembered name before Consent when Join is pressed before the first Echo", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubSocket("silent");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
    expect(result.current.me).toBeNull();
    expect(sockets[0]?.commands("UpdateName")).toHaveLength(0);
    act(() => {
      result.current.shareName();
    });
    expect(sockets[0]?.commands("UpdateName")).toEqual([
      expect.objectContaining({ payload: { display_name: "Ava Okafor" } }),
    ]);
  });

  it("keeps the real name on every reconnect once the room holds this guest as joined", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [{ ...guest, consented: true }],
        }),
      }),
    );
    await waitFor(() => expect(result.current.me?.consented).toBe(true));
    act(() => sockets[0]?.onclose?.({ code: 1006 }));
    await waitFor(() => expect(sockets).toHaveLength(2));
    expect(new URL(at(socketUrls, 1)).searchParams.get("name")).toBe(
      "Ava Okafor",
    );
    expect(sockets[1]?.commands("Join")[0]).toMatchObject({
      payload: { display_name: "Ava Okafor" },
    });
  });

  it("sends the remembered name on the Join of a rejoin that carries the identity of a recording this device holds", async () => {
    localStorage.setItem("sharecut.recordName", "Ava");
    stubFetch(guestBootstrap);
    renderHook(() =>
      useGuestRoom("guest-tok", {
        carried: { sessionId: "room1", participantId: "p_g", takeIndex: 0 },
      }),
    );
    await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
    expect(
      (
        JSON.parse(sockets[0]?.sent[0] ?? "{}") as {
          payload: { display_name: string };
        }
      ).payload.display_name,
    ).toBe("Ava");
  });

  it("lets the live snapshot's session, take and participant win over the carried identity", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() =>
      useGuestRoom("guest-tok", {
        carried: { sessionId: "old", participantId: "p_old", takeIndex: 0 },
      }),
    );
    expect(result.current.keeperIdentity).toEqual({
      sessionId: "old",
      participantId: "p_old",
      takeIndex: 0,
    });
    await waitFor(() => expect(result.current.me?.participant_id).toBe("p_g"));
    await act(async () => {
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          session_id: "room2",
          state: "recording",
          take_index: 1,
        }),
      });
    });
    expect(result.current.keeperIdentity).toEqual({
      sessionId: "room2",
      participantId: "p_g",
      takeIndex: 1,
    });
  });

  it("keeps the name off the Join when nothing is carried", async () => {
    localStorage.setItem("sharecut.recordName", "Ava");
    stubFetch(guestBootstrap);
    renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
    expect(
      (
        JSON.parse(sockets[0]?.sent[0] ?? "{}") as {
          payload: { display_name: string };
        }
      ).payload.display_name,
    ).toBe("Guest");
  });

  it("keeps a remembered name off a reconnect when the guest never acted", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() => sockets[0]?.onclose?.({ code: 1006 }));
    await waitFor(() => expect(sockets).toHaveLength(2));
    expect(new URL(at(socketUrls, 1)).searchParams.get("name")).toBe("Guest");
    expect(sockets[1]?.commands("Join")[0]).toMatchObject({
      payload: { display_name: "Guest" },
    });
    expect(sockets[1]?.commands("UpdateName")).toHaveLength(0);
  });

  it("marks the stand-in so a returning guest keeps the name the room holds", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    expect(sockets[0]?.commands("Join")[0]).toMatchObject({
      payload: { display_name: "Guest", placeholder: true },
    });
    act(() => result.current.setName("Bea"));
    act(() => sockets[0]?.onclose?.({ code: 1006 }));
    await waitFor(() => expect(sockets[1]?.commands("Join")).toHaveLength(1));
    expect(sockets[1]?.commands("Join")[0]).toMatchObject({
      payload: { display_name: "Bea" },
    });
    expect(JSON.stringify(sockets[1]?.commands("Join"))).not.toContain(
      "placeholder",
    );
  });

  it("sends the remembered name once the room already holds this guest as joined", async () => {
    localStorage.setItem("sharecut.recordName", "Ava Okafor");
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [{ ...guest, consented: true }],
        }),
      }),
    );
    await waitFor(() =>
      expect(sockets[0]?.commands("UpdateName")).toEqual([
        expect.objectContaining({ payload: { display_name: "Ava Okafor" } }),
      ]),
    );
  });

  it("removes the name an older build stored under this link", () => {
    localStorage.setItem("record:guest-tok:name", "Old");
    stubFetch(guestBootstrap);
    renderHook(() => useGuestRoom("guest-tok"));
    expect(localStorage.getItem("record:guest-tok:name")).toBeNull();
  });

  it("sends consent once and moves to the room when it lands", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    await act(async () => {
      result.current.send("Consent", { accepted: true });
    });
    expect(sockets[0]?.commands("Consent")).toHaveLength(1);
    expect(result.current.view).toBe("lobby");
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          participants: [{ ...guest, consented: true }],
        }),
      }),
    );
    await waitFor(() => expect(result.current.view).toBe("room"));
    expect(sockets[0]?.commands("Consent")).toHaveLength(1);
  });

  it("rebuilds every finished take's own clipping from the keeper after a reload", async () => {
    stubFetch(guestBootstrap);
    const sink = new MemorySink();
    for (const takeIndex of [0, 1]) {
      const ids = { sessionId: "room1", participantId: "p_g", takeIndex };
      const wav = keeperWavPath({ ...ids, segmentIndex: 0 });
      await sink.write(wav, new Uint8Array(44));
      await sink.write(
        keeperMetaPath(wav),
        new TextEncoder().encode(
          JSON.stringify({
            ...ids,
            segmentIndex: 0,
            sampleRate: 48_000,
            joinOffsetMs: 0,
            samplesWritten: 4,
            complete: true,
            clippingRegions: [{ startMs: 1000 * (takeIndex + 1), endMs: 3000 }],
          }),
        ),
      );
    }
    vi.mocked(createOpfsSink).mockResolvedValue(sink);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          state: "stopped",
          take_index: 1,
          participants: [{ ...guest, consented: true }],
        }),
      }),
    );
    await waitFor(() =>
      expect(Object.keys(result.current.takeClippings)).toEqual(["0", "1"]),
    );
    expect(result.current.takeClippings[0]?.regions[0]?.startMs).toBe(1000);
    expect(result.current.takeClippings[1]?.regions[0]?.startMs).toBe(2000);
  });

  it("routes a declined guest while the room is recording", async () => {
    stubFetch(guestBootstrap);
    const { result } = renderHook(() => useGuestRoom("guest-tok"));
    await waitFor(() => expect(result.current.me).not.toBeNull());
    act(() =>
      sockets[0]?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          state: "recording",
          take_index: 0,
          participants: [{ ...guest, consented: false }],
        }),
      }),
    );
    await waitFor(() => expect(result.current.view).toBe("declined"));
  });

  describe("declining before the room answers", () => {
    const consents = (socket: FakeSocket | undefined) =>
      socket
        ?.commands("Consent")
        .map(
          (row) =>
            (row as { payload?: { accepted?: boolean } }).payload?.accepted,
        );
    // A page that can't hear the encrypted room says so on its own clock (#6557).
    const commandOrder = (socket: FakeSocket) =>
      socket.sent
        .map(
          (row) => (JSON.parse(row) as { command_type: string }).command_type,
        )
        .filter((command) => command !== "E2ee");
    const hello = (
      socket: FakeSocket | undefined,
      consented: boolean | null = null,
      state = "lobby",
    ) => {
      socket?.emit({ type: "Echo", participant_id: "p_g", lease: "lease-1" });
      socket?.emit({
        type: "Snapshot",
        snapshot: snapshotOf({
          state,
          take_index: state === "lobby" ? -1 : 0,
          participants: [{ ...guest, consented }],
        }),
      });
    };
    const heldRoom = async () => {
      holdOpen = true;
      stubSocket("silent");
      stubFetch(guestBootstrap);
      const view = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      return view;
    };

    it("is declined with no socket and no snapshot, and the microphone stays off", async () => {
      const { result } = await heldRoom();
      expect(result.current.consented).toBeNull();
      act(() => result.current.declineHere());
      expect(result.current.consented).toBe(false);
      expect(result.current.me).toBeNull();
      act(() => result.current.mic.request());
      expect(getUserMedia).not.toHaveBeenCalled();
      expect(result.current.mic.status).toBe("idle");
      expect(sockets[0]?.sent).toEqual([]);
    });

    it("releases a granted microphone on the same render", async () => {
      const { result } = await heldRoom();
      act(() => result.current.mic.request());
      await waitFor(() => expect(result.current.mic.stream).not.toBeNull());
      const stream = result.current.mic.stream as MediaStream;
      act(() => result.current.declineHere());
      expect(result.current.mic.stream).toBeNull();
      expect(first(stream.getTracks()).stop).toHaveBeenCalled();
    });

    it("sends Consent false once, after Join, and only once the Echo has come", async () => {
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      expect(commandOrder(first(sockets))).toEqual(["Join"]);
      act(() => hello(sockets[0]));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      expect(commandOrder(first(sockets))).toEqual(["Join", "Consent"]);
    });

    it("tells the host, once joined, that a link without keys can't hear the room (#6557)", async () => {
      await heldRoom();
      act(() => sockets[0]?.onopen?.());
      expect(first(sockets).commands("E2ee")).toEqual([]);
      act(() => hello(sockets[0]));
      await waitFor(() =>
        expect(
          first(sockets)
            .commands("E2ee")
            .map((row) => (row as { payload?: unknown }).payload),
        ).toEqual([{ kind: "cant", reason: "no-link-keys" }]),
      );
    });

    it("tells the host, once joined, when its browser refused to encrypt a track (#6557)", async () => {
      // A link with the room's keys, in a browser that passes the check.
      const key = "A".repeat(43);
      window.history.replaceState(null, "", `#e2ee=${key}.${key}`);
      frameE2ee.mode = "script";
      let refused = false;
      vi.mocked(useRecordMonitor).mockImplementation(
        () =>
          ({ ...idleMonitor(), refused }) as unknown as ReturnType<
            typeof useRecordMonitor
          >,
      );
      try {
        const { rerender } = await heldRoom();
        act(() => sockets[0]?.onopen?.());
        act(() => hello(sockets[0]));
        const cants = () =>
          first(sockets)
            .commands("E2ee")
            .map((row) => (row as { payload?: unknown }).payload);
        await waitFor(() =>
          expect(
            vi.mocked(useRecordMonitor).mock.calls.at(-1)?.[0].e2ee,
          ).toBeTruthy(),
        );
        expect(cants()).toEqual([]);
        // The monitor met a refusal: the host hears of it.
        refused = true;
        rerender();
        await waitFor(() =>
          expect(cants()).toEqual([{ kind: "cant", reason: "encrypt-failed" }]),
        );
      } finally {
        vi.mocked(useRecordMonitor).mockImplementation(
          idleMonitor as unknown as typeof useRecordMonitor,
        );
        frameE2ee.mode = undefined;
        window.history.replaceState(null, "", "#");
      }
    });

    it("sends nothing more once the room shows the decline, however many snapshots follow", async () => {
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0]));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      for (let n = 0; n < 3; n += 1) {
        act(() =>
          sockets[0]?.emit({
            type: "Snapshot",
            snapshot: snapshotOf({
              participants: [{ ...guest, consented: false }],
            }),
          }),
        );
      }
      expect(consents(sockets[0])).toEqual([false]);
      expect(result.current.consented).toBe(false);
    });

    it("sends it again after a lobby reconnect cleared the room's copy, and stays declined throughout", async () => {
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0]));
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            participants: [{ ...guest, consented: false }],
          }),
        }),
      );
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      holdOpen = false;
      act(() => sockets[0]?.onclose?.({ code: 1006 }));
      expect(result.current.consented).toBe(false);
      await waitFor(() => expect(sockets).toHaveLength(2));
      await waitFor(() =>
        expect(commandOrder(sockets[1] as FakeSocket)).toEqual(["Join"]),
      );
      expect(consents(sockets[1])).toEqual([]);
      act(() => hello(sockets[1], null));
      await waitFor(() => expect(consents(sockets[1])).toEqual([false]));
      expect(result.current.consented).toBe(false);
    });

    it("does not send it again after a reconnect in a live take, where the room keeps the decline", async () => {
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0]));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            state: "recording",
            take_index: 0,
            participants: [{ ...guest, consented: false }],
          }),
        }),
      );
      holdOpen = false;
      act(() => sockets[0]?.onclose?.({ code: 1006 }));
      await waitFor(() => expect(sockets).toHaveLength(2));
      await waitFor(() => expect(sockets[1]?.commands("Join")).toHaveLength(1));
      act(() => hello(sockets[1], false, "recording"));
      expect(consents(sockets[1])).toEqual([]);
      expect(result.current.consented).toBe(false);
    });

    it.each([
      ["paused", false, []],
      ["stopped", null, [false]],
    ] as const)(
      "after a reconnect in a %s room, sends again exactly when the room's copy is gone",
      async (state, roomHolds, resent) => {
        const { result } = await heldRoom();
        act(() => result.current.declineHere());
        act(() => sockets[0]?.onopen?.());
        act(() => hello(sockets[0], null, state));
        await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
        act(() =>
          sockets[0]?.emit({
            type: "Snapshot",
            snapshot: snapshotOf({
              state,
              take_index: 0,
              participants: [{ ...guest, consented: false }],
            }),
          }),
        );
        holdOpen = false;
        act(() => sockets[0]?.onclose?.({ code: 1006 }));
        await waitFor(() => expect(sockets).toHaveLength(2));
        await waitFor(() =>
          expect(sockets[1]?.commands("Join")).toHaveLength(1),
        );
        act(() => hello(sockets[1], roomHolds, state));
        await waitFor(() => expect(consents(sockets[1])).toEqual(resent));
        expect(result.current.consented).toBe(false);
      },
    );

    it("drops the decline when Join recording clears it before the socket opens", async () => {
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => result.current.clearDecline());
      expect(result.current.consented).toBeNull();
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0]));
      await waitFor(() => expect(result.current.me).not.toBeNull());
      expect(consents(sockets[0])).toEqual([]);
    });

    it("never sends a second false after Join recording, even once the room echoes true", async () => {
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0]));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            participants: [{ ...guest, consented: false }],
          }),
        }),
      );
      act(() => result.current.clearDecline());
      act(() => {
        result.current.send("Consent", { accepted: true });
      });
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            participants: [{ ...guest, consented: true }],
          }),
        }),
      );
      await waitFor(() => expect(result.current.consented).toBe(true));
      expect(consents(sockets[0])).toEqual([false, true]);
    });

    it("sends a decline queued while Consent true is in flight", async () => {
      const { result } = await heldRoom();
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(result.current.me?.consented).toBe(true));
      act(() => result.current.declineHere());
      expect(result.current.consented).toBe(false);
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
    });

    it("sends nothing from a reconnect whose Join the room has not answered, though the old identity is still held", async () => {
      const { result } = await heldRoom();
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0]));
      await waitFor(() => expect(result.current.me).not.toBeNull());
      act(() => result.current.declineHere());
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      holdOpen = false;
      act(() => sockets[0]?.onclose?.({ code: 1006 }));
      await waitFor(() => expect(sockets).toHaveLength(2));
      await waitFor(() => expect(sockets[1]?.commands("Join")).toHaveLength(1));
      expect(result.current.me).not.toBeNull();
      expect(result.current.connected).toBe(true);
      expect(consents(sockets[1])).toEqual([]);
    });

    it("sends nothing when the room is full", async () => {
      holdOpen = true;
      stubSocket("full");
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      await waitFor(() => expect(result.current.error).toBe("room_full"));
      expect(consents(sockets[0])).toEqual([]);
    });

    it("sends nothing for a producer", async () => {
      holdOpen = true;
      stubSocket("silent");
      stubFetch(producerBootstrap);
      const { result } = renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(result.current.producer).toBe(true));
      act(() => result.current.declineHere());
      expect(sockets.flatMap((socket) => socket.commands("Consent"))).toEqual(
        [],
      );
    });

    it("discards a room-tone capture in flight when a decline is queued", async () => {
      holdOpen = true;
      stubSocket("silent");
      stubFetch({
        ...guestBootstrap,
        build: { capture: false, monitor: false, upload: true },
      });
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(result.current.me?.consented).toBe(true));
      act(() => result.current.mic.request());
      await waitFor(() => expect(result.current.mic.stream).not.toBeNull());
      await waitFor(() =>
        expect(result.current.roomTone.captureReady).toBe(true),
      );
      act(() => result.current.roomTone.record());
      expect(result.current.roomTone.status).toBe("capturing");
      act(() => result.current.declineHere());
      await waitFor(() => expect(result.current.roomTone.status).toBe("idle"));
    });

    it("leave ends keeper capture, so its open file waits for no more word from the room", async () => {
      holdOpen = true;
      stubSocket("silent");
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      const enabled = () =>
        vi.mocked(useKeeperCapture).mock.lastCall?.[0].enabled;
      await waitFor(() => expect(enabled()).toBe(true));
      act(() => result.current.leave());
      expect(enabled()).toBe(false);
    });

    it("switches keeper capture, the monitor stream, upload and room tone off while a decline is queued over a room that still holds true", async () => {
      holdOpen = true;
      stubSocket("silent");
      stubFetch({
        ...guestBootstrap,
        build: { capture: true, monitor: true, upload: true },
      });
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(result.current.me?.consented).toBe(true));
      act(() => result.current.mic.request());
      await waitFor(() => expect(result.current.mic.stream).not.toBeNull());
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      const last = <T extends (...args: never[]) => unknown>(hook: T) =>
        vi.mocked(hook).mock.calls.at(-1)?.[0] as Parameters<T>[0];
      expect(last(useKeeperCapture)).toMatchObject({
        enabled: true,
        consented: true,
      });
      expect(last(useRecordMonitor).localStream).not.toBeNull();
      expect(last(useRecordUpload)).toMatchObject({
        enabled: true,
        captureExpected: true,
      });
      expect(last(useRoomToneCapture).canUpload).toBe(true);
      act(() => result.current.declineHere());
      expect(result.current.me?.consented).toBe(true);
      expect(last(useKeeperCapture)).toMatchObject({
        enabled: false,
        consented: false,
      });
      expect(last(useRecordMonitor).localStream).toBeNull();
      expect(last(useRecordUpload)).toMatchObject({
        enabled: false,
        captureExpected: false,
      });
      expect(last(useRoomToneCapture).canUpload).toBe(false);
    });

    it("keeps the typed name off the device and the room while a decline is queued over a room that holds true", async () => {
      const { result } = await heldRoom();
      act(() => result.current.setName("Bea"));
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(result.current.me?.consented).toBe(true));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      expect(localStorage.getItem("sharecut.recordName")).toBeNull();
    });

    it("keeps a remembered name off the room while a decline is queued over a room that holds true", async () => {
      localStorage.setItem("sharecut.recordName", "Ava Okafor");
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(result.current.me?.consented).toBe(true));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      expect(sockets[0]?.commands("UpdateName")).toHaveLength(0);
    });

    it("keeps a remembered name out of the next Join while a decline is queued over a room that holds true", async () => {
      localStorage.setItem("sharecut.recordName", "Ava Okafor");
      const { result } = await heldRoom();
      act(() => result.current.declineHere());
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], true));
      await waitFor(() => expect(consents(sockets[0])).toEqual([false]));
      holdOpen = false;
      act(() => sockets[0]?.onclose?.({ code: 1006 }));
      await waitFor(() => expect(sockets).toHaveLength(2));
      await waitFor(() => expect(sockets[1]?.commands("Join")).toHaveLength(1));
      expect(
        (
          sockets[1]?.commands("Join")[0] as {
            payload: { display_name: string };
          }
        ).payload.display_name,
      ).toBe("Guest");
    });

    it("routes a decline made while a take is on to the declined view before the room has heard it", async () => {
      const { result } = await heldRoom();
      act(() => sockets[0]?.onopen?.());
      act(() => hello(sockets[0], null, "recording"));
      await waitFor(() => expect(result.current.me).not.toBeNull());
      act(() => result.current.declineHere());
      expect(result.current.view).toBe("declined");
    });
  });

  describe("storage preflight", () => {
    it("blocks on a failed sink and retries", async () => {
      vi.mocked(createOpfsSink).mockRejectedValueOnce(new Error("quota"));
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(UPLOAD_SINK_ERROR_COPY),
      );
      expect(result.current.sink).toBeNull();
      expect(result.current.storageRequired).toBe(true);
      act(() => result.current.retryStorage());
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      expect(createOpfsSink).toHaveBeenCalledTimes(2);
      expect(result.current.sinkError).toBeNull();
    });

    it("reads the device as unreadable while its storage cannot be opened, and not otherwise", async () => {
      const opening = deferred<MemorySink>();
      vi.mocked(createOpfsSink).mockReturnValueOnce(opening.promise);
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(createOpfsSink).toHaveBeenCalledTimes(1));
      expect(result.current.localUnreadable).toBe(false);
      await act(async () => opening.reject(new Error("quota")));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(UPLOAD_SINK_ERROR_COPY),
      );
      expect(result.current.localUnreadable).toBe(true);
      act(() => result.current.retryStorage());
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      expect(result.current.localUnreadable).toBe(false);
    });

    it.each(["resolve", "reject"])(
      "retires an old storage initialization after retry on late %s",
      async (settlement) => {
        const old = deferred<MemorySink>();
        const fresh = deferred<MemorySink>();
        vi.mocked(createOpfsSink)
          .mockReturnValueOnce(old.promise)
          .mockReturnValueOnce(fresh.promise);
        stubFetch(guestBootstrap);
        const { result } = renderHook(() => useGuestRoom("guest-tok"));
        await waitFor(() => expect(createOpfsSink).toHaveBeenCalledTimes(1));
        act(() => result.current.retryStorage());
        await waitFor(() => expect(createOpfsSink).toHaveBeenCalledTimes(2));
        const accepted = new MemorySink();
        await act(async () => fresh.resolve(accepted));
        await waitFor(() => expect(result.current.sink).toBe(accepted));
        await act(async () => {
          if (settlement === "resolve") old.resolve(new MemorySink());
          else old.reject(new OpfsUnavailableError());
        });
        expect(result.current.sink).toBe(accepted);
        expect(result.current.sinkError).toBeNull();
        expect(getUserMedia).not.toHaveBeenCalled();
      },
    );

    it.each(["resolve", "reject"])(
      "retires storage eligibility on a producer transition before late %s",
      async (settlement) => {
        const old = deferred<MemorySink>();
        vi.mocked(createOpfsSink).mockReturnValueOnce(old.promise);
        vi.stubGlobal(
          "fetch",
          vi.fn(
            async (input: RequestInfo | URL) =>
              new Response(
                JSON.stringify(
                  urlOf(input).includes("/prod-tok/")
                    ? producerBootstrap
                    : guestBootstrap,
                ),
                { status: 200 },
              ),
          ),
        );
        const { result, rerender } = renderHook(
          ({ token }) => useGuestRoom(token),
          { initialProps: { token: "guest-tok" } },
        );
        await waitFor(() => expect(createOpfsSink).toHaveBeenCalledTimes(1));
        rerender({ token: "prod-tok" });
        await waitFor(() => expect(result.current.producer).toBe(true));
        await act(async () => {
          if (settlement === "resolve") old.resolve(new MemorySink());
          else old.reject(new OpfsUnavailableError());
        });
        expect(result.current.sink).toBeNull();
        expect(result.current.sinkError).toBeNull();
        expect(createOpfsSink).toHaveBeenCalledTimes(1);
        expect(getUserMedia).not.toHaveBeenCalled();
      },
    );

    it("stays pending while the preflight runs", async () => {
      vi.mocked(createOpfsSink).mockImplementationOnce(
        () => new Promise(() => undefined),
      );
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(createOpfsSink).toHaveBeenCalledOnce());
      expect(result.current.sink).toBeNull();
      expect(result.current.sinkError).toBeNull();
    });

    it("opens storage on handles without createWritable when the sync writer works", async () => {
      const fs = createFakeSyncOpfs();
      vi.stubGlobal("navigator", {
        mediaDevices: { getUserMedia, enumerateDevices: vi.fn(async () => []) },
        storage: fs.storage,
      });
      const real =
        await vi.importActual<typeof import("./keeper/store")>(
          "./keeper/store",
        );
      vi.mocked(createOpfsSink).mockImplementationOnce((options) =>
        real.createOpfsSink({
          ...options,
          syncWriter: loopbackSyncWriter(fs) as unknown as SyncWriterClient,
        }),
      );
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      expect(result.current.sinkError).toBeNull();
    });

    it("shows the retryable copy for a transient writer failure without createWritable and then recovers", async () => {
      const fs = createFakeSyncOpfs();
      vi.stubGlobal("navigator", {
        mediaDevices: { getUserMedia, enumerateDevices: vi.fn(async () => []) },
        storage: fs.storage,
      });
      const real =
        await vi.importActual<typeof import("./keeper/store")>(
          "./keeper/store",
        );
      const loopback = loopbackSyncWriter(fs);
      let calls = 0;
      const writer = {
        ...loopback,
        probe: async (path: string) => {
          calls += 1;
          if (calls === 1) {
            throw new SyncWriterUnavailableError("failed");
          }
          await loopback.probe(path);
        },
      } as unknown as SyncWriterClient;
      vi.mocked(createOpfsSink).mockImplementation((options) =>
        real.createOpfsSink({ ...options, syncWriter: writer }),
      );
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(UPLOAD_SINK_ERROR_COPY),
      );
      act(() => result.current.retryStorage());
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      expect(result.current.sinkError).toBeNull();
    });

    it("tells the room this device cannot store a recording, so host Start is not held", async () => {
      vi.mocked(createOpfsSink).mockRejectedValue(new OpfsUnavailableError());
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(OPFS_UNAVAILABLE_COPY),
      );
      await waitFor(() =>
        expect(first(sockets)?.commands("StorageBlocked")).toHaveLength(1),
      );
      expect(first(sockets)?.commands("StorageBlocked")[0]).toMatchObject({
        payload: { blocked: true },
      });
    });

    it("reports any failed preflight, so the guest does not hold Start while they cannot Join", async () => {
      vi.mocked(createOpfsSink).mockRejectedValue(new Error("quota"));
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(UPLOAD_SINK_ERROR_COPY),
      );
      await waitFor(() =>
        expect(first(sockets)?.commands("StorageBlocked")).toHaveLength(1),
      );
      expect(first(sockets)?.commands("StorageBlocked")[0]).toMatchObject({
        payload: { blocked: true },
      });
    });

    it("reports storage refused by the browser as blocked, then clears it after a Retry that works", async () => {
      const fs = createFakeSyncOpfs();
      const refused = vi.fn(async () => {
        throw new DOMException("denied", "SecurityError");
      });
      vi.stubGlobal("navigator", {
        mediaDevices: { getUserMedia, enumerateDevices: vi.fn(async () => []) },
        storage: { getDirectory: refused },
      });
      const real =
        await vi.importActual<typeof import("./keeper/store")>(
          "./keeper/store",
        );
      vi.mocked(createOpfsSink).mockImplementation((options) =>
        real.createOpfsSink({
          ...options,
          syncWriter: loopbackSyncWriter(fs) as unknown as SyncWriterClient,
        }),
      );
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(UPLOAD_SINK_ERROR_COPY),
      );
      await waitFor(() =>
        expect(first(sockets)?.commands("StorageBlocked")).toEqual([
          expect.objectContaining({ payload: { blocked: true } }),
        ]),
      );
      act(() =>
        first(sockets)?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            participants: [{ ...guest, storage_blocked: true }],
          }),
        }),
      );
      vi.stubGlobal("navigator", {
        mediaDevices: { getUserMedia, enumerateDevices: vi.fn(async () => []) },
        storage: fs.storage,
      });
      act(() => result.current.retryStorage());
      await waitFor(() => expect(result.current.sink).not.toBeNull());
      await waitFor(() =>
        expect(first(sockets)?.commands("StorageBlocked")).toEqual([
          expect.objectContaining({ payload: { blocked: true } }),
          expect.objectContaining({ payload: { blocked: false } }),
        ]),
      );
      expect(refused).toHaveBeenCalledOnce();
    });

    it("never reports storage for a producer, even against a stale echo", async () => {
      vi.mocked(createOpfsSink).mockRejectedValue(new OpfsUnavailableError());
      joinedAs = { role: "producer", storage_blocked: true };
      stubFetch(producerBootstrap);
      const { result } = renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(result.current.producer).toBe(true));
      act(() => result.current.setProducerJoined(true));
      await waitFor(() =>
        expect(first(sockets)?.commands("Join")).toHaveLength(1),
      );
      await waitFor(() => expect(result.current.me).not.toBeNull());
      expect(result.current.me?.storage_blocked).toBe(true);
      expect(createOpfsSink).not.toHaveBeenCalled();
      expect(first(sockets)?.commands("StorageBlocked")).toEqual([]);
    });

    it("names a missing storage API", async () => {
      vi.mocked(createOpfsSink).mockRejectedValueOnce(
        new OpfsUnavailableError(),
      );
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() =>
        expect(result.current.sinkError).toBe(OPFS_UNAVAILABLE_COPY),
      );
    });

    it("preflights for room-tone upload without keeper capture", async () => {
      stubFetch({
        ...guestBootstrap,
        build: { capture: false, monitor: false, upload: true },
      });
      renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(createOpfsSink).toHaveBeenCalledOnce());
    });

    it("skips storage when neither capture nor upload is built", async () => {
      stubFetch({
        ...guestBootstrap,
        build: { capture: false, monitor: false, upload: false },
      });
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.bootstrap).not.toBeNull());
      expect(result.current.storageRequired).toBe(false);
      expect(createOpfsSink).not.toHaveBeenCalled();
    });
  });

  describe("room tone", () => {
    it("cancels a capture in flight when a take starts", async () => {
      stubFetch({
        ...guestBootstrap,
        build: { capture: false, monitor: false, upload: true },
      });
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.me).not.toBeNull());
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            participants: [{ ...guest, consented: true }],
          }),
        }),
      );
      act(() => result.current.mic.request());
      await waitFor(() => expect(result.current.mic.stream).not.toBeNull());
      await waitFor(() =>
        expect(result.current.roomTone.captureReady).toBe(true),
      );
      act(() => result.current.roomTone.record());
      expect(result.current.roomTone.status).toBe("capturing");
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            state: "recording",
            take_index: 0,
            participants: [{ ...guest, consented: true }],
          }),
        }),
      );
      await waitFor(() => expect(result.current.roomTone.status).toBe("idle"));
    });
  });

  describe("producer", () => {
    it("is listen-only: no mic, no sink, one silent look at the room until joined", async () => {
      stubFetch(producerBootstrap);
      const { result } = renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(result.current.producer).toBe(true));
      await waitFor(() => expect(sockets).toHaveLength(1));
      const looking = new URL(first(socketUrls));
      expect(looking.searchParams.get("observe")).toBe("1");
      expect(looking.searchParams.has("name")).toBe(false);
      expect(sockets[0]?.sent).toEqual([]);
      expect(result.current.socketMode).toBe("watch");
      expect(createOpfsSink).not.toHaveBeenCalled();
      expect(getUserMedia).not.toHaveBeenCalled();
      expect(result.current.view).toBe("lobby");
      act(() => result.current.setName("Rosa"));
      expect(localStorage.getItem("sharecut.recordName")).toBeNull();
      act(() => result.current.setProducerJoined(true));
      await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
      expect(sockets).toHaveLength(1);
      expect(result.current.socketMode).toBe("join");
      expect(localStorage.getItem("sharecut.recordName")).toBe("Rosa");
      expect(result.current.uploadTransport).toBeNull();
      expect(sockets[0]?.commands("HeadphonesAck")).toHaveLength(0);
    });

    it("never answers a decline from a look at the room, whatever the socket delivers", async () => {
      stubFetch(producerBootstrap);
      const { result } = renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(result.current.socketMode).toBe("watch"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => sockets[0]?.emit({ type: "Snapshot", snapshot: snapshotOf() }));
      await waitFor(() => expect(result.current.connected).toBe(true));
      act(() => result.current.declineHere());
      act(() =>
        sockets[0]?.emit({ type: "Echo", participant_id: "p_g", lease: "l" }),
      );
      await act(async () => undefined);
      expect(sockets[0]?.sent).toEqual([]);
    });

    it("ends the look on Not now and looks again when the sheet comes back", async () => {
      stubFetch(producerBootstrap);
      const { result } = renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(result.current.socketMode).toBe("watch"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => result.current.setProducerDismissed(true));
      expect(result.current.socketMode).toBe("off");
      expect(sockets[0]?.closed).toBe(true);
      act(() => result.current.setProducerDismissed(false));
      await waitFor(() => expect(sockets).toHaveLength(2));
      expect(new URL(at(socketUrls, 1)).searchParams.get("observe")).toBe("1");
    });
  });

  describe("the M key", () => {
    const press = () => {
      const event = new KeyboardEvent("keydown", {
        key: "m",
        bubbles: true,
        cancelable: true,
      });
      act(() => {
        window.dispatchEvent(event);
      });
      return event;
    };
    const recording = (participants: unknown[]) =>
      snapshotOf({
        state: "recording",
        take_index: 0,
        recording_ms: 1000,
        participants: participants as (typeof guest)[],
      });

    it("is left alone on a producer page that has not joined", async () => {
      stubFetch(producerBootstrap);
      renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: recording([{ ...guest, consented: true }]),
        }),
      );
      expect(press().defaultPrevented).toBe(false);
      expect(sockets[0]?.commands("Comment")).toHaveLength(0);
    });

    it("drops a marker once the producer is in the room", async () => {
      stubFetch(producerBootstrap);
      const { result } = renderHook(() => useGuestRoom("prod-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => result.current.setProducerJoined(true));
      await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
      act(() => {
        sockets[0]?.emit({ type: "Echo", participant_id: "p_g", lease: "l" });
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: recording([
            { ...guest, role: "producer", consented: null },
          ]),
        });
      });
      await waitFor(() => expect(result.current.me).not.toBeNull());
      expect(press().defaultPrevented).toBe(true);
      expect(sockets[0]?.commands("Comment")).toHaveLength(1);
    });
  });

  describe("requestedRecordMode", () => {
    const base = {
      bootstrapped: true,
      producer: false,
      producerJoined: false,
      producerDismissed: false,
      left: false,
    };
    it.each([
      ["a guest", {}, "join"],
      ["a producer before the press", { producer: true }, "watch"],
      [
        "a producer who pressed Join to listen",
        { producer: true, producerJoined: true },
        "join",
      ],
      [
        "a producer who pressed Not now",
        { producer: true, producerDismissed: true },
        "off",
      ],
      ["a page that was left", { left: true }, "off"],
      ["a page with no room code yet", { bootstrapped: false }, "off"],
    ] as const)("is %s", (_who, patch, mode) => {
      expect(requestedRecordMode({ ...base, ...patch })).toBe(mode);
    });
  });

  describe("terminal states", () => {
    it("routes room_full to the full view without a mic prompt", async () => {
      stubFetch(guestBootstrap);
      stubSocket("full");
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.view).toBe("full"));
      expect(result.current.accessEnded).toBe(false);
      act(() => result.current.mic.request());
      await act(async () => undefined);
      expect(getUserMedia).not.toHaveBeenCalled();
    });

    it("flags ended access on close 4403", async () => {
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => sockets[0]?.onclose?.({ code: 4403 }));
      await waitFor(() => expect(result.current.accessEnded).toBe(true));
      expect(result.current.inviteClosed).toBe(false);
    });

    it("flags a closed invite link", async () => {
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(sockets).toHaveLength(1));
      act(() => sockets[0]?.emit({ type: "Error", code: "invite_closed" }));
      await waitFor(() => expect(result.current.accessEnded).toBe(true));
      expect(result.current.inviteClosed).toBe(true);
    });

    it("keeps a non-terminal error dismissible", async () => {
      stubFetch(guestBootstrap);
      const { result } = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(result.current.me).not.toBeNull());
      act(() => sockets[0]?.emit({ type: "Error", code: "invalid_state" }));
      await waitFor(() => expect(result.current.error).toBe("invalid_state"));
      expect(result.current.accessEnded).toBe(false);
      act(() => result.current.clearError());
      expect(result.current.error).toBeNull();
    });
  });

  describe("a removed guest whose recordings the host refused", () => {
    const refusal = (code: string) =>
      new Response("{}", {
        status: 403,
        headers: { "X-Sharecut-Error-Code": code },
      });

    async function removedPage(
      withSnapshot: boolean,
      device: "audio" | "video" | "nothing" = "audio",
      code = "record_removed_refused",
    ) {
      stubFetch(guestBootstrap, (async (_input, init) => {
        if (init?.method === "POST") return new Response("", { status: 500 });
        return refusal(code);
      }) as typeof fetch);
      const sink = new MemorySink();
      if (device === "audio") {
        await seedKeeper(sink, { sessionId: "room1", participantId: "p_g" });
      }
      vi.mocked(createOpfsSink).mockResolvedValue(sink);
      vi.mocked(loadRecordParticipant).mockResolvedValue({
        participant_id: "p_g",
        lease: "saved",
      });
      // A reloaded page is answered participant_removed to its Join, before any snapshot.
      if (!withSnapshot) stubSocket("silent");
      else joinedAs = { consented: true };
      render(<GuestRoomApp token="guest-tok" />);
      await waitFor(() => expect(sockets).toHaveLength(1));
      await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
      act(() =>
        sockets[0]?.emit({ type: "Error", code: "participant_removed" }),
      );
      act(() => sockets[0]?.onclose?.({ code: 4403 }));
      return sink;
    }

    it.each([
      ["at the removal", true],
      ["after a reload", false],
    ])("says so and offers their copy %s", async (_when, withSnapshot) => {
      await removedPage(withSnapshot);

      expect(
        await screen.findByRole("heading", { name: "The host removed you" }),
      ).toBeInTheDocument();
      expect(
        screen.getByText(
          "The host isn't accepting more recordings from you. Your copy stays in this browser. You can save it to your device.",
        ),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Save my recording" }),
      ).toBeEnabled();
      expect(screen.queryByText(/recovery link/)).toBeNull();
      expect(saveRecordParticipant).toHaveBeenCalledWith("guest-tok", {
        participant_id: "p_g",
        lease: "saved",
        removed: true,
        refused: true,
      });
      await expectNoA11yViolations(document.body);
    });

    it.each([
      ["at the removal", true],
      ["after a reload", false],
    ])(
      "tells a removed guest who recorded nothing only that, %s",
      async (_when, withSnapshot) => {
        await removedPage(withSnapshot, "nothing", "invalid_lease");

        expect(
          await screen.findByRole("heading", { name: "The host removed you" }),
        ).toBeInTheDocument();
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 100));
        });
        expect(screen.queryByText(/can't send/)).toBeNull();
        expect(screen.queryByText(/recording/i)).toBeNull();
        expect(
          screen.queryByRole("button", { name: "Save my recording" }),
        ).toBeNull();
      },
    );

    it("offers the video copy to a reloaded page whose device holds no audio", async () => {
      const fs = createFakeSyncOpfs();
      const piece = "Sharecut Recordings/room1/0/p_g/video-0";
      fs.seed(`${piece}.mp4`, new Uint8Array(8));
      fs.seed(
        `${piece}.json`,
        new TextEncoder().encode(
          JSON.stringify({
            v: 1,
            take: 0,
            segment: 0,
            rung: "1080p30",
            startSec: 0,
            state: "sealed",
            bytes: 8,
            durationSec: 2,
            sha256: "a".repeat(64),
          }),
        ),
      );
      Object.defineProperties(navigator, {
        storage: {
          configurable: true,
          value: { getDirectory: async () => fs.root },
        },
        locks: { configurable: true, value: commandLocks() },
      });
      try {
        await removedPage(false, "video");

        expect(
          await screen.findByRole("button", {
            name: "Save a copy of take 1, part 1",
          }),
        ).toBeInTheDocument();
        expect(
          screen.getByText(
            "The host isn't accepting more recordings from you. Your video stays in this browser. You can save a copy of each part below.",
          ),
        ).toBeInTheDocument();
        expect(
          screen.queryByRole("button", { name: "Save my recording" }),
        ).toBeNull();
      } finally {
        Reflect.deleteProperty(navigator, "storage");
        Reflect.deleteProperty(navigator, "locks");
      }
    });
  });

  describe("a 4403 close", () => {
    const refused = () => new Response("{}", { status: 403 });
    const granted = () =>
      new Response(
        JSON.stringify({
          session_id: "room1",
          segments: [],
          removed_send: {
            expires_wall_ms: Number.MAX_SAFE_INTEGER,
            takes: [
              {
                take_index: 0,
                limit_ms: 9_000,
                total_ms: 9_000,
                cut_running: true,
                pauses: [],
              },
            ],
            discarded_takes: [],
          },
        }),
        { status: 200 },
      );

    it.each([
      ["keeps the recovery notice after an ended room", false, refused, true],
      ["hides it from a guest told they were removed", true, refused, false],
      ["hides it once the host grants a send", false, granted, false],
    ])("%s", async (_name, told, status, noticeShown) => {
      const statusReads = vi.fn();
      stubFetch(guestBootstrap, (async (_input, init) => {
        if (init?.method === "POST") return new Response("", { status: 500 });
        statusReads();
        return status();
      }) as typeof fetch);
      const sink = new MemorySink();
      await seedKeeper(sink, { sessionId: "room1", participantId: "p_g" });
      vi.mocked(createOpfsSink).mockResolvedValue(sink);
      joinedAs = { consented: true };
      render(<GuestRoomApp token="guest-tok" />);
      await waitFor(() => expect(sockets).toHaveLength(1));
      await waitFor(() => expect(sockets[0]?.commands("Join")).toHaveLength(1));
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            state: "stopped",
            take_index: 0,
            participants: [{ ...guest, consented: true }],
          }),
        }),
      );
      if (told) {
        act(() =>
          sockets[0]?.emit({ type: "Error", code: "participant_removed" }),
        );
      }
      act(() => sockets[0]?.onclose?.({ code: 4403 }));
      await screen.findByRole("button", { name: "Save my recording" });
      await waitFor(() => expect(statusReads).toHaveBeenCalled());
      await waitFor(() =>
        expect(screen.queryByText(/fresh recovery link/) !== null).toBe(
          noticeShown,
        ),
      );
    });
  });

  describe("partial keeper recovery", () => {
    function stubUploadFetch() {
      const puts: string[] = [];
      stubFetch(
        {
          ...guestBootstrap,
          build: { capture: false, monitor: false, upload: true },
        },
        (async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = urlOf(input);
          if (!url.includes("/upload")) {
            return new Response("not found", { status: 404 });
          }
          if (url.endsWith("/upload/presign")) {
            return new Response(JSON.stringify({ mode: "relay" }), {
              status: 200,
            });
          }
          if (init?.method === "POST") {
            puts.push(url);
            return new Response(
              JSON.stringify({
                acked: true,
                take_index: 0,
                participant_id: "p_g",
                segment_index: 0,
                part_seq: 0,
                file_ack: true,
              }),
              { status: 200 },
            );
          }
          return new Response(JSON.stringify({ segments: [] }), {
            status: 200,
          });
        }) as typeof fetch,
      );
      return puts;
    }

    async function renderStopped(sink: MemorySink) {
      vi.mocked(createOpfsSink).mockResolvedValue(sink);
      const hook = renderHook(() => useGuestRoom("guest-tok"));
      await waitFor(() => expect(hook.result.current.me).not.toBeNull());
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            state: "stopped",
            take_index: 0,
            participants: [{ ...guest, consented: true }],
          }),
        }),
      );
      await waitFor(() =>
        expect(hook.result.current.keeperActions.recover).toBeDefined(),
      );
      return hook;
    }

    it("recovers the keeper and lets the upload resume", async () => {
      const puts = stubUploadFetch();
      const sink = new MemorySink();
      const wavPath = await seedPendingKeeper(sink, {
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_g",
      });
      const { result } = await renderStopped(sink);
      await act(async () => result.current.keeperActions.recover?.());
      await waitFor(() =>
        expect(result.current.keeperActions.notice).toMatch(
          /Recovered 1 partial segment/,
        ),
      );
      expect(
        parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)))?.complete,
      ).toBe(true);
      await waitFor(() => expect(puts.length).toBeGreaterThan(0));
    });

    it("recovers after removal without uploading", async () => {
      const puts = stubUploadFetch();
      const sink = new MemorySink();
      await seedPendingKeeper(sink, {
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_g",
      });
      const { result } = await renderStopped(sink);
      act(() => sockets[0]?.onclose?.({ code: 4403 }));
      await waitFor(() => expect(result.current.accessEnded).toBe(true));
      expect(result.current.uploadTransport).toBeNull();
      await waitFor(() => expect(result.current.captureSettled).toBe(true));
      await act(async () => result.current.keeperActions.recover?.());
      await waitFor(() =>
        expect(result.current.keeperActions.notice).toMatch(
          /Recovered 1 partial segment. Download/,
        ),
      );
      expect(result.current.keeperActions.download).toBeDefined();
      expect(puts).toEqual([]);
    });

    it("keeps a failed recovery out of the storage error channel", async () => {
      stubUploadFetch();
      const sink = new MemorySink();
      await seedPendingKeeper(sink, {
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_g",
      });
      sink.rewriteHeader = async () => {
        throw new Error("locked by another tab");
      };
      const { result } = await renderStopped(sink);
      await act(async () => result.current.keeperActions.recover?.());
      await waitFor(() =>
        expect(result.current.keeperActions.error).toMatch(
          /locked by another tab/,
        ),
      );
      expect(result.current.sinkError).toBeNull();
    });

    it("syncs RecoveryPending while stopped with an unsent partial and clears it once Finish saving runs", async () => {
      stubUploadFetch();
      const sink = new MemorySink();
      await seedPendingKeeper(sink, {
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_g",
      });
      const { result } = await renderStopped(sink);
      await waitFor(() =>
        expect(sockets[0]?.commands("RecoveryPending")).toEqual([
          expect.objectContaining({ payload: { pending: true } }),
        ]),
      );
      act(() =>
        sockets[0]?.emit({
          type: "Snapshot",
          snapshot: snapshotOf({
            state: "stopped",
            take_index: 0,
            participants: [
              { ...guest, consented: true, recovery_pending: true },
            ],
          }),
        }),
      );
      await act(async () => result.current.keeperActions.recover?.());
      await waitFor(() =>
        expect(sockets[0]?.commands("RecoveryPending")).toEqual([
          expect.objectContaining({ payload: { pending: true } }),
          expect.objectContaining({ payload: { pending: false } }),
        ]),
      );
    });
  });
});
