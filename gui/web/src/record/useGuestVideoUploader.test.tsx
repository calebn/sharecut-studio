import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeNetwork, type FakePeer, signalFrom } from "../test/directVideo";
import { videoSource } from "../test/videoSend";
import { KEY_WAIT_MS } from "./directVideo/guestSender";
import { directVideoKeys } from "./e2ee/directVideoKeys";
import { VIDEO_UPLOAD_PART_BYTES } from "./keeper/videoUploadPacer";
import { emitRecordSignal, type SignalPayload } from "./monitor/signalBus";
import type { VideoPresignBody } from "./upload/videoHttp";
import { useGuestVideoUploader } from "./useGuestVideoUploader";

type Input = Parameters<typeof useGuestVideoUploader>[0];

const live: Input = {
  token: "tok",
  enabled: true,
  participantId: "p1",
  lease: "first",
  connected: true,
  accessEnded: false,
  hostSince: 1,
  iceServers: [],
  sendSignal: () => true,
  reportLeft: () => undefined,
};

const fetch = vi.fn<typeof globalThis.fetch>();

beforeEach(() => {
  fetch.mockReset();
  fetch.mockImplementation(async () => Response.json({ segments: [] }));
  vi.stubGlobal("fetch", fetch);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  directVideoKeys.clear();
});

const useRoomKey = async (epoch: number) => {
  await directVideoKeys.addRoomKey(epoch, new Uint8Array(32).fill(epoch));
  await directVideoKeys.setSendEpoch(epoch);
};

function mount(input: Partial<Input> = {}) {
  return renderHook((props: Input) => useGuestVideoUploader(props), {
    initialProps: { ...live, ...input },
  });
}

const leaseSent = () =>
  new Headers(fetch.mock.lastCall?.[1]?.headers).get("X-Record-Lease");

const signal = () => new AbortController().signal;

describe("useGuestVideoUploader", () => {
  it("keeps one handler across a new lease, a reconnect and a resume", () => {
    const view = mount();
    const handler = view.result.current.videoUploader!.handler;
    view.rerender({ ...live, lease: "second" });
    expect(view.result.current.videoUploader!.handler).toBe(handler);
    view.rerender({ ...live, connected: false });
    view.rerender(live);
    act(() => view.result.current.resumeVideo());
    expect(view.result.current.videoUploader!.handler).toBe(handler);
    view.rerender({ ...live, token: "other" });
    expect(view.result.current.videoUploader!.handler).not.toBe(handler);
  });

  it("is there on the first render, before the room has echoed", () => {
    const view = mount({ participantId: null, lease: null, connected: false });
    expect(view.result.current.videoUploader).not.toBeNull();
    expect(view.result.current.videoUploader!.wakeKey).toBeNull();
  });

  it("is null when the page sends no video", () => {
    expect(mount({ enabled: false }).result.current.videoUploader).toBeNull();
  });

  it("sends nothing without a lease, and holds the segment", async () => {
    const view = mount({ lease: null });
    const uploader = view.result.current.videoUploader!;
    await expect(uploader.status(signal())).rejects.toThrow(
      "missing its lease",
    );
    await expect(
      uploader.handler(videoSource(0, 0)).step(signal()),
    ).rejects.toMatchObject({ fault: { kind: "hold", scope: "segment" } });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("uses the newest lease on the next request, also while reconnecting", async () => {
    const view = mount();
    const uploader = view.result.current.videoUploader!;
    await uploader.status(signal());
    expect(leaseSent()).toBe("first");
    view.rerender({ ...live, lease: "second", connected: false });
    await uploader.status(signal());
    expect(leaseSent()).toBe("second");
  });

  it("holds video without a room key, and tries again when one comes, not on a new network", async () => {
    vi.useFakeTimers();
    fetch.mockImplementation(async (_url, init) => {
      const body = JSON.parse(init?.body as string) as VideoPresignBody;
      return Response.json({
        mode: "peer",
        state: "open",
        checksum: "sha256",
        part_bytes: VIDEO_UPLOAD_PART_BYTES,
        part_count: 1,
        uploaded: [],
        parts: body.parts.map(({ n }) => ({
          n,
          content_length: 8,
          ticket: "t",
        })),
      });
    });
    const view = mount();
    const key = () => view.result.current.videoUploader!.wakeKey;
    const before = key();
    const held = view.result.current
      .videoUploader!.handler(videoSource(0, 0))
      .step(signal())
      .catch((error: unknown) => error);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    await vi.advanceTimersByTimeAsync(KEY_WAIT_MS);
    expect(await held).toMatchObject({
      fault: { kind: "hold", scope: "room", reason: "no_key" },
    });
    act(() => void window.dispatchEvent(new Event("online")));
    expect(key()).toBe(before);
    await act(() => useRoomKey(1));
    expect(key()).not.toBe(before);
  });

  it("leaves a video held for want of a direct path only for a new network", async () => {
    await useRoomKey(1);
    const net = new FakeNetwork();
    net.route = { local: "relay", remote: "host" };
    vi.stubGlobal("RTCPeerConnection", function (config: RTCConfiguration) {
      return net.create(config);
    });
    fetch.mockImplementation(async (_url, init) => {
      const body = JSON.parse(init?.body as string) as VideoPresignBody;
      return Response.json({
        mode: "peer",
        state: "open",
        checksum: "sha256",
        part_bytes: VIDEO_UPLOAD_PART_BYTES,
        part_count: 1,
        uploaded: [],
        parts: body.parts.map(({ n }) => ({
          n,
          content_length: 8,
          ticket: "t",
        })),
      });
    });
    const sendSignal = vi.fn((payload: SignalPayload) => {
      if (payload.description) {
        const host = net.create({}) as unknown as FakePeer;
        host.ondatachannel = () => undefined;
        queueMicrotask(() =>
          emitRecordSignal(
            signalFrom("p_host", {
              to: "p1",
              purpose: "video",
              connection_id: payload.connection_id,
              description: { type: "answer", sdp: `peer ${String(host.id)}` },
            }),
          ),
        );
      }
      return true;
    });
    const view = mount({ sendSignal });
    const key = () => view.result.current.videoUploader!.wakeKey;
    const before = key();
    act(() => void window.dispatchEvent(new Event("online")));
    expect(key()).toBe(before);

    await expect(
      view.result.current
        .videoUploader!.handler(videoSource(0, 0))
        .step(signal()),
    ).rejects.toMatchObject({
      fault: { kind: "hold", scope: "room", reason: "no_direct" },
    });
    act(() => void window.dispatchEvent(new Event("online")));
    expect(key()).not.toBe(before);
  });

  it("offers again as soon as the host's page is back", async () => {
    await useRoomKey(1);
    const net = new FakeNetwork();
    vi.stubGlobal("RTCPeerConnection", function (config: RTCConfiguration) {
      return net.create(config);
    });
    fetch.mockImplementation(async () =>
      Response.json({
        mode: "peer",
        state: "open",
        checksum: "sha256",
        part_bytes: VIDEO_UPLOAD_PART_BYTES,
        part_count: 1,
        uploaded: [],
        parts: [{ n: 1, content_length: 8, ticket: "t" }],
      }),
    );
    const view = mount();
    const cut = new AbortController();
    const sending = view.result.current
      .videoUploader!.handler(videoSource(0, 0))
      .step(cut.signal)
      .catch(() => undefined);
    await vi.waitFor(() => expect(net.peers).toHaveLength(1));
    view.rerender({ ...live, hostSince: 2 });
    await vi.waitFor(() => expect(net.peers).toHaveLength(2));
    expect(net.peers[0]?.connectionState).toBe("closed");
    cut.abort();
    await sending;
  });

  it("lets go of the direct connection when the page loses the room", async () => {
    await useRoomKey(1);
    const net = new FakeNetwork();
    vi.stubGlobal("RTCPeerConnection", function (config: RTCConfiguration) {
      return net.create(config);
    });
    fetch.mockImplementation(async () =>
      Response.json({
        mode: "peer",
        state: "open",
        checksum: "sha256",
        part_bytes: VIDEO_UPLOAD_PART_BYTES,
        part_count: 1,
        uploaded: [],
        parts: [{ n: 1, content_length: 8, ticket: "t" }],
      }),
    );
    const view = mount();
    const sending = view.result.current
      .videoUploader!.handler(videoSource(0, 0))
      .step(signal());
    const failed = expect(sending).rejects.toMatchObject({
      fault: { kind: "retry" },
    });
    await vi.waitFor(() => expect(net.peers).toHaveLength(1));
    view.rerender({ ...live, connected: false });
    await failed;
    expect(net.peers[0]?.connectionState).toBe("closed");
  });

  it("tries again when the host's page comes back", () => {
    const view = mount();
    const before = view.result.current.videoUploader!.wakeKey;
    view.rerender({ ...live, hostSince: 2 });
    expect(view.result.current.videoUploader!.wakeKey).not.toBe(before);
  });

  it("stops sending once access has ended", async () => {
    const view = mount();
    view.rerender({ ...live, accessEnded: true });
    await expect(
      view.result.current.videoUploader!.status(signal()),
    ).rejects.toThrow("missing its lease");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("wakes the queue only while connected with a lease, and again on resume", () => {
    const view = mount();
    const key = () => view.result.current.videoUploader!.wakeKey;
    const first = key();
    expect(first).not.toBeNull();
    for (const gone of [
      { connected: false },
      { lease: null },
      { participantId: null },
      { accessEnded: true },
    ]) {
      view.rerender({ ...live, ...gone });
      expect(key()).toBeNull();
    }
    view.rerender({ ...live, lease: "second" });
    expect(key()).not.toBe(first);
    view.rerender(live);
    expect(key()).toBe(first);
    act(() => view.result.current.resumeVideo());
    expect(key()).not.toBeNull();
    expect(key()).not.toBe(first);
  });
});
