import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { first } from "../../test/at";
import { recordSnapshot } from "../../test/fixtures";
import { roomWord } from "../../test/roomWord";
import type { RecordSnapshot } from "../types";
import { KeeperSession } from "./session";
import {
  type ByteStream,
  createOpfsSink,
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  OpfsUnavailableError,
} from "./store";
import { useKeeperCapture } from "./useKeeperCapture";

const graphActivity = vi.hoisted(() => vi.fn());
const graphEmit = vi.hoisted(() => ({
  fn: (_pcm: Float32Array) => {},
}));
const tapResume = vi.hoisted(() =>
  vi.fn(async (): Promise<string> => "running"),
);
const graphOpen = vi.hoisted(() =>
  vi.fn(
    async (
      _stream: MediaStream,
      onPcm: (
        pcm: Float32Array,
        sampleRate: number,
        capturedAt: number,
      ) => void,
    ) => {
      graphActivity.mockImplementation(() =>
        onPcm(
          new Float32Array(128),
          48_000,
          performance.timeOrigin + performance.now(),
        ),
      );
      graphEmit.fn = (pcm) =>
        onPcm(pcm, 48_000, performance.timeOrigin + performance.now());
      return { stop: () => undefined, resume: tapResume };
    },
  ),
);

vi.mock("./graph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./graph")>()),
  subscribeMicPcm: graphOpen,
}));

const recordedMic = vi.hoisted(() => vi.fn());
vi.mock("./syncSound", () => ({ setRecordedMic: recordedMic }));

vi.mock("./store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./store")>();
  return {
    ...actual,
    createOpfsSink: vi.fn(async () => new actual.MemorySink()),
  };
});

const snap = recordSnapshot({
  session_id: "room1",
  recording_ms: 0,
});

const args = {
  role: "guest" as const,
  snapshot: snap,
  participantId: "p_g",
  muted: false,
  consented: true,
};

async function recordAudio(sink: MemorySink, path: string): Promise<void> {
  await waitFor(() => {
    act(() => graphEmit.fn(new Float32Array(480).fill(0.1)));
    expect((sink.files.get(path)?.length ?? 0) > 44).toBe(true);
  });
}

describe("useKeeperCapture", () => {
  afterEach(() => vi.restoreAllMocks());

  it("marks an active take when the timestamp probe fails before worklet fallback", async () => {
    const { reader, stream } = await mockReader();
    reader.mockImplementationOnce(async (_stream, _receive, gap) => {
      gap();
      return null;
    });
    const { result } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream }),
    );
    await waitFor(() =>
      expect(result.current.incompleteTakes).toEqual([snap.take_index]),
    );
    expect(graphOpen).toHaveBeenCalled();
  });

  it("reports an ended reader on Resume without automatically switching sources", async () => {
    const { reader, stream } = await mockReader();
    const tap = {
      ended: false,
      stop: vi.fn(),
      resume: vi.fn(),
      drain: vi.fn(async () => {}),
    };
    reader.mockResolvedValueOnce(tap);
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, snapshot, enabled: true, stream }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ snapshot: { ...snap, state: "paused" } });
    await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    tap.ended = true;
    expect(result.current.incompleteTakes).toBeUndefined();
    rerender({ snapshot: snap });
    await waitFor(() =>
      expect(result.current.incompleteTakes).toEqual([snap.take_index]),
    );
    expect(reader).toHaveBeenCalledTimes(1);
  });

  it("remembers each incomplete take once across stops", async () => {
    const { reader, stream } = await mockReader();
    let markGap!: () => void;
    reader.mockImplementationOnce(async (_stream, _receive, gap) => {
      markGap = gap;
      return {
        ended: false,
        stop: vi.fn(),
        resume: vi.fn(),
        drain: vi.fn(async () => {}),
      };
    });
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, snapshot, enabled: true, stream }),
      { initialProps: { snapshot: snap } },
    );
    for (const take_index of [0, 1]) {
      rerender({ snapshot: { ...snap, state: "recording", take_index } });
      await waitFor(() => expect(result.current.recordingLocally).toBe(true));
      await waitFor(() => expect(markGap).toBeDefined());
      act(() => {
        markGap();
        markGap();
      });
      rerender({ snapshot: { ...snap, state: "stopped", take_index } });
      await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    }
    expect(result.current.incompleteTakes).toEqual([0, 1]);
  });

  async function mockReader() {
    const tracks = await import("./trackReader");
    const reader = vi.spyOn(tracks, "openTrackReader");
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    return { reader, stream };
  }
  it("reports activity only after the keeper is actively writing", async () => {
    const onActivity = vi.fn();
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({
          ...args,
          snapshot,
          enabled: true,
          stream,
          onActivity,
        }),
      { initialProps: { snapshot: snap } },
    );
    graphActivity();
    expect(onActivity).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });
    graphActivity();
    expect(onActivity).toHaveBeenCalledOnce();
    rerender({ snapshot: { ...snap, state: "paused" } });
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(false);
    });
    graphActivity();
    expect(onActivity).toHaveBeenCalledOnce();
  });
  it("lets the camera's file hear the microphone only while the recording takes it", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { rerender, unmount } = renderHook(
      (over: Partial<Parameters<typeof useKeeperCapture>[0]>) =>
        useKeeperCapture({ ...args, enabled: true, stream, ...over }),
      { initialProps: {} },
    );
    const open = () => expect(recordedMic).toHaveBeenLastCalledWith(stream);
    const closed = () => expect(recordedMic).toHaveBeenLastCalledWith(null);
    await waitFor(open);

    for (const over of [
      { muted: true },
      { snapshot: { ...snap, state: "paused" as const } },
      { consented: false },
    ]) {
      // Closed at once, not when the recording has taken it.
      rerender(over);
      closed();
      let release = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      const original = KeeperSession.prototype.apply;
      const slow = vi
        .spyOn(KeeperSession.prototype, "apply")
        .mockImplementation(async function (this: KeeperSession, gate) {
          await held;
          return original.call(this, gate);
        });
      rerender({});
      await act(async () => {
        await Promise.resolve();
      });
      closed();
      release();
      await waitFor(open);
      slow.mockRestore();
    }
    unmount();
    closed();
  });

  it("reports clip regions from the encoder for the current take", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream }),
    );
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });
    expect(result.current.clipping).toBeNull();
    act(() => graphEmit.fn(new Float32Array(480).fill(0.95)));
    await waitFor(() => {
      expect(result.current.clipping?.regions).toHaveLength(1);
    });
    expect(result.current.clipping?.takeIndex).toBe(snap.take_index);
    expect(result.current.clipping?.known).toBe(true);
  });

  it("does not start a session until enabled", () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({
        ...args,
        enabled: false,
        stream,
      }),
    );
    expect(result.current.recordingLocally).toBe(false);
  });

  it("flags recording locally after the session is writing", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({
        ...args,
        enabled: true,
        stream,
      }),
    );
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });
    expect(result.current.error).toBeNull();
  });

  it("guards navigation only while the local keeper is writing", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { rerender, result, unmount } = renderHook(
      ({ enabled, snapshot }: { enabled: boolean; snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, enabled, snapshot, stream }),
      { initialProps: { enabled: true, snapshot: snap } },
    );

    expect(
      window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
    ).toBe(true);
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });
    const event = new Event("beforeunload", { cancelable: true });
    expect(window.dispatchEvent(event)).toBe(false);

    rerender({
      enabled: true,
      snapshot: { ...snap, state: "paused" },
    });
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(false);
    });
    expect(
      window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
    ).toBe(true);

    rerender({ enabled: false, snapshot: snap });
    unmount();
    expect(
      window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
    ).toBe(true);
  });

  it("keeps the warning until a stopped take finishes saving", async () => {
    const { createOpfsSink, MemorySink } = await import("./store");
    const sink = new MemorySink();
    let releaseClose = () => {};
    const closeGate = new Promise<void>((resolve) => {
      releaseClose = resolve;
    });
    let closeStarted = false;
    vi.mocked(createOpfsSink).mockResolvedValueOnce({
      write: (path, bytes) => sink.write(path, bytes),
      read: (path) => sink.read(path),
      remove: (path) => sink.remove(path),
      nextSegmentIndex: (sessionId, takeIndex, participantId) =>
        sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      open: async (path) => {
        const stream = await sink.open(path);
        return {
          write: (bytes: Uint8Array, offset?: number) =>
            stream.write(bytes, offset),
          close: async () => {
            closeStarted = true;
            await closeGate;
            await stream.close();
          },
        };
      },
    });
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { rerender, result } = renderHook(
      ({ enabled, snapshot }: { enabled: boolean; snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, enabled, snapshot, stream }),
      { initialProps: { enabled: true, snapshot: snap } },
    );
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });

    rerender({
      enabled: false,
      snapshot: { ...snap, state: "stopped" },
    });
    await waitFor(() => {
      expect(closeStarted).toBe(true);
      expect(result.current.recordingLocally).toBe(false);
    });
    expect(
      window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
    ).toBe(false);

    releaseClose();
    await waitFor(() => {
      expect(
        window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
      ).toBe(true);
    });
  });

  it("keeps close protection when the microphone disappears at Stop", async () => {
    const sink = new MemorySink();
    let releaseClose = () => {};
    const closeGate = new Promise<void>((resolve) => {
      releaseClose = resolve;
    });
    let closeStarted = false;
    vi.mocked(createOpfsSink).mockResolvedValueOnce({
      write: (path, bytes) => sink.write(path, bytes),
      read: (path) => sink.read(path),
      remove: (path) => sink.remove(path),
      nextSegmentIndex: (sessionId, takeIndex, participantId) =>
        sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      open: async (path) => {
        const writable = await sink.open(path);
        return {
          write: (bytes: Uint8Array, offset?: number) =>
            writable.write(bytes, offset),
          close: async () => {
            closeStarted = true;
            await closeGate;
            await writable.close();
          },
        };
      },
    });
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { rerender, result } = renderHook(
      ({
        snapshot,
        mic,
      }: {
        snapshot: RecordSnapshot;
        mic: MediaStream | null;
      }) => useKeeperCapture({ ...args, enabled: true, snapshot, stream: mic }),
      { initialProps: { snapshot: snap, mic: stream as MediaStream | null } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));

    rerender({ snapshot: { ...snap, state: "stopped" }, mic: null });
    expect(result.current.recordingLocally).toBe(false);
    expect(result.current.finalizing).toBe(true);
    await waitFor(() => expect(closeStarted).toBe(true));
    expect(
      window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
    ).toBe(false);

    releaseClose();
    await waitFor(() => expect(result.current.finalizing).toBe(false));
  });

  it("removes the warning when active capture unmounts", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, unmount } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream }),
    );
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });
    unmount();
    expect(
      window.dispatchEvent(new Event("beforeunload", { cancelable: true })),
    ).toBe(true);
  });

  it("does not claim a local copy when OPFS is unavailable", async () => {
    const { createOpfsSink } = await import("./store");
    vi.mocked(createOpfsSink).mockRejectedValueOnce(new OpfsUnavailableError());
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({
        ...args,
        enabled: true,
        stream,
      }),
    );
    await waitFor(() => {
      expect(result.current.error).toMatch(
        /does not support private file storage/,
      );
    });
    expect(result.current.recordingLocally).toBe(false);

    act(() => result.current.retry());
    await waitFor(() => {
      expect(result.current.error).toBeNull();
      expect(result.current.recordingLocally).toBe(true);
    });
  });

  it("Check mic without an open tap reports failure and reopens it", async () => {
    const { subscribeMicPcm } = await import("./graph");
    vi.mocked(subscribeMicPcm).mockClear();
    vi.mocked(subscribeMicPcm)
      .mockRejectedValueOnce(new Error("audio worklet unavailable"))
      .mockRejectedValueOnce(new Error("audio worklet unavailable"));
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream }),
    );
    await waitFor(() => expect(result.current.error).toMatch(/worklet/));
    act(() => result.current.checkMic());
    expect(result.current.micCheckFailed).toBe(true);
    await waitFor(() => expect(subscribeMicPcm).toHaveBeenCalledTimes(2));
    expect(result.current.micCheckFailed).toBe(true);
    expect(result.current.error).toMatch(/worklet/);
    act(() => result.current.checkMic());
    await waitFor(() => {
      expect(subscribeMicPcm).toHaveBeenCalledTimes(3);
      expect(result.current.recordingLocally).toBe(true);
      expect(result.current.micCheckFailed).toBe(false);
    });
  });

  it("reattaches a failed audio tap when retrying", async () => {
    const { subscribeMicPcm } = await import("./graph");
    vi.mocked(subscribeMicPcm).mockClear();
    vi.mocked(subscribeMicPcm).mockRejectedValueOnce(
      new Error("audio worklet unavailable"),
    );
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream }),
    );
    await waitFor(() => {
      expect(result.current.error).toMatch(/worklet unavailable/);
      expect(result.current.recordingLocally).toBe(false);
    });

    act(() => result.current.retry());
    await waitFor(() => {
      expect(result.current.error).toBeNull();
      expect(result.current.recordingLocally).toBe(true);
      expect(subscribeMicPcm).toHaveBeenCalledTimes(2);
    });
  });

  it("reattaches the audio tap after retrying a failed initial header", async () => {
    const { createOpfsSink } = await import("./store");
    const { subscribeMicPcm } = await import("./graph");
    const sink = new MemorySink();
    const open = sink.open.bind(sink);
    let failHeader = true;
    sink.open = async (path): Promise<ByteStream> => {
      const writable = await open(path);
      return {
        write: async (bytes, offset) => {
          if (failHeader) {
            failHeader = false;
            throw new Error("keeper header unavailable");
          }
          await writable.write(bytes, offset);
        },
        close: () => writable.close(),
      };
    };
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    vi.mocked(subscribeMicPcm).mockClear();
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream }),
    );
    await waitFor(() =>
      expect(result.current.error).toMatch(/header unavailable/),
    );
    expect(result.current.recordingLocally).toBe(false);
    expect(subscribeMicPcm).not.toHaveBeenCalled();

    act(() => result.current.retry());
    await waitFor(() => {
      expect(result.current.error).toBeNull();
      expect(result.current.recordingLocally).toBe(true);
      expect(subscribeMicPcm).toHaveBeenCalledWith(
        stream,
        expect.any(Function),
        "keeper",
        expect.any(Function),
      );
    });
  });

  it("reports a failed PCM write and stops activity beats", async () => {
    const store = await import("./store");
    const sink = new store.MemorySink();
    const baseOpen = sink.open.bind(sink);
    sink.open = async (path) => {
      const stream = await baseOpen(path);
      return {
        write: async (bytes, offset) => {
          if ((offset ?? 0) >= 44) {
            throw new Error("disk full");
          }
          await stream.write(bytes, offset);
        },
        close: () => stream.close(),
      };
    };
    vi.mocked(store.createOpfsSink).mockResolvedValueOnce(sink);
    const onActivity = vi.fn();
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result } = renderHook(() =>
      useKeeperCapture({ ...args, enabled: true, stream, onActivity }),
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    graphActivity();
    await waitFor(() => expect(result.current.error).toBe("disk full"));
    expect(result.current.recordingLocally).toBe(false);
    graphActivity();
    expect(onActivity).toHaveBeenCalledOnce();
  });

  it("does not error when resetKey remounts during an apply", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { rerender, result } = renderHook(
      ({ resetKey, muted }: { resetKey: number; muted: boolean }) =>
        useKeeperCapture({
          ...args,
          enabled: true,
          stream,
          resetKey,
          muted,
        }),
      { initialProps: { resetKey: 0, muted: false } },
    );
    await waitFor(() => {
      expect(result.current.recordingLocally).toBe(true);
    });
    rerender({ resetKey: 1, muted: true });
    await waitFor(() => {
      expect(result.current.error).toBeNull();
    });
  });

  it("does not let an old disposal clear a newer Stop flush", async () => {
    const originalDispose = Reflect.get(
      KeeperSession.prototype,
      "dispose",
    ) as KeeperSession["dispose"];
    const originalApply = Reflect.get(
      KeeperSession.prototype,
      "apply",
    ) as KeeperSession["apply"];
    let releaseOldDispose: (() => void) | undefined;
    let releaseStop: (() => void) | undefined;
    let oldDisposalStarted = false;
    vi.spyOn(KeeperSession.prototype, "dispose").mockImplementation(function (
      this: KeeperSession,
    ) {
      if (oldDisposalStarted) {
        return originalDispose.call(this);
      }
      oldDisposalStarted = true;
      return new Promise<void>((resolve) => {
        releaseOldDispose = () => {
          void originalDispose.call(this).then(resolve);
        };
      });
    });
    vi.spyOn(KeeperSession.prototype, "apply").mockImplementation(function (
      this: KeeperSession,
      gate,
    ) {
      if (gate.roomState !== "stopped") {
        return originalApply.call(this, gate);
      }
      return new Promise<void>((resolve) => {
        releaseStop = () => {
          void originalApply.call(this, gate).then(resolve);
        };
      });
    });
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { rerender, result } = renderHook(
      ({
        resetKey,
        snapshot,
      }: {
        resetKey: number;
        snapshot: RecordSnapshot;
      }) =>
        useKeeperCapture({
          ...args,
          enabled: true,
          stream,
          resetKey,
          snapshot,
        }),
      { initialProps: { resetKey: 0, snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));

    rerender({ resetKey: 1, snapshot: snap });
    await waitFor(() => expect(oldDisposalStarted).toBe(true));
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ resetKey: 1, snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(releaseStop).toBeDefined());
    expect(result.current.finalizing).toBe(true);

    await act(async () => releaseOldDispose?.());
    expect(result.current.finalizing).toBe(true);
    await act(async () => releaseStop?.());
    await waitFor(() => expect(result.current.finalizing).toBe(false));
  });

  it("preserves loss and reconnect gates behind pending storage work", async () => {
    const sink = new MemorySink();
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    const streamA = { getTracks: () => [] } as unknown as MediaStream;
    const streamB = { getTracks: () => [] } as unknown as MediaStream;
    const applied: Array<{ streamAvailable: boolean; recordingMs: number }> =
      [];
    const originalApply = Reflect.get(
      KeeperSession.prototype,
      "apply",
    ) as KeeperSession["apply"];
    let releasePending: (() => void) | undefined;
    let blockNext = false;
    let now = 10_000;
    const clock = vi.spyOn(performance, "now").mockImplementation(() => now);
    const apply = vi
      .spyOn(KeeperSession.prototype, "apply")
      .mockImplementation(function (this: KeeperSession, gate) {
        applied.push({
          streamAvailable: gate.streamAvailable,
          recordingMs: gate.recordingMs,
        });
        if (blockNext) {
          blockNext = false;
          return new Promise<void>((resolve) => {
            releasePending = () => {
              void originalApply.call(this, gate).then(resolve);
            };
          });
        }
        return originalApply.call(this, gate);
      });
    const path = (segmentIndex: number) =>
      keeperWavPath({
        sessionId: snap.session_id,
        takeIndex: 0,
        participantId: "p_g",
        segmentIndex,
      });
    try {
      const { rerender, result, unmount } = renderHook(
        ({ stream, muted }: { stream: MediaStream | null; muted: boolean }) =>
          useKeeperCapture({ ...args, enabled: true, stream, muted }),
        {
          initialProps: { stream: streamA as MediaStream | null, muted: false },
        },
      );
      await waitFor(() => expect(result.current.recordingLocally).toBe(true));
      await recordAudio(sink, path(0));

      blockNext = true;
      rerender({ stream: streamA, muted: true });
      await waitFor(() => expect(releasePending).toBeDefined());
      now += 5_000;
      rerender({ stream: null, muted: true });
      now += 2_000;
      rerender({ stream: streamB, muted: true });
      await act(async () => releasePending?.());
      await waitFor(() => expect(applied.length).toBeGreaterThanOrEqual(4));

      expect(applied.slice(-3)).toEqual([
        { streamAvailable: true, recordingMs: 0 },
        { streamAvailable: false, recordingMs: 5_000 },
        { streamAvailable: true, recordingMs: 7_000 },
      ]);
      await waitFor(() => expect(sink.files.has(path(1))).toBe(true));
      await recordAudio(sink, path(1));
      expect(sink.files.has(keeperMetaPath(path(0)))).toBe(true);
      unmount();
      await waitFor(() =>
        expect(sink.files.has(keeperMetaPath(path(1)))).toBe(true),
      );
      const meta = JSON.parse(
        new TextDecoder().decode(sink.files.get(keeperMetaPath(path(1)))!),
      ) as { joinOffsetMs: number };
      expect(meta.joinOffsetMs).toBe(7_000);
    } finally {
      apply.mockRestore();
      clock.mockRestore();
    }
  });

  it("records the next take at once, while the last file of the one before is saved", async () => {
    const sink = new MemorySink();
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    const path = (takeIndex: number) =>
      keeperWavPath({
        sessionId: snap.session_id,
        takeIndex,
        participantId: "p_g",
        segmentIndex: 0,
      });
    const read = sink.readBlob.bind(sink);
    let finish: (() => void) | undefined;
    sink.readBlob = async (wavPath) => {
      if (wavPath === path(0)) {
        await new Promise<void>((resolve) => {
          finish = resolve;
        });
      }
      return read(wavPath);
    };
    const report = vi.fn();
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({
          ...args,
          snapshot,
          enabled: true,
          stream,
          reportSegments: report,
        }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    await recordAudio(sink, path(0));
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(finish).toBeDefined());
    expect(result.current.finalizing).toBe(true);

    rerender({ snapshot: { ...snap, take_index: 1 } });
    await recordAudio(sink, path(1));
    act(() => graphEmit.fn(new Float32Array(480).fill(1)));
    expect(result.current.clipping?.takeIndex).toBe(1);

    await act(async () => finish?.());
    await waitFor(() =>
      expect(
        new TextDecoder().decode(sink.files.get(keeperMetaPath(path(0)))),
      ).toMatch(/"complete": ?true/),
    );
    expect(result.current.recordingLocally).toBe(true);
    expect(result.current.error).toBeNull();
    // The first take's last file changes nothing of the second's clipping or of its count.
    expect(result.current.clipping?.takeIndex).toBe(1);
    expect(report.mock.calls).toEqual([
      [0, 1],
      [1, 1],
    ]);
    rerender({ snapshot: { ...snap, take_index: 1, state: "stopped" } });
    await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    expect(result.current.finalizing).toBe(false);
  });

  it("keeps the screen on through a take and its pauses", async () => {
    const release = vi.fn(async () => undefined);
    const request = vi.fn(async () => ({ release }));
    Object.defineProperty(navigator, "wakeLock", {
      configurable: true,
      value: { request },
    });
    try {
      const stream = { getTracks: () => [] } as unknown as MediaStream;
      const { result, rerender } = renderHook(
        ({ snapshot }: { snapshot: RecordSnapshot }) =>
          useKeeperCapture({ ...args, snapshot, enabled: true, stream }),
        { initialProps: { snapshot: recordSnapshot({ state: "lobby" }) } },
      );
      await act(async () => undefined);
      expect(request).not.toHaveBeenCalled();
      rerender({ snapshot: snap });
      await waitFor(() => expect(result.current.recordingLocally).toBe(true));
      expect(request).toHaveBeenCalledTimes(1);
      rerender({ snapshot: { ...snap, state: "paused" } });
      await waitFor(() => expect(result.current.recordingLocally).toBe(false));
      expect(release).not.toHaveBeenCalled();
      rerender({ snapshot: { ...snap, state: "stopped" } });
      await waitFor(() => expect(release).toHaveBeenCalledTimes(1));
    } finally {
      Reflect.deleteProperty(navigator, "wakeLock");
    }
  });

  it("guards the page until the files of two quick takes are both saved", async () => {
    const sink = new MemorySink();
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    const path = (takeIndex: number) =>
      keeperWavPath({
        sessionId: snap.session_id,
        takeIndex,
        participantId: "p_g",
        segmentIndex: 0,
      });
    const read = sink.readBlob.bind(sink);
    const finish = new Map<string, () => void>();
    sink.readBlob = async (wavPath) => {
      await new Promise<void>((resolve) => finish.set(wavPath, resolve));
      return read(wavPath);
    };
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, snapshot, enabled: true, stream }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    await recordAudio(sink, path(0));
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(finish.has(path(0))).toBe(true));
    rerender({ snapshot: { ...snap, take_index: 1 } });
    await recordAudio(sink, path(1));
    rerender({ snapshot: { ...snap, take_index: 1, state: "stopped" } });
    await act(async () => finish.get(path(0))?.());
    await waitFor(() => expect(finish.has(path(1))).toBe(true));
    expect(result.current.finalizing).toBe(true);
    await act(async () => finish.get(path(1))?.());
    await waitFor(() => expect(result.current.finalizing).toBe(false));
    expect(result.current.error).toBeNull();
  });

  it("shows the error of an earlier file and records on, until Retry clears it", async () => {
    const sink = new MemorySink();
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    const path = (takeIndex: number) =>
      keeperWavPath({
        sessionId: snap.session_id,
        takeIndex,
        participantId: "p_g",
        segmentIndex: 0,
      });
    const read = sink.readBlob.bind(sink);
    let fail: (() => void) | undefined;
    sink.readBlob = async (wavPath) => {
      if (wavPath === path(0)) {
        await new Promise<void>((_, reject) => {
          fail = () => reject(new Error("disk lost"));
        });
      }
      return read(wavPath);
    };
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, snapshot, enabled: true, stream }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    await recordAudio(sink, path(0));
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(fail).toBeDefined());
    rerender({ snapshot: { ...snap, take_index: 1 } });
    await recordAudio(sink, path(1));
    await act(async () => fail?.());
    await waitFor(() => expect(result.current.error).toBe("disk lost"));
    expect(result.current.recordingLocally).toBe(true);
    act(() => result.current.retry());
    expect(result.current.error).toBeNull();
    expect(result.current.recordingLocally).toBe(true);
  });

  it("uses the current recording clock when retrying a failed session", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(0);
    const clock = vi.spyOn(performance, "now").mockReturnValue(0);
    try {
      const { createOpfsSink } = await import("./store");
      const sink = new MemorySink();
      const open = sink.open.bind(sink);
      let failHeader = true;
      sink.open = async (path): Promise<ByteStream> => {
        const writable = await open(path);
        return {
          write: async (bytes, offset) => {
            if (failHeader) {
              failHeader = false;
              throw new Error("initial header unavailable");
            }
            await writable.write(bytes, offset);
          },
          close: () => writable.close(),
        };
      };
      vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
      const stream = { getTracks: () => [] } as unknown as MediaStream;
      const { result, rerender } = renderHook(
        ({ enabled }: { enabled: boolean }) =>
          useKeeperCapture({
            ...args,
            enabled,
            snapshot: { ...snap, recording_ms: 1_000 },
            stream,
          }),
        { initialProps: { enabled: true } },
      );
      await waitFor(() =>
        expect(result.current.error).toMatch(/initial header unavailable/),
      );

      vi.setSystemTime(3_500);
      clock.mockReturnValue(3500);
      act(() => result.current.retry());
      await waitFor(() => expect(result.current.recordingLocally).toBe(true));
      await recordAudio(
        sink,
        keeperWavPath({
          sessionId: snap.session_id,
          takeIndex: 0,
          participantId: "p_g",
          segmentIndex: 1,
        }),
      );
      rerender({ enabled: false });
      await waitFor(() =>
        expect(
          [...sink.files.entries()].find(([path]) => path.endsWith(".json")),
        ).toBeDefined(),
      );
      const [, metadata] = [...sink.files.entries()].find(([path]) =>
        path.endsWith(".json"),
      ) ?? ["", new Uint8Array()];
      expect(JSON.parse(new TextDecoder().decode(metadata))).toMatchObject({
        joinOffsetMs: 4_500,
      });
    } finally {
      clock.mockRestore();
      vi.useRealTimers();
    }
  });

  it("keeps close risk active until local finalization settles", async () => {
    let finish: (() => void) | undefined;
    const pending = new Promise<void>((resolve) => {
      finish = resolve;
    });
    vi.spyOn(KeeperSession.prototype, "dispose").mockImplementation(
      () => pending,
    );
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) =>
        useKeeperCapture({ ...args, enabled, stream }),
      { initialProps: { enabled: true } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ enabled: false });
    await waitFor(() => expect(result.current.finalizing).toBe(true));
    expect(result.current.recordingLocally).toBe(false);
    await act(async () => finish?.());
    await waitFor(() => expect(result.current.finalizing).toBe(false));
  });

  it("retains close risk and reports an error when finalization fails", async () => {
    vi.spyOn(KeeperSession.prototype, "dispose").mockRejectedValue(
      new Error("keeper flush failed"),
    );
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) =>
        useKeeperCapture({ ...args, enabled, stream }),
      { initialProps: { enabled: true } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ enabled: false });
    await waitFor(() =>
      expect(result.current.error).toBe("keeper flush failed"),
    );
    expect(result.current.finalizing).toBe(true);
  });

  it("does not let a new session retry clear an older failed disposal", async () => {
    vi.spyOn(KeeperSession.prototype, "dispose")
      .mockRejectedValueOnce(new Error("old WAV flush failed"))
      .mockResolvedValue(undefined);
    const newSink = new MemorySink();
    const open = newSink.open.bind(newSink);
    let failClose = true;
    newSink.open = async (path): Promise<ByteStream> => {
      const writable = await open(path);
      return {
        write: (bytes, offset) => writable.write(bytes, offset),
        close: async () => {
          if (failClose) {
            failClose = false;
            throw new Error("new WAV close failed");
          }
          await writable.close();
        },
      };
    };
    vi.mocked(createOpfsSink)
      .mockResolvedValueOnce(new MemorySink())
      .mockResolvedValueOnce(newSink);
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({
        resetKey,
        snapshot,
      }: {
        resetKey: number;
        snapshot: RecordSnapshot;
      }) =>
        useKeeperCapture({
          ...args,
          enabled: true,
          resetKey,
          snapshot,
          stream,
        }),
      { initialProps: { resetKey: 0, snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ resetKey: 1, snapshot: snap });
    await waitFor(() => expect(result.current.finalizing).toBe(true));
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    const nextTake = { ...snap, take_index: 1 };
    rerender({ resetKey: 1, snapshot: nextTake });
    await waitFor(() =>
      expect(result.current.error).toBe("new WAV close failed"),
    );
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    expect(result.current.finalizing).toBe(true);
  });

  it("retains close risk if Stop fails while applying the final keeper gate", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, enabled: true, snapshot, stream }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    vi.spyOn(KeeperSession.prototype, "apply").mockRejectedValueOnce(
      new Error("stop flush failed"),
    );
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(result.current.error).toBe("stop flush failed"));
    expect(result.current.recordingLocally).toBe(false);
    expect(result.current.finalizing).toBe(true);
  });

  it("retains close risk when the OPFS writable fails to close", async () => {
    const sink = new MemorySink();
    const open = sink.open.bind(sink);
    sink.open = async (path): Promise<ByteStream> => {
      const writable = await open(path);
      return {
        write: (bytes, offset) => writable.write(bytes, offset),
        close: async () => {
          throw new Error("OPFS close failed");
        },
      };
    };
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, enabled: true, snapshot, stream }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));

    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(result.current.error).toBe("OPFS close failed"));
    expect(result.current.recordingLocally).toBe(false);
    expect(result.current.finalizing).toBe(true);
  });

  it("clears a recovered finalization failure after retry and Stop", async () => {
    const sink = new MemorySink();
    const open = sink.open.bind(sink);
    let failClose = true;
    sink.open = async (path): Promise<ByteStream> => {
      const writable = await open(path);
      return {
        write: (bytes, offset) => writable.write(bytes, offset),
        close: async () => {
          if (failClose) {
            failClose = false;
            throw new Error("transient OPFS close failure");
          }
          await writable.close();
        },
      };
    };
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({ snapshot }: { snapshot: RecordSnapshot }) =>
        useKeeperCapture({ ...args, enabled: true, snapshot, stream }),
      { initialProps: { snapshot: snap } },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));

    const nextTake = { ...snap, take_index: 1 };
    rerender({ snapshot: nextTake });
    await waitFor(() =>
      expect(result.current.error).toBe("transient OPFS close failure"),
    );
    expect(result.current.finalizing).toBe(true);
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    expect(result.current.finalizing).toBe(false);

    rerender({ snapshot: { ...nextTake, state: "stopped" } });
    await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    expect(result.current.finalizing).toBe(false);
  });
});

describe("useKeeperCapture silent PCM watchdog", () => {
  const track = {
    readyState: "live",
    enabled: true,
    muted: false,
  };
  const stream = {
    getTracks: () => [],
    getAudioTracks: () => [track],
  } as unknown as MediaStream;
  const zeros = new Float32Array(128);
  const quiet = new Float32Array(128).fill(1e-5);

  beforeEach(() => {
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
        "performance",
      ],
    });
    track.readyState = "live";
    track.muted = false;
    tapResume.mockReset();
    tapResume.mockResolvedValue("running");
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function advance(ms: number, pcm?: Float32Array) {
    for (let t = 0; t < ms; t += 500) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
      });
      if (pcm) {
        act(() => graphEmit.fn(pcm));
      }
    }
  }

  async function setup() {
    const hook = renderHook(
      (props: { snapshot: RecordSnapshot; muted: boolean }) =>
        useKeeperCapture({
          ...args,
          ...props,
          enabled: true,
          stream,
        }),
      { initialProps: { snapshot: snap, muted: false } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(hook.result.current.recordingLocally).toBe(true);
    return hook;
  }

  it("alarms on sustained zero PCM while recording locally", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    expect(result.current.recordingLocally).toBe(true);
  });

  it("Check mic reports failure when inspecting the track throws", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    vi.spyOn(stream, "getAudioTracks").mockImplementation(() => {
      throw new Error("boom");
    });
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.micCheckFailed).toBe(true);
    expect(result.current.noAudio).toBe(true);
  });

  it("treats a Safari interrupted context as a failed Check mic", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    tapResume.mockResolvedValue("interrupted");
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.micCheckFailed).toBe(true);
    expect(result.current.noAudio).toBe(true);
  });

  it("alarms when no PCM arrives", async () => {
    const { result } = await setup();
    await advance(6000);
    expect(result.current.noAudio).toBe(true);
  });

  it("does not arm until the keeper tap is attached", async () => {
    let attach!: () => void;
    graphOpen.mockImplementationOnce(async (_stream, onPcm) => {
      await new Promise<void>((resolve) => {
        attach = resolve;
      });
      graphEmit.fn = (pcm) =>
        onPcm(pcm, 48_000, performance.timeOrigin + performance.now());
      return { stop: () => undefined, resume: tapResume };
    });
    const { result } = await setup();
    await advance(8000);
    expect(result.current.noAudio).toBe(false);
    await act(async () => {
      attach();
      await vi.advanceTimersByTimeAsync(0);
    });
    await advance(4000, zeros);
    expect(result.current.noAudio).toBe(false);
    await advance(2000, zeros);
    expect(result.current.noAudio).toBe(true);
  });

  it("alarms when the keeper tap never opens", async () => {
    graphOpen.mockImplementationOnce(() => new Promise(() => {}));
    const { result } = await setup();
    await advance(9000);
    expect(result.current.noAudio).toBe(false);
    await advance(2000);
    expect(result.current.noAudio).toBe(true);
    expect(result.current.recordingLocally).toBe(true);
  });

  it("Check mic replaces a stuck open and the abandoned one records nothing", async () => {
    const contexts: { close: ReturnType<typeof vi.fn> }[] = [];
    const ports: {
      onmessage:
        | ((ev: { data: { pcm: Float32Array; capturedAt: number } }) => void)
        | null;
    }[] = [];
    let release!: () => void;
    const node = () => ({ connect: vi.fn(), disconnect: vi.fn() });
    vi.stubGlobal(
      "AudioContext",
      class {
        state = "running";
        sampleRate = 48_000;
        destination = {};
        audioWorklet = { addModule: async () => undefined };
        resume =
          contexts.length === 0
            ? () =>
                new Promise<void>((resolve) => {
                  release = resolve;
                })
            : async () => undefined;
        close = vi.fn(async () => undefined);
        createMediaStreamSource = node;
        createGain = () => ({ ...node(), gain: { value: 1 } });
        constructor() {
          contexts.push(this);
        }
      },
    );
    vi.stubGlobal(
      "AudioWorkletNode",
      class {
        port = { onmessage: null };
        connect = vi.fn();
        disconnect = vi.fn();
        constructor() {
          ports.push(this.port);
        }
      },
    );
    const { subscribeMicPcm } =
      await vi.importActual<typeof import("./graph")>("./graph");
    graphOpen
      .mockImplementationOnce(subscribeMicPcm as typeof graphOpen)
      .mockImplementationOnce(subscribeMicPcm as typeof graphOpen);
    const push = vi.spyOn(KeeperSession.prototype, "push");
    const { result } = await setup();
    await advance(11_000);
    expect(result.current.noAudio).toBe(true);
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(contexts).toHaveLength(2);
    expect(contexts[0]?.close).toHaveBeenCalled();
    expect(contexts[1]?.close).not.toHaveBeenCalled();
    expect(result.current.error).toBeNull();
    expect(result.current.recordingLocally).toBe(true);
    await act(async () => {
      release();
      await vi.advanceTimersByTimeAsync(0);
    });
    const data = new Float32Array(128).fill(0.1);
    const emit = () =>
      act(() => {
        for (const port of ports) {
          port.onmessage?.({ data: { pcm: data, capturedAt: Date.now() } });
        }
      });
    // A worklet block ending exactly at the switch belongs to the old input.
    emit();
    expect(push).not.toHaveBeenCalled();
    await advance(3);
    emit();
    expect(push).toHaveBeenCalledTimes(1);
    expect(result.current.noAudio).toBe(false);
  });

  it("re-arms when the tap reopens mid-take", async () => {
    const hook = renderHook(
      (props: { onActivity: () => void }) =>
        useKeeperCapture({
          ...args,
          enabled: true,
          stream,
          onActivity: props.onActivity,
        }),
      { initialProps: { onActivity: () => undefined } },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    await advance(3000, quiet);
    let attach!: () => void;
    graphOpen.mockImplementationOnce(async (_stream, onPcm) => {
      await new Promise<void>((resolve) => {
        attach = resolve;
      });
      graphEmit.fn = (pcm) =>
        onPcm(pcm, 48_000, performance.timeOrigin + performance.now());
      return { stop: () => undefined, resume: tapResume };
    });
    hook.rerender({ onActivity: () => undefined }); // new onActivity reopens the tap
    await advance(8000);
    expect(hook.result.current.noAudio).toBe(false);
    await act(async () => {
      attach();
      await vi.advanceTimersByTimeAsync(0);
    });
    await advance(6000, zeros);
    expect(hook.result.current.noAudio).toBe(true);
  });

  it("does not alarm on genuine quiet input", async () => {
    const { result } = await setup();
    await advance(10000, quiet);
    expect(result.current.noAudio).toBe(false);
  });

  it("clears when real signal returns", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    act(() => graphEmit.fn(quiet));
    expect(result.current.noAudio).toBe(false);
  });

  it("does not alarm while muted", async () => {
    const { result, rerender } = await setup();
    rerender({ snapshot: snap, muted: true });
    await advance(8000, zeros);
    expect(result.current.noAudio).toBe(false);
  });

  it("does not alarm when paused and pause clears the alarm", async () => {
    const { result, rerender } = await setup();
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    rerender({ snapshot: { ...snap, state: "paused" }, muted: false });
    await advance(8000, zeros);
    expect(result.current.noAudio).toBe(false);
  });

  it("Check mic success clears and zeros re-alarm", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.noAudio).toBe(false);
    expect(result.current.micCheckFailed).toBe(false);
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    expect(result.current.micCheckFailed).toBe(true);
    act(() => graphEmit.fn(quiet));
    expect(result.current.micCheckFailed).toBe(false);
  });

  it("a healthy Check mic that resolves after mute does not report failure", async () => {
    const { result, rerender } = await setup();
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    let finish!: (state: string) => void;
    tapResume.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    act(() => result.current.checkMic());
    rerender({ snapshot: snap, muted: true });
    await act(async () => {
      finish("running");
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.micCheckFailed).toBe(false);
    expect(result.current.noAudio).toBe(false);
  });

  it("Check mic reopens the tap when the browser closed its context", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    const opens = graphOpen.mock.calls.length;
    tapResume.mockResolvedValueOnce("closed");
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(graphOpen.mock.calls.length).toBe(opens + 1);
    // The new tap re-arms the watchdog: silence on it alarms again.
    await advance(6000, zeros);
    expect(result.current.noAudio).toBe(true);
    act(() => graphEmit.fn(quiet));
    expect(result.current.noAudio).toBe(false);
  });

  it("Check mic failure keeps the alarm until signal returns", async () => {
    const { result } = await setup();
    await advance(6000, zeros);
    tapResume.mockResolvedValue("suspended");
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.micCheckFailed).toBe(true);
    expect(result.current.noAudio).toBe(true);
    tapResume.mockResolvedValue("running");
    track.muted = true;
    await act(async () => {
      result.current.checkMic();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.micCheckFailed).toBe(true);
    act(() => graphEmit.fn(quiet));
    expect(result.current.noAudio).toBe(false);
    expect(result.current.micCheckFailed).toBe(false);
  });
});

describe("useKeeperCapture segment reports", () => {
  afterEach(() => vi.restoreAllMocks());
  const stream = { getTracks: () => [] } as unknown as MediaStream;
  type Report = (takeIndex: number, segments: number) => void;
  type Props = {
    snapshot: RecordSnapshot;
    enabled?: boolean;
    consented?: boolean | null;
  };
  const mount = (reportSegments: Report, props: Props) =>
    renderHook(
      ({ snapshot, enabled = true, consented = true }: Props) =>
        useKeeperCapture({
          ...args,
          snapshot,
          enabled,
          consented,
          stream,
          reportSegments,
        }),
      { initialProps: props },
    );

  const audio = () => act(() => graphEmit.fn(new Float32Array(480).fill(0.1)));
  const reported = async (
    report: ReturnType<typeof vi.fn<Report>>,
    n: number,
    takeIndex = 0,
  ) =>
    waitFor(() => {
      audio();
      expect(report).toHaveBeenCalledWith(takeIndex, n);
    });

  it("reports each segment once it has audio and sends nothing new at Stop", async () => {
    const report = vi.fn<Report>();
    const { rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    rerender({ snapshot: { ...snap, state: "paused" } });
    rerender({ snapshot: { ...snap, state: "recording" } });
    await reported(report, 2);
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(report).toHaveBeenCalledWith(0, 2));
    expect(report.mock.calls).toEqual([
      [0, 1],
      [0, 2],
    ]);
  });

  it("does not count a segment opened after a consent flip that never got audio", async () => {
    const report = vi.fn<Report>();
    const { result, rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    rerender({ snapshot: snap, consented: false });
    await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    rerender({ snapshot: snap, consented: true });
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ snapshot: { ...snap, state: "stopped" }, consented: true });
    await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    expect(report.mock.calls).toEqual([[0, 1]]);
  });

  it("reports only audio segments when a consent flip lands right at Stop", async () => {
    const report = vi.fn<Report>();
    const { result, rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    rerender({ snapshot: snap, consented: false });
    rerender({ snapshot: snap, consented: true });
    rerender({ snapshot: { ...snap, state: "stopped" }, consented: true });
    await waitFor(() => expect(result.current.recordingLocally).toBe(false));
    expect(report.mock.calls).toEqual([[0, 1]]);
  });

  it("reports zero when the only segment closed without audio", async () => {
    const report = vi.fn<Report>();
    const { result, rerender } = mount(report, { snapshot: snap });
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(report).toHaveBeenCalledWith(0, 0));
    expect(report.mock.calls).toEqual([[0, 0]]);
  });

  it("matches the room's rows without resending once they catch up", async () => {
    const report = vi.fn<Report>();
    const { rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    rerender({ snapshot: { ...snap, state: "paused" } });
    rerender({ snapshot: { ...snap, state: "recording" } });
    await reported(report, 2);
    rerender({ snapshot: { ...snap, state: "stopped" } });
    const caught = {
      ...snap,
      state: "stopped" as const,
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "",
          pauses: [],
          consented_participant_ids: ["p_g"],
          segment_reports: { p_g: 2 },
        },
      ],
    };
    rerender({ snapshot: caught });
    rerender({ snapshot: { ...caught } });
    await act(async () => {});
    expect(report.mock.calls).toEqual([
      [0, 1],
      [0, 2],
    ]);
  });

  it("reports zero when no segment ever opened", async () => {
    const report = vi.fn<Report>();
    const { rerender } = mount(report, {
      snapshot: { ...snap, state: "paused" },
    });
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(report).toHaveBeenCalledWith(0, 0));
    expect(report).toHaveBeenCalledTimes(1);
  });

  it("resends while the room's entry is behind and stops once it catches up", async () => {
    const report = vi.fn<Report>();
    const { rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    expect(report).toHaveBeenCalledTimes(1);
    const behind = {
      ...snap,
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "",
          pauses: [],
          consented_participant_ids: ["p_g"],
          segment_reports: {},
        },
      ],
    };
    rerender({ snapshot: behind });
    await waitFor(() => expect(report).toHaveBeenCalledTimes(2));
    expect(report).toHaveBeenLastCalledWith(0, 1);
    const take = first(behind.takes);
    rerender({
      snapshot: {
        ...behind,
        takes: [
          {
            ...take,
            segment_reports: { p_g: 1 },
          },
        ],
      },
    });
    expect(report).toHaveBeenCalledTimes(2);
  });

  it("resends an earlier take's lost report after a later take has reported", async () => {
    const report = vi.fn<Report>();
    const take = (take_index: number, reports = {}) => ({
      take_index,
      session_start_wall_ms: 0,
      session_start_iso: "",
      pauses: [],
      consented_participant_ids: ["p_g"],
      segment_reports: reports,
    });
    const { rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    const next = { ...snap, take_index: 1, state: "paused" as const };
    rerender({ snapshot: next });
    rerender({ snapshot: { ...next, state: "recording" } });
    await reported(report, 1, 1);
    report.mockClear();
    rerender({
      snapshot: {
        ...next,
        state: "recording",
        takes: [take(0), take(1, { p_g: 1 })],
      },
    });
    await waitFor(() => expect(report).toHaveBeenCalledWith(0, 1));
    expect(report).not.toHaveBeenCalledWith(1, 1);
  });

  it("clamps an oversized count to the server cap and stops resending once the room has it", async () => {
    const report = vi.fn<Report>();
    const { rerender } = mount(report, { snapshot: snap });
    await reported(report, 1);
    const spy = vi
      .spyOn(KeeperSession.prototype, "segmentsOpened")
      .mockReturnValue(5001);
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(report).toHaveBeenLastCalledWith(0, 5000));
    spy.mockRestore();
    const take = {
      take_index: 0,
      session_start_wall_ms: 0,
      session_start_iso: "",
      pauses: [],
      consented_participant_ids: ["p_g"],
      segment_reports: { p_g: 5000 },
    };
    const calls = report.mock.calls.length;
    rerender({ snapshot: { ...snap, state: "stopped", takes: [take] } });
    expect(report).toHaveBeenCalledTimes(calls);
  });

  it("does not resend a zero count the room has already stored", async () => {
    const report = vi.fn<Report>();
    const { rerender } = mount(report, {
      snapshot: { ...snap, state: "paused" },
    });
    rerender({ snapshot: { ...snap, state: "stopped" } });
    await waitFor(() => expect(report).toHaveBeenCalledWith(0, 0));
    const take = {
      take_index: 0,
      session_start_wall_ms: 0,
      session_start_iso: "",
      pauses: [],
      consented_participant_ids: ["p_g"],
      segment_reports: { p_g: 0 },
    };
    rerender({ snapshot: { ...snap, state: "stopped", takes: [take] } });
    rerender({ snapshot: { ...snap, state: "stopped", takes: [take] } });
    expect(report).toHaveBeenCalledTimes(1);
  });

  it("uses guest-safe error advice for a guest keeper failure and host advice for host", async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    vi.mocked(createOpfsSink)
      .mockRejectedValueOnce(new Error("Open failed: /tmp/ep/0.wav is broken"))
      .mockRejectedValueOnce(new Error("Open failed: /tmp/ep/0.wav is broken"));
    const guestHook = renderHook(() =>
      useKeeperCapture({ ...args, role: "guest", enabled: true, stream }),
    );
    await waitFor(() => {
      expect(guestHook.result.current.error).toBe(
        "Open failed. Try again in a moment.",
      );
    });
    expect(guestHook.result.current.error).not.toContain(
      "Commands and shortcuts",
    );

    const hostHook = renderHook(() =>
      useKeeperCapture({
        ...args,
        role: "host",
        participantId: "p_host",
        enabled: true,
        stream,
      }),
    );
    await waitFor(() => {
      expect(hostHook.result.current.error).toBe(
        "Open failed. Try again, or report a problem from Commands and shortcuts.",
      );
    });
  });

  it("stamps joinOffsetMs at tap attach time when the audio tap opens late", async () => {
    let now = 0;
    const clock = vi.spyOn(performance, "now").mockImplementation(() => now);
    const sink = new MemorySink();
    vi.mocked(createOpfsSink).mockResolvedValueOnce(sink);
    let attach!: () => void;
    let emitPcm!: (pcm: Float32Array, rate: number, at: number) => void;
    graphOpen.mockImplementationOnce(async (_stream, onPcm) => {
      emitPcm = onPcm;
      await new Promise<void>((resolve) => {
        attach = resolve;
      });
      return { stop: () => undefined, resume: tapResume };
    });
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    try {
      const { result, rerender } = renderHook(
        ({ snapshot }: { snapshot: RecordSnapshot }) =>
          useKeeperCapture({ ...args, enabled: true, snapshot, stream }),
        { initialProps: { snapshot: roomWord(snap.session_id, 0) } },
      );
      await waitFor(() => expect(result.current.recordingLocally).toBe(true));

      now = 5_000;
      await act(async () => {
        attach();
      });
      act(() =>
        emitPcm(
          new Float32Array(480).fill(0.1),
          48_000,
          performance.timeOrigin + now,
        ),
      );
      now = 8_300;
      rerender({
        snapshot: {
          ...roomWord(snap.session_id, now, { stopMs: now }),
          state: "stopped",
        },
      });
      await waitFor(() => expect(result.current.recordingLocally).toBe(false));
      const [, meta] = [...sink.files.entries()].find(([path]) =>
        path.endsWith(".json"),
      ) ?? ["", new Uint8Array()];
      expect(JSON.parse(new TextDecoder().decode(meta))).toMatchObject({
        joinOffsetMs: 5_000,
      });
    } finally {
      clock.mockRestore();
    }
  });

  it("still reports 0 segments at Stop even if caller nulls participantId and enabled on stop", async () => {
    const report = vi.fn<(takeIndex: number, segments: number) => void>();
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    const { result, rerender } = renderHook(
      ({
        enabled,
        participantId,
        snapshot,
      }: {
        enabled: boolean;
        participantId: string | null;
        snapshot: RecordSnapshot;
      }) =>
        useKeeperCapture({
          ...args,
          enabled,
          participantId,
          snapshot,
          stream,
          reportSegments: report,
        }),
      {
        initialProps: {
          enabled: true,
          participantId: "p_host" as string | null,
          snapshot: snap,
        },
      },
    );
    await waitFor(() => expect(result.current.recordingLocally).toBe(true));
    rerender({
      enabled: false,
      participantId: null,
      snapshot: { ...snap, state: "stopped" },
    });
    await waitFor(() => expect(report).toHaveBeenCalledWith(0, 0));
  });
});
