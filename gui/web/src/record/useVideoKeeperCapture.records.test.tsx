import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs } from "../test/fakeSyncOpfs";
import {
  createCrashableVideoStorage,
  type UseVideoKeeperCaptureOptions,
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
} from "./index";
import type { VideoWriterSink } from "./keeper/videoKeeperRuntime";
import { createMemoryWriterSink } from "./keeper/videoKeeperWriterHelpers";
import { parseVideoSegmentRecord } from "./keeper/videoSegmentRecord";

const GIB = 1024 * 1024 * 1024;
const DIR = "Sharecut Recordings/s1/0/p1";

const adapter: VideoPreflightBrowserAdapter = {
  isNativeApp: () => false,
  probeWorkerMediaStreamTrackProcessor: async () => false,
  hasVideoEncoder: () => true,
  supportsWebCodecsH264: async () => true,
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
  probeOpfsWritable: async () => true,
  estimateStorage: async () => ({ quota: 30 * GIB, usage: GIB }),
  persistStorage: async () => true,
};

type Fs = ReturnType<typeof createFakeSyncOpfs>;

function mount(fs: Fs, extra: Partial<UseVideoKeeperCaptureOptions> = {}) {
  return renderHook(() =>
    useVideoKeeperCapture({
      enabled: true,
      sessionId: "s1",
      participantId: "p1",
      cameraGranted: true,
      adapter,
      opfsRoot: fs.root,
      keepSegmentRecords: true,
      takeClockSec: () => 40,
      ...extra,
    }),
  );
}

type Hook = ReturnType<typeof mount>;

const start = (hook: Hook) =>
  act(async () => {
    await hook.result.current.startRecording();
  });
const stop = (hook: Hook) =>
  act(async () => {
    await hook.result.current.stopRecording();
  });
const push = (hook: Hook, ptsSec: number, durationSec = 2) =>
  act(async () => {
    await hook.result.current.pushFragment({
      data: new Uint8Array([1, 2, 3]),
      durationSec,
      ptsSec,
    });
  });

function record(fs: Fs, segment: number) {
  const bytes = fs.bytes(`${DIR}/video-${String(segment)}.json`);
  return bytes
    ? parseVideoSegmentRecord(new TextDecoder().decode(bytes), segment)
    : null;
}

const jsonFiles = (fs: Fs) =>
  [...fs.files().keys()].filter((path) => path.endsWith(".json"));

const lockFree = (segment: number) =>
  navigator.locks.request(
    `sharecut-video:s1:0:p1:${String(segment)}`,
    { ifAvailable: true },
    (lock) => lock !== null,
  );

function stubLocks() {
  vi.stubGlobal("navigator", { locks: commandLocks() });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useVideoKeeperCapture segment records", () => {
  it("records the segment at open and at seal, holding its lock in between", async () => {
    stubLocks();
    const held: string[] = [];
    const locks = navigator.locks;
    const request = locks.request.bind(locks);
    const released: string[] = [];
    vi.spyOn(locks, "request").mockImplementation(((
      name: string,
      run: () => unknown,
    ) => {
      held.push(name);
      return request(name, {}, async () => {
        await run();
        released.push(name);
      });
    }) as typeof locks.request);
    const fs = createFakeSyncOpfs({ writable: true });
    const hook = mount(fs);

    await start(hook);
    await waitFor(() =>
      expect(record(fs, 0)).toEqual({
        v: 1,
        take: 0,
        segment: 0,
        rung: "1080p30",
        startSec: 40,
        state: "open",
      }),
    );
    expect(held).toEqual(["sharecut-video:s1:0:p1:0"]);
    await push(hook, 2);
    expect(released).toEqual([]);
    await stop(hook);

    await waitFor(() => expect(released).toEqual(held));
    expect(record(fs, 0)).toMatchObject({
      state: "sealed",
      startSec: 40,
      bytes: 3,
      durationSec: 2,
      sha256: expect.stringMatching(/^[0-9a-f]{64}$/),
    });
  });

  it("records a rotated segment with its own start", async () => {
    stubLocks();
    const fs = createFakeSyncOpfs({ writable: true });
    const hook = mount(fs);
    await start(hook);
    await push(hook, 300, 300);

    await waitFor(() =>
      expect(record(fs, 1)).toMatchObject({ state: "open", startSec: 340 }),
    );
    expect(record(fs, 0)).toMatchObject({ state: "sealed", startSec: 40 });
    await push(hook, 302);
    await stop(hook);
    await waitFor(() =>
      expect(record(fs, 1)).toMatchObject({ state: "sealed", startSec: 340 }),
    );
  });

  it("records a camera restart and a remount as new segments with their own starts", async () => {
    stubLocks();
    const fs = createFakeSyncOpfs({ writable: true });
    let clock = 10;
    const takeClockSec = () => clock;
    const first = mount(fs, { takeClockSec });
    await start(first);
    await push(first, 2);
    await stop(first);
    clock = 20;
    await start(first);
    await push(first, 2);
    first.unmount();

    await waitFor(() =>
      expect(record(fs, 1)).toMatchObject({ state: "sealed", startSec: 20 }),
    );
    clock = 30;
    const second = mount(fs, { takeClockSec });
    await start(second);
    await push(second, 2);
    await stop(second);
    await waitFor(() =>
      expect(record(fs, 2)).toMatchObject({ state: "sealed", startSec: 30 }),
    );
    expect(record(fs, 0)).toMatchObject({ state: "sealed", startSec: 10 });
  });

  it("frees the lock of a segment that stops empty, so the next start can record it", async () => {
    stubLocks();
    const fs = createFakeSyncOpfs({ writable: true });
    const hook = mount(fs);
    await start(hook);
    await stop(hook);
    await waitFor(async () => expect(await lockFree(0)).toBe(true));
    expect(record(fs, 0)).toMatchObject({ state: "open" });

    await start(hook);
    await push(hook, 2);
    await stop(hook);
    await waitFor(() =>
      expect(record(fs, 0)).toMatchObject({ state: "sealed" }),
    );
  });

  it("never blocks a fragment on a failing record write or a lock that is never granted", async () => {
    vi.stubGlobal("navigator", {
      locks: { request: () => new Promise(() => undefined) },
    });
    const fs = createFakeSyncOpfs({ writable: true });
    const hook = mount(fs);
    await start(hook);
    await push(hook, 2);
    await push(hook, 4);
    await stop(hook);
    expect(hook.result.current.status?.totalDurableBytes).toBe(6);
    expect(hook.result.current.error).toBeNull();

    vi.stubGlobal("navigator", {
      locks: { request: () => Promise.reject(new Error("denied")) },
    });
    const failing = createFakeSyncOpfs({ writable: true });
    failing.inject({
      path: `${DIR}/video-0.json`,
      op: "writable.close",
      survive: true,
    });
    const other = mount(failing);
    await start(other);
    await push(other, 2);
    await stop(other);
    expect(other.result.current.error).toBeNull();
    await waitFor(() =>
      expect(record(failing, 0)).toMatchObject({ state: "sealed" }),
    );
  });

  it("writes records without the Web Locks API", async () => {
    vi.stubGlobal("navigator", {});
    const fs = createFakeSyncOpfs({ writable: true });
    const hook = mount(fs);
    await start(hook);
    await push(hook, 2);
    await stop(hook);
    await waitFor(() =>
      expect(record(fs, 0)).toMatchObject({ state: "sealed" }),
    );
  });

  it("writes none without keepSegmentRecords, with a custom writer, injected storage or in memory", async () => {
    stubLocks();
    const custom: VideoWriterSink = createMemoryWriterSink();
    for (const extra of [
      { keepSegmentRecords: false },
      { writer: custom },
      { storageBackend: createCrashableVideoStorage() },
      { sessionId: undefined, opfsRoot: undefined },
    ]) {
      const fs = createFakeSyncOpfs({ writable: true });
      const hook = mount(fs, extra);
      await start(hook);
      await push(hook, 2);
      await stop(hook);
      hook.unmount();
      expect(jsonFiles(fs)).toEqual([]);
    }
  });
});
