import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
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
import { videoSegmentLockName } from "./keeper/videoKeeperWriterHelpers";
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

describe("guest video reclaim", () => {
  const data = new Uint8Array([1, 2, 3]);
  const real = bytesToHex(sha256(data));
  const mp4 = (segment: number) => `${DIR}/video-${String(segment)}.mp4`;

  function seed(fs: FakeSyncOpfs, state: "sealed" | "sent", segment = 0) {
    const source = videoSource(0, segment, { bytes: 3, sha256: real });
    fs.seed(mp4(segment), data);
    fs.seed(
      `${DIR}/video-${String(segment)}.json`,
      new TextEncoder().encode(
        JSON.stringify({ ...source.segment, state, atMs: 1 }),
      ),
    );
    return source;
  }

  const landed = (source: UploadSource, kept = true) => ({
    ...statusRow(source, "landed"),
    kept,
  });
  const removals = (fs: FakeSyncOpfs) =>
    fs.log.filter((op) => op.startsWith("removeEntry "));
  const entries = (hook: Hook) => hook.result.current.send?.entries ?? [];
  const ticks = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  const stopped = { roomStopped: true };

  it("deletes a reloaded segment once the host keeps it", async () => {
    vi.useFakeTimers();
    const fs = disk();
    const source = seed(fs, "sealed");
    const host = server();
    host.answer(() => [landed(source)]);
    const hook = mount(fs, host.make(), stopped);
    await ticks(0);
    await ticks(60_000);
    expect(entries(hook)).toMatchObject([{ device: "removed" }]);
    expect(removals(fs)).toEqual([`removeEntry ${mp4(0)}`]);
    expect(fs.exists(mp4(0))).toBe(false);
    expect(recordOf(fs).state).toBe("sent");
    hook.unmount();

    const again = server();
    again.answer(() => [landed(source)]);
    const second = mount(fs, again.make(), stopped);
    await ticks(0);
    expect(entries(second)).toMatchObject([
      { state: "sent", kept: true, device: "removed" },
    ]);
    expect(again.sources).toEqual([]);
    expect(removals(fs)).toHaveLength(1);
  });

  it("never reads a removed segment as unsent once its take is discarded", async () => {
    const fs = disk();
    const source = videoSource(0, 0, { bytes: 3, sha256: real });
    fs.seed(
      `${DIR}/video-0.json`,
      new TextEncoder().encode(
        JSON.stringify({ ...source.segment, state: "sent", atMs: 1 }),
      ),
    );
    const host = server();
    host.answer(() => [{ ...landed(source, false), state: "discarded" }]);
    const hook = mount(fs, host.make(), stopped);
    await waitFor(() => expect(host.status).toHaveBeenCalled());
    await act(async () => {
      await new Promise<void>((resolve) => setTimeout(resolve));
    });
    expect(entries(hook)).toMatchObject([
      { state: "sent", kept: false, device: "removed" },
    ]);
    expect(recordOf(fs).state).toBe("sent");
  });

  it("deletes nothing while the room is live, then deletes at Stop", async () => {
    const fs = disk();
    const source = seed(fs, "sent");
    const host = server();
    host.answer(() => [landed(source)]);
    const hook = mount(fs, host.make());
    await waitFor(() =>
      expect(entries(hook)).toMatchObject([{ kept: true, device: "held" }]),
    );
    await act(async () => {
      await new Promise<void>((resolve) => queueMicrotask(resolve));
    });
    expect(removals(fs)).toEqual([]);
    expect(host.status).toHaveBeenCalledTimes(1);
    hook.rerender(stopped);
    await waitFor(() => expect(fs.exists(mp4(0))).toBe(false));
  });

  it("asks the host again before it deletes", async () => {
    const fs = disk();
    const source = seed(fs, "sent");
    const host = server();
    let asked = 0;
    host.answer(() => [landed(source, ++asked === 1)]);
    const hook = mount(fs, host.make(), stopped);
    await waitFor(() => expect(asked).toBe(2));
    await waitFor(() =>
      expect(entries(hook)).toMatchObject([{ device: "held" }]),
    );
    expect(removals(fs)).toEqual([]);
    expect(fs.exists(mp4(0))).toBe(true);
  });

  it.each([
    ["the scope changes", { participantId: "p2" }],
    [
      "the scope changes as sending turns off",
      { participantId: "p2", enabled: false },
    ],
  ])("keeps the file when %s during the check", async (_, next) => {
    const fs = disk();
    const source = seed(fs, "sent");
    const host = server();
    let asked = 0;
    let answer: () => void = () => undefined;
    host.status.mockImplementation(async () => {
      asked += 1;
      if (asked === 2) {
        await new Promise<void>((resolve) => {
          answer = resolve;
        });
      }
      return { segments: asked <= 2 ? [landed(source)] : [] };
    });
    const hook = mount(fs, host.make(), stopped);
    await waitFor(() => expect(asked).toBe(2));
    hook.rerender({ ...stopped, ...next });
    await act(async () => {
      answer();
    });
    await waitFor(async () => {
      const free = await navigator.locks.request(
        videoSegmentLockName("s1", 0, "p1", 0),
        { ifAvailable: true },
        (lock) => lock !== null,
      );
      expect(free).toBe(true);
    });
    expect(removals(fs)).toEqual([]);
  });

  it("starts over after a reload in the middle of the check", async () => {
    const fs = disk();
    const source = seed(fs, "sent");
    const first = server();
    let asked = 0;
    first.status.mockImplementation(async () => {
      if (++asked === 2) await new Promise<never>(() => undefined);
      return { segments: [landed(source)] };
    });
    const hook = mount(fs, first.make(), stopped);
    await waitFor(() => expect(asked).toBe(2));
    hook.unmount();
    vi.stubGlobal("navigator", { locks: commandLocks() });
    const again = server();
    again.answer(() => [landed(source)]);
    mount(fs, again.make(), stopped);
    await waitFor(() => expect(fs.exists(mp4(0))).toBe(false));
    expect(removals(fs)).toHaveLength(1);
  });

  it("goes on to the next segment past one that must wait", async () => {
    const fs = disk();
    const first = seed(fs, "sent", 0);
    const second = seed(fs, "sent", 1);
    let release: () => void = () => undefined;
    void navigator.locks.request(
      videoSegmentLockName("s1", 0, "p1", 0),
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    const host = server();
    host.answer(() => [landed(first), landed(second)]);
    const hook = mount(fs, host.make(), stopped);
    await waitFor(() => expect(fs.exists(mp4(1))).toBe(false));
    expect(fs.exists(mp4(0))).toBe(true);
    expect(entries(hook)).toMatchObject([
      { device: "held" },
      { device: "removed" },
    ]);
    release();
  });

  it.each(["a busy lock", "a failed second check"])(
    "tries a kept segment again 60 seconds after %s",
    async (cause) => {
      vi.useFakeTimers();
      const fs = disk();
      const source = seed(fs, "sent");
      let release: () => void = () => undefined;
      if (cause === "a busy lock") {
        void navigator.locks.request(
          videoSegmentLockName("s1", 0, "p1", 0),
          () =>
            new Promise<void>((resolve) => {
              release = resolve;
            }),
        );
      }
      const host = server();
      let asked = 0;
      host.answer(() => {
        asked += 1;
        if (cause !== "a busy lock" && asked === 2) throw new Error("offline");
        return [landed(source)];
      });
      const hook = mount(fs, host.make(), stopped);
      await ticks(0);
      release();
      await ticks(59_999);
      expect(entries(hook)).toMatchObject([{ kept: true, device: "held" }]);
      expect(fs.exists(mp4(0))).toBe(true);
      await ticks(1);
      expect(fs.exists(mp4(0))).toBe(false);
      expect(entries(hook)).toMatchObject([{ device: "removed" }]);
    },
  );

  it("keeps checking until the host keeps it, then stops", async () => {
    vi.useFakeTimers();
    const fs = disk();
    const source = seed(fs, "sent");
    const host = server();
    let kept = false;
    host.answer(() => [landed(source, kept)]);
    const hook = mount(fs, host.make(), stopped);
    await ticks(0);
    await ticks(60_000);
    expect(host.status).toHaveBeenCalledTimes(2);
    expect(fs.exists(mp4(0))).toBe(true);
    kept = true;
    await ticks(60_000);
    expect(fs.exists(mp4(0))).toBe(false);
    expect(entries(hook)).toMatchObject([{ device: "removed" }]);
    const calls = host.status.mock.calls.length;
    await ticks(600_000);
    expect(host.status).toHaveBeenCalledTimes(calls);
  });

  it("hashes a file that will never match once", async () => {
    vi.useFakeTimers();
    const fs = disk();
    const source = seed(fs, "sent");
    fs.seed(mp4(0), new Uint8Array([3, 2, 1]));
    const host = server();
    host.answer(() => [landed(source)]);
    const hook = mount(fs, host.make(), stopped);
    await ticks(0);
    await ticks(600_000);
    expect(entries(hook)).toMatchObject([{ device: "fixed" }]);
    expect(fs.countOf(`file.read ${mp4(0)}`)).toBe(1);
    expect(host.status).toHaveBeenCalledTimes(1);
    expect(fs.exists(mp4(0))).toBe(true);
  });

  it("records the same take on a new index after a delete", async () => {
    const fs = disk();
    const source = seed(fs, "sent");
    const host = server();
    host.answer(() => [landed(source)]);
    const hook = mount(fs, host.make(), stopped);
    await waitFor(() => expect(fs.exists(mp4(0))).toBe(false));
    await act(async () => {
      await hook.result.current.startRecording();
    });
    expect(fs.exists(mp4(0))).toBe(false);
    expect(fs.exists(mp4(1))).toBe(true);
    await act(async () => {
      await hook.result.current.stopRecording();
    });
  });
});

describe("guest video copies", () => {
  const signal = () => new AbortController().signal;

  const listed = async (hook: Hook) => {
    const list = await hook.result.current.copies.load(signal());
    return list.copies.map((copy) => copy.key);
  };

  it("offers the unsent pieces on disk, and names sent ones", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const host = server();
    host.onStep(() => new Promise<never>(() => undefined));
    const hook = mount(fs, host.make());
    await waitFor(() => expect(states(hook)).toEqual(["queued"]));
    expect(hook.result.current.copies.version).toBe("0:0");

    expect(await listed(hook)).toEqual(["0:0"]);
  });

  it("changes the version and lists nothing once the piece is sent", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const hook = mount(fs, server().make());
    await waitFor(() => expect(states(hook)).toEqual(["sent"]));

    expect(hook.result.current.copies.version).toBe("");
    const list = await hook.result.current.copies.load(signal());
    expect(list.copies).toEqual([]);
    expect([...list.sent]).toEqual(["0:0"]);
  });

  it("never offers a piece still open", async () => {
    const hook = mount(disk(), server(null).make());
    await act(async () => {
      await hook.result.current.startRecording();
    });
    expect(states(hook)).toEqual(["open"]);

    expect(hook.result.current.copies.version).toBe("");
    expect(await listed(hook)).toEqual([]);
  });

  it("leaves a piece still open on the same disk out of the list", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const host = server();
    host.onStep(() => new Promise<never>(() => undefined));
    const hook = mount(fs, host.make());
    await waitFor(() => expect(states(hook)).toEqual(["queued"]));
    await act(async () => {
      await hook.result.current.startRecording();
      await hook.result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: 2,
        ptsSec: 2,
      });
    });
    await waitFor(() => expect(states(hook)).toEqual(["queued", "open"]));
    fs.seed(`${DIR}/video-1.mp4`, new Uint8Array([4, 5, 6]));

    expect(await listed(hook)).toEqual(["0:0"]);
  });

  it("says the list is incomplete when storage is refused", async () => {
    const fs = disk();
    seedSegment(fs, "sealed");
    const host = server();
    host.onStep(() => new Promise<never>(() => undefined));
    let refused = false;
    vi.stubGlobal("navigator", {
      locks: commandLocks(),
      storage: {
        getDirectory: async () => {
          if (refused) throw new DOMException("private", "SecurityError");
          return fs.root;
        },
      },
    });
    const hook = mount(fs, host.make(), { opfsRoot: undefined });
    await waitFor(() => expect(states(hook)).toEqual(["queued"]));
    refused = true;

    const list = await hook.result.current.copies.load(signal());

    expect(list.copies).toEqual([]);
    expect(list.complete).toBe(false);
  });

  it("offers nothing for a piece held only in memory", async () => {
    vi.stubGlobal("navigator", { locks: commandLocks() });
    const host = server();
    host.onStep(() => new Promise<never>(() => undefined));
    const hook = mount(createFakeSyncOpfs(), host.make(), {
      opfsRoot: undefined,
      sessionId: undefined,
      keepSegmentRecords: false,
    });
    await act(async () => {
      await hook.result.current.startRecording();
      await hook.result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: 2,
        ptsSec: 2,
      });
      await hook.result.current.stopRecording();
    });
    await waitFor(() => expect(states(hook)).toEqual(["queued"]));

    expect(hook.result.current.copies.version).toBe("");
    const list = await hook.result.current.copies.load(signal());
    expect(list.copies).toEqual([]);
    expect(list.complete).toBe(true);
  });
});
