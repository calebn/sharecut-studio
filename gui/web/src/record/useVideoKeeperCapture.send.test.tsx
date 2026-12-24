import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  unreadableTake,
} from "../test/fakeSyncOpfs";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import {
  scriptedUpload,
  statusRow,
  testUploader,
  videoSource,
} from "../test/videoSend";
import {
  type GuestVideoUploader,
  type UseVideoKeeperCaptureOptions,
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
} from "./index";
import { concatBytes } from "./keeper/fmp4";
import { SEGMENT_ROTATE_SEC } from "./keeper/videoKeeperJournal";
import type { UploadSource } from "./upload/videoSegmentUpload";

const GIB = 1024 ** 3;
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

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

type Rows = ReturnType<typeof statusRow>[];

function server(wakeKey: string | null = "p1:one") {
  const log: string[] = [];
  const sources: UploadSource[] = [];
  let rows: () => Rows = () => [];
  let step: () => Promise<"done"> = async () => "done";
  const retryNow = vi.fn();
  const status = vi.fn(async () => ({ segments: rows() }));
  const make = (key: string | null = wakeKey) =>
    testUploader(
      (source) => {
        sources.push(source);
        return scriptedUpload(async () => {
          log.push(`step ${source.segment.take}:${source.segment.segment}`);
          return step();
        });
      },
      { retryNow, status, wakeKey: key },
    );
  return {
    log,
    sources,
    status,
    retryNow,
    make,
    answer: (next: () => Rows) => {
      rows = next;
    },
    onStep: (next: () => Promise<"done">) => {
      step = next;
    },
  };
}

function disk() {
  vi.stubGlobal("navigator", { locks: commandLocks() });
  return createFakeSyncOpfs({ writable: true });
}

function seedSegment(fs: FakeSyncOpfs, state: "sealed" | "sent") {
  const source = videoSource(0, 0, { bytes: 3, startSec: 12 });
  fs.seed(`${DIR}/video-0.mp4`, new Uint8Array([1, 2, 3]));
  fs.seed(
    `${DIR}/video-0.json`,
    new TextEncoder().encode(
      JSON.stringify({ ...source.segment, state, atMs: 1 }),
    ),
  );
  return source;
}

const recordOf = (fs: FakeSyncOpfs) =>
  JSON.parse(new TextDecoder().decode(fs.bytes(`${DIR}/video-0.json`)!));

function mount(
  fs: FakeSyncOpfs,
  uploader: GuestVideoUploader,
  extra: Partial<UseVideoKeeperCaptureOptions> = {},
) {
  return renderHook(
    (props: Partial<UseVideoKeeperCaptureOptions>) =>
      useVideoKeeperCapture({
        enabled: true,
        sessionId: "s1",
        participantId: "p1",
        cameraGranted: true,
        adapter,
        opfsRoot: fs.root,
        keepSegmentRecords: true,
        uploader,
        ...props,
      }),
    { initialProps: extra },
  );
}

type Hook = ReturnType<typeof mount>;
const states = (hook: Hook) =>
  hook.result.current.send?.entries.map((e) => e.state) ?? null;

describe("guest video send wiring", () => {
  it("has nothing to send and asks nothing without an uploader", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const fetch = vi.spyOn(globalThis, "fetch");
    const hook = mount(fs, null);
    await act(async () => {
      await hook.result.current.startRecording();
      await hook.result.current.stopRecording();
    });
    expect(hook.result.current.send).toBeNull();
    expect(hook.result.current.pacerSnapshot?.queued.video).toBe(0);
    expect(fetch).not.toHaveBeenCalled();
    fetch.mockRestore();
  });

  it("is checking until the first scan ends, then sends what it found", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const host = server();
    const hook = mount(fs, host.make());
    expect(hook.result.current.send?.checking).toBe(true);
    await waitFor(() => expect(states(hook)).toEqual(["sent"]));
    expect(hook.result.current.send?.checking).toBe(false);
    expect(host.log).toEqual(["step 0:0"]);
    expect(recordOf(fs).state).toBe("sent");
    expect(host.status).toHaveBeenCalled();
  });

  it("ends checking when the disk scan is refused", async () => {
    const fs = disk();
    const root = {
      getDirectoryHandle: async () => {
        throw new DOMException("no", "SecurityError");
      },
    } as unknown as FileSystemDirectoryHandle;
    const hook = mount(fs, server().make(), { opfsRoot: root });
    await waitFor(() => expect(hook.result.current.send?.checking).toBe(false));
  });

  it.each([
    ["a storage failure", new DOMException("disk", "UnknownError")],
    ["an odd refusal", new DOMException("no", "InvalidStateError")],
  ])(
    "keeps checking, and looks again, after %s opening the disk",
    async (_, error) => {
      vi.useFakeTimers();
      const fs = disk();
      seedSegment(fs, "sealed");
      let broken = true;
      const getDirectory = vi.fn(async () => {
        if (broken) throw error;
        return fs.root;
      });
      vi.stubGlobal("navigator", {
        locks: commandLocks(),
        storage: { getDirectory },
      });
      const hook = mount(fs, server().make(), { opfsRoot: undefined });
      const tick = (ms: number) =>
        act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      await tick(0);
      expect(getDirectory).toHaveBeenCalled();
      expect(hook.result.current.send).toEqual({ entries: [], checking: true });
      broken = false;
      await tick(60_000);
      expect(states(hook)).toEqual(["sent"]);
      expect(hook.result.current.send?.checking).toBe(false);
    },
  );

  it.each([
    [
      "refuses it",
      {
        getDirectory: async () => {
          throw new DOMException("no", "SecurityError");
        },
      },
    ],
    ["has none", {}],
    ["has no storage at all", undefined],
  ])("ends checking when the browser %s", async (_, storage) => {
    const fs = disk();
    vi.stubGlobal("navigator", { locks: commandLocks(), storage });
    const hook = mount(fs, server().make(), { opfsRoot: undefined });
    await waitFor(() => expect(hook.result.current.send?.checking).toBe(false));
  });

  it("keeps checking, and looks again, after a folder it could not read", async () => {
    vi.useFakeTimers();
    const fs = disk();
    seedSegment(fs, "sealed");
    let broken = true;
    const root = unreadableTake(fs.root, "0", () => broken);
    const hook = mount(fs, server().make(), { opfsRoot: root });
    const tick = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    await tick(0);
    expect(hook.result.current.send).toEqual({ entries: [], checking: true });
    await tick(60_000);
    expect(hook.result.current.send?.checking).toBe(true);
    broken = false;
    await tick(60_000);
    expect(states(hook)).toEqual(["sent"]);
    expect(hook.result.current.send?.checking).toBe(false);
  });

  const failSeal = async (hook: Hook, data: Uint8Array) => {
    await act(async () => {
      await hook.result.current.startRecording();
      await hook.result.current.pushFragment({
        data,
        durationSec: 2,
        ptsSec: 2,
      });
      await hook.result.current.stopRecording();
    });
  };
  const digestSha256 = async () => {
    throw new Error("digest");
  };

  it("never reads all clear for a piece that failed to seal while offline", async () => {
    const fs = disk();
    const host = server();
    const props = { digestSha256 };
    const hook = mount(fs, host.make(), props);
    await waitFor(() => expect(hook.result.current.send?.checking).toBe(false));
    hook.rerender({ ...props, uploader: host.make(null) });
    await failSeal(
      hook,
      concatBytes(fmp4Init(), fmp4Fragment({ startSec: 0, durationSec: 2 })),
    );
    expect(hook.result.current.send).toEqual({ entries: [], checking: true });
    hook.rerender({ ...props, uploader: host.make("p1:two") });
    await waitFor(() => expect(states(hook)).toEqual(["sent"]));
    expect(hook.result.current.send?.checking).toBe(false);
  });

  it("says a piece that failed to seal with no disk copy could not be sent", async () => {
    const fs = disk();
    const hook = mount(fs, server().make(), {
      digestSha256,
      keepSegmentRecords: false,
      sessionId: undefined,
    });
    await failSeal(hook, new Uint8Array([1, 2, 3]));
    expect(hook.result.current.send?.entries).toMatchObject([
      { state: "stopped", code: "unreadable", durable: false },
    ]);
  });

  it("drops an empty segment at Stop without a word", async () => {
    const hook = mount(disk(), server(null).make());
    await act(async () => {
      await hook.result.current.startRecording();
    });
    expect(states(hook)).toEqual(["open"]);
    await act(async () => {
      await hook.result.current.stopRecording();
    });
    expect(states(hook)).toEqual([]);
  });

  it("ignores a runtime from the scope before", async () => {
    const hook = mount(disk(), server().make());
    await act(async () => {
      await hook.result.current.startRecording();
    });
    expect(states(hook)).toEqual(["open"]);
    hook.rerender({ participantId: "p2" });
    await act(async () => {
      await hook.result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: SEGMENT_ROTATE_SEC,
        ptsSec: SEGMENT_ROTATE_SEC,
      });
    });
    expect(hook.result.current.status?.segmentIndex).toBe(1);
    expect(states(hook)).toEqual([]);
  });

  it("never scans without a real participant id", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const host = server();
    const hook = mount(fs, host.make(), { participantId: "local" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(hook.result.current.send).toEqual({ entries: [], checking: true });
    expect(fs.log).toEqual([]);
    expect(host.status).not.toHaveBeenCalled();
  });

  it("sends a segment sealed by an unmount once, from its own start", async () => {
    const fs = disk();
    const host = server(null);
    const first = mount(fs, host.make(), { takeClockSec: () => 30 });
    await act(async () => {
      await first.result.current.startRecording();
      await first.result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: 2,
        ptsSec: 2,
      });
    });
    expect(states(first)).toEqual(["open"]);
    first.unmount();
    const again = server();
    const second = mount(fs, again.make());
    await waitFor(() => expect(states(second)).toEqual(["sent"]));
    expect(again.sources).toHaveLength(1);
    expect(again.sources[0]!.segment.startSec).toBe(30);
    expect(host.sources).toHaveLength(0);
  });

  it("keeps one job for a segment recorded while it is mounted", async () => {
    const fs = disk();
    const host = server();
    const hook = mount(fs, host.make());
    await waitFor(() => expect(hook.result.current.send?.checking).toBe(false));
    await act(async () => {
      await hook.result.current.startRecording();
      await hook.result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: 2,
        ptsSec: 2,
      });
      await hook.result.current.stopRecording();
    });
    await waitFor(() => expect(states(hook)).toEqual(["sent"]));
    expect(host.sources).toHaveLength(1);
  });

  it("wakes on a returned lease: Retry first, then the check", async () => {
    const fs = disk();
    const host = server();
    const hook = mount(fs, host.make());
    await waitFor(() => expect(host.status).toHaveBeenCalledTimes(1));
    expect(host.retryNow).toHaveBeenCalledTimes(1);
    hook.rerender({ uploader: host.make(null) });
    hook.rerender({ uploader: host.make("p1:one") });
    await waitFor(() => expect(host.status).toHaveBeenCalledTimes(2));
    expect(host.retryNow).toHaveBeenCalledTimes(2);
  });

  it("checks again when the room stops", async () => {
    const fs = disk();
    const host = server();
    const uploader = host.make();
    const hook = mount(fs, uploader);
    await waitFor(() => expect(host.status).toHaveBeenCalledTimes(1));
    hook.rerender({ roomStopped: true });
    await waitFor(() => expect(host.status).toHaveBeenCalledTimes(2));
  });

  it("checks every 60 seconds until what it sent has landed", async () => {
    vi.useFakeTimers();
    const fs = disk();
    const source = seedSegment(fs, "sent");
    const host = server();
    let state = "uploaded";
    host.answer(() => [statusRow(source, state)]);
    const hook = mount(fs, host.make());
    const tick = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    await tick(0);
    expect(host.status).toHaveBeenCalledTimes(1);
    await tick(59_999);
    expect(host.status).toHaveBeenCalledTimes(1);
    await tick(1);
    expect(host.status).toHaveBeenCalledTimes(2);
    state = "landed";
    await tick(60_000);
    expect(host.status).toHaveBeenCalledTimes(3);
    expect(hook.result.current.send?.entries[0]).toMatchObject({
      landed: true,
    });
    await tick(600_000);
    expect(host.status).toHaveBeenCalledTimes(3);
  });

  it("tries again after a failed check and changes nothing", async () => {
    vi.useFakeTimers();
    const fs = disk();
    seedSegment(fs, "sent");
    const host = server();
    host.answer(() => {
      throw new Error("offline");
    });
    const hook = mount(fs, host.make());
    const tick = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    await tick(0);
    await tick(60_000);
    expect(host.status).toHaveBeenCalledTimes(2);
    expect(states(hook)).toEqual(["sent"]);
    expect(hook.result.current.error).toBeNull();
  });

  it("sends a failed segment again after a reload in the middle of the resend", async () => {
    const fs = disk();
    const source = seedSegment(fs, "sent");
    const host = server();
    host.answer(() => [statusRow(source, "failed")]);
    host.onStep(() => new Promise<never>(() => undefined));
    const first = mount(fs, host.make());
    await waitFor(() => expect(host.log).toEqual(["step 0:0"]));
    expect(recordOf(fs).state).toBe("sealed");
    first.unmount();
    const again = server();
    const second = mount(fs, again.make());
    await waitFor(() => expect(states(second)).toEqual(["sent"]));
    expect(again.log).toEqual(["step 0:0"]);
  });

  it("forgets one participant's queue when the scope changes", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const host = server();
    host.onStep(() => new Promise<never>(() => undefined));
    const hook = mount(fs, host.make());
    await waitFor(() => expect(states(hook)).toEqual(["queued"]));
    hook.rerender({ participantId: "p2" });
    await waitFor(() =>
      expect(hook.result.current.send).toEqual({
        entries: [],
        checking: false,
      }),
    );
  });
});
