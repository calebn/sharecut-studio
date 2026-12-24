import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { videoSource } from "../test/videoSend";
import { useGuestVideoUploader } from "./useGuestVideoUploader";

type Input = Parameters<typeof useGuestVideoUploader>[0];

const live: Input = {
  token: "tok",
  enabled: true,
  participantId: "p1",
  lease: "first",
  connected: true,
  accessEnded: false,
};

const fetch = vi.fn<typeof globalThis.fetch>();

beforeEach(() => {
  fetch.mockReset();
  fetch.mockImplementation(async () => Response.json({ segments: [] }));
  vi.stubGlobal("fetch", fetch);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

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
