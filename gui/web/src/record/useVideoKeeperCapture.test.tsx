import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { fakeCamera } from "../test/fakeCamera";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import { sendCounts, testUploader } from "../test/videoSend";
import {
  createCrashableVideoStorage,
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
  type VideoSegmentStorageBackend,
} from "./index";
import type {
  BrowserVideoCaptureFactories,
  MediaRecorderLike,
} from "./keeper/browserVideoCapture";
import { concatBytes } from "./keeper/fmp4";
import type {
  SealedSegmentDescriptor,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import type { PacerClock } from "./keeper/videoUploadPacer";
import type {
  UploadSource,
  VideoSegmentUploadHandler,
} from "./upload/videoSegmentUpload";

const GIB = 1024 * 1024 * 1024;

function oneStep(
  send: (source: UploadSource, signal: AbortSignal) => Promise<void>,
): VideoSegmentUploadHandler {
  return (source) => ({
    storedBytes: () => 0,
    step: async (signal) => {
      await send(source, signal);
      return "done";
    },
  });
}

function makeMemoryWriter(): VideoWriterSink {
  const chunks = new Map<number, Uint8Array[]>();
  const disk = new Map<number, Uint8Array>();
  return {
    open: async (segmentIndex) => {
      chunks.set(segmentIndex, []);
    },
    append: (segmentIndex, data) => {
      const list = chunks.get(segmentIndex) ?? [];
      list.push(new Uint8Array(data));
      chunks.set(segmentIndex, list);
    },
    flush: async (segmentIndex) => {
      const list = chunks.get(segmentIndex) ?? [];
      const size = list.reduce((sum, item) => sum + item.byteLength, 0);
      const buf = new Uint8Array(size);
      let at = 0;
      for (const item of list) {
        buf.set(item, at);
        at += item.byteLength;
      }
      disk.set(segmentIndex, buf);
    },
    read: async (segmentIndex, start, end) =>
      (disk.get(segmentIndex) ?? new Uint8Array(0)).slice(start, end),
  };
}

function makeFakeClock(): PacerClock {
  let now = 10_000;
  return {
    nowMs: () => {
      now += 100;
      return now;
    },
    setTimer: () => 1,
    clearTimer: () => undefined,
  };
}

function makeAdapter(
  overrides: Partial<VideoPreflightBrowserAdapter> = {},
): VideoPreflightBrowserAdapter {
  return {
    isNativeApp: () => false,
    probeWorkerMediaStreamTrackProcessor: async () => true,
    hasVideoEncoder: () => true,
    supportsWebCodecsH264: async () => true,
    isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    probeOpfsWritable: async () => true,
    estimateStorage: async () => ({ quota: 30 * GIB, usage: GIB }),
    persistStorage: async () => true,
    getBattery: async () => ({ level: 0.9, charging: false }),
    hasWakeLock: () => true,
    hasPressureObserver: () => true,
    hasBackgroundFetch: () => false,
    ...overrides,
  };
}

/** The contexts of the sync sound, which a test can interrupt. */
function stubSyncSound(): { state: string }[] {
  const contexts: { state: string }[] = [];
  vi.stubGlobal(
    "AudioContext",
    class {
      state = "suspended";
      createMediaStreamDestination = () => ({
        stream: { getAudioTracks: () => [{ enabled: true }] },
      });
      createConstantSource = () => ({
        offset: { value: 1 },
        connect: () => undefined,
        start: () => undefined,
      });
      resume = async () => {
        this.state = "running";
        contexts.push(this);
      };
      close = async () => undefined;
    },
  );
  return contexts;
}

/** Gives a piece every 2 s, and the rest of the last one a moment after it was stopped. */
function tickingRecorder(): MediaRecorderLike {
  let state = "inactive";
  let startMs = 0;
  let saidSec = 0;
  let timer: ReturnType<typeof setInterval> | undefined;
  const send = (toSec: number) => {
    const piece = fmp4Fragment({
      startSec: saidSec,
      durationSec: toSec - saidSec,
    });
    const data = saidSec === 0 ? concatBytes(fmp4Init(), piece) : piece;
    saidSec = toSec;
    recorder.ondataavailable?.({
      data: { size: data.length, arrayBuffer: async () => data.slice().buffer },
    });
  };
  const recorder: MediaRecorderLike = {
    get state() {
      return state;
    },
    ondataavailable: null,
    onerror: null,
    onstop: null,
    start: () => {
      state = "recording";
      startMs = performance.now();
      timer = setInterval(() => send(saidSec + 2), 2000);
    },
    stop: () => {
      state = "inactive";
      clearInterval(timer);
      const endSec = (performance.now() - startMs) / 1000;
      setTimeout(() => {
        if (endSec > saidSec) send(endSec);
        recorder.onstop?.();
      }, 100);
    },
  };
  return recorder;
}

function flushOnStopRecorder(recording: Uint8Array): MediaRecorderLike {
  let state = "inactive";
  const recorder: MediaRecorderLike = {
    get state() {
      return state;
    },
    ondataavailable: null,
    onerror: null,
    onstop: null,
    start: () => {
      state = "recording";
    },
    stop: () => {
      state = "inactive";
      recorder.ondataavailable?.({
        data: {
          size: recording.length,
          arrayBuffer: async () => recording.slice().buffer,
        },
        timecode: 2_000,
      });
      recorder.onstop?.();
    },
  };
  return recorder;
}

describe("useVideoKeeperCapture", () => {
  it("runs zero browser probes, timers, or wake locks when enabled is false", async () => {
    const adapter: VideoPreflightBrowserAdapter = {
      probeWorkerMediaStreamTrackProcessor: vi.fn(async () => true),
      estimateStorage: vi.fn(async () => ({ quota: 10 * GIB, usage: 0 })),
      persistStorage: vi.fn(async () => true),
      getBattery: vi.fn(async () => ({ level: 1, charging: true })),
      wakeLock: { request: vi.fn() },
    };

    const { result } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: false,
        cameraGranted: true,
        adapter,
      }),
    );

    expect(result.current.enabled).toBe(false);
    expect(result.current.preflight).toBeNull();
    expect(result.current.status).toBeNull();
    expect(result.current.pacerSnapshot).toBeNull();
    expect(result.current.enqueueUpload).toBeNull();

    await act(async () => {
      await expect(result.current.runPreflight()).resolves.toBeNull();
      await expect(result.current.startRecording()).resolves.toBeNull();
    });

    expect(adapter.probeWorkerMediaStreamTrackProcessor).not.toHaveBeenCalled();
    expect(adapter.estimateStorage).not.toHaveBeenCalled();
    expect(adapter.persistStorage).not.toHaveBeenCalled();
    expect(adapter.getBattery).not.toHaveBeenCalled();
    expect(adapter.wakeLock?.request).not.toHaveBeenCalled();
  });

  it("exposes K3 Reduced recovery badge, records fragments, seals segments, and releases wake lock on stop", async () => {
    const wakeRelease = vi.fn(async () => undefined);
    const wakeRequest = vi.fn(async () => ({
      released: false,
      release: wakeRelease,
    }));
    const sealedSegments: number[] = [];

    const { result } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        cameraId: "cam-k3",
        takeIndex: 1,
        adapter: makeAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          wakeLock: { request: wakeRequest },
        }),
        writer: makeMemoryWriter(),
        digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
        pacerOptions: { clock: makeFakeClock() },
        onSegmentSealed: (seg) => sealedSegments.push(seg.segmentIndex),
      }),
    );

    await act(async () => {
      const preflight = await result.current.runPreflight();
      expect(preflight?.capabilities.tier).toBe("K3");
      expect(preflight?.capabilities.badge).toBe("Reduced recovery");
    });
    expect(result.current.tier).toBe("K3");
    expect(result.current.badge).toBe("Reduced recovery");

    await act(async () => {
      const started = await result.current.startRecording();
      expect(started?.phase).toBe("recording");
      expect(started?.reducedRecoveryBadge).toBe(true);
    });
    expect(wakeRequest).toHaveBeenCalledWith("screen");

    await act(async () => {
      await result.current.pushFragment({
        data: new Uint8Array(64).fill(7),
        durationSec: 4,
        ptsSec: 4,
      });
    });

    await act(async () => {
      const stopped = await result.current.stopRecording();
      expect(stopped?.phase).toBe("stopped");
    });
    expect(wakeRelease).toHaveBeenCalledTimes(1);
    expect(sealedSegments).toEqual([0]);
  });

  it("enforces audio upload priority by pausing video uploads while audioUploadActive is true", async () => {
    const { result } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter: makeAdapter(),
        writer: makeMemoryWriter(),
        digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
        pacerOptions: { clock: makeFakeClock() },
      }),
    );

    const ran: string[] = [];
    let videoPromise!: Promise<string>;
    let heartbeatPromise!: Promise<string>;

    act(() => {
      result.current.setAudioUploadActive(true);
      videoPromise = result.current.enqueueUpload!({
        lane: "video",
        id: "vid-1",
        byteLength: 1024,
        run: async () => {
          ran.push("video");
          return "vid";
        },
      }).promise;
      heartbeatPromise = result.current.enqueueUpload!({
        lane: "heartbeat",
        id: "hb-1",
        run: async () => {
          ran.push("heartbeat");
          return "hb";
        },
      }).promise;
    });

    await expect(heartbeatPromise).resolves.toBe("hb");
    expect(ran).toEqual(["heartbeat"]);
    expect(result.current.pacerSnapshot?.videoPausedReason).toBe(
      "high_priority_active",
    );

    await act(async () => {
      result.current.setAudioUploadActive(false);
      await expect(videoPromise).resolves.toBe("vid");
    });
    expect(ran).toEqual(["heartbeat", "video"]);
  });

  it("steps down one size at a time and tears down cleanly when disabled", async () => {
    const wakeRelease = vi.fn(async () => undefined);
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) =>
        useVideoKeeperCapture({
          enabled,
          cameraGranted: true,
          adapter: makeAdapter({
            wakeLock: {
              request: async () => ({
                released: false,
                release: wakeRelease,
              }),
            },
          }),
          writer: makeMemoryWriter(),
          digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
          pacerOptions: { clock: makeFakeClock() },
        }),
      { initialProps: { enabled: true } },
    );

    await act(async () => {
      const started = await result.current.startRecording();
      expect(started?.rung).toBe("1080p30");
    });

    await act(async () => {
      await result.current.stepDown("busy", true);
    });

    expect(result.current.status?.rung).toBe("720p30");

    await act(async () => {
      await result.current.stepDown("busy", true);
    });

    expect(result.current.status?.rung).toBe("360p30");

    rerender({ enabled: false });
    expect(result.current.status).toBeNull();
    expect(result.current.preflight).toBeNull();
    await act(async () => {
      await Promise.resolve();
    });
    expect(wakeRelease).toHaveBeenCalledTimes(1);

    // Flipping back to enabled must start fresh with no stale recording status.
    rerender({ enabled: true });
    expect(result.current.status).toBeNull();
    expect(result.current.preflight).toBeNull();
  });

  it("handles empty cameraId, wakeLock unavailability, offline audio-gate cancellation, and start/stop races", async () => {
    const wakeRequest = vi.fn(async () => ({
      released: false,
      release: vi.fn(),
    }));
    vi.stubGlobal("navigator", {
      wakeLock: { request: wakeRequest },
    });

    let resolveStorage:
      | ((v: { quota: number; usage: number }) => void)
      | undefined;
    const notices: string[] = [];

    const { result, rerender } = renderHook(
      ({
        online,
        audioUploadActive,
      }: {
        online: boolean;
        audioUploadActive: boolean;
      }) =>
        useVideoKeeperCapture({
          enabled: true,
          cameraId: "",
          cameraGranted: true,
          online,
          audioUploadActive,
          adapter: makeAdapter({
            wakeLock: undefined,
            estimateStorage: () =>
              new Promise((resolve) => {
                resolveStorage = resolve;
              }),
          }),
          writer: makeMemoryWriter(),
          digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
          pacerOptions: { clock: makeFakeClock() },
          onNotice: (n) => notices.push(n.code),
        }),
      { initialProps: { online: false, audioUploadActive: false } },
    );

    try {
      // Offline audio gate cancel clears queued audio without leaving dangling task.
      act(() => {
        result.current.setAudioUploadActive(true);
      });
      expect(result.current.pacerSnapshot?.queued.audio).toBe(1);
      act(() => {
        result.current.setAudioUploadActive(false);
      });
      expect(result.current.pacerSnapshot?.queued.audio).toBe(0);

      // Prop change overrides prior imperative setAudioUploadActive(false).
      rerender({ online: false, audioUploadActive: true });
      expect(result.current.audioUploadActive).toBe(true);
      expect(result.current.pacerSnapshot?.queued.audio).toBe(1);
      rerender({ online: false, audioUploadActive: false });
      expect(result.current.audioUploadActive).toBe(false);
      expect(result.current.pacerSnapshot?.queued.audio).toBe(0);

      // stopRecording while startRecording is awaiting preflight aborts the start cleanly.
      let pendingStart!: Promise<unknown>;
      act(() => {
        pendingStart = result.current.startRecording();
      });
      await waitFor(() => expect(resolveStorage).toBeTypeOf("function"));
      await act(async () => {
        await result.current.stopRecording();
        resolveStorage?.({ quota: 30 * GIB, usage: GIB });
        resolveStorage = undefined;
        await expect(pendingStart).resolves.toBeNull();
      });
      expect(result.current.status).toBeNull();

      // Starting normally with adapter.wakeLock omitted does NOT fall back to navigator.wakeLock
      // and surfaces wakeLockHeld=false + wake_lock_unavailable notice cleanly.
      let startPromise!: Promise<
        Awaited<ReturnType<typeof result.current.startRecording>>
      >;
      act(() => {
        startPromise = result.current.startRecording();
      });
      await waitFor(() => expect(resolveStorage).toBeTypeOf("function"));
      await act(async () => {
        resolveStorage?.({ quota: 30 * GIB, usage: GIB });
        const started = await startPromise;
        expect(started?.phase).toBe("recording");
        expect(started?.wakeLockHeld).toBe(false);
      });
      expect(wakeRequest).not.toHaveBeenCalled();
      expect(notices).toContain("wake_lock_unavailable");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("bridges an optional mediaStream through startBrowserVideoCapture and drains fragments on stop", async () => {
    const sealedSizes: number[] = [];
    const recording = concatBytes(
      fmp4Init(),
      fmp4Fragment({ startSec: 0, durationSec: 2 }),
    );
    const { result } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter: makeAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          hasVideoEncoder: () => false,
        }),
        writer: makeMemoryWriter(),
        digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
        pacerOptions: { clock: makeFakeClock() },
        mediaStream: { getVideoTracks: () => [{ id: "live-cam" }] },
        captureFactories: {
          isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
          createMediaRecorder: () => flushOnStopRecorder(recording),
        },
        onSegmentSealed: (seg) => {
          sealedSizes.push(seg.durableLenBytes);
        },
      }),
    );

    await act(async () => {
      const started = await result.current.startRecording();
      expect(started?.tier).toBe("K3");
    });

    await act(async () => {
      const stopped = await result.current.stopRecording();
      expect(stopped?.phase).toBe("stopped");
    });

    expect(sealedSizes).toEqual([recording.length]);
  });

  it("seals the fragment the recorder emits while the view unmounts", async () => {
    const sealedSizes: number[] = [];
    const recording = concatBytes(
      fmp4Init(),
      fmp4Fragment({ startSec: 0, durationSec: 2 }),
    );
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter: makeAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          hasVideoEncoder: () => false,
        }),
        writer: makeMemoryWriter(),
        digestSha256: async () => "1".padStart(64, "0"),
        pacerOptions: { clock: makeFakeClock() },
        mediaStream: { getVideoTracks: () => [{ id: "live-cam" }] },
        captureFactories: {
          isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
          createMediaRecorder: () => flushOnStopRecorder(recording),
        },
        onSegmentSealed: (seg) => {
          sealedSizes.push(seg.durableLenBytes);
        },
      }),
    );
    await act(async () => {
      await result.current.startRecording();
    });

    await act(async () => {
      unmount();
    });

    await waitFor(() => expect(sealedSizes).toEqual([recording.length]));
  });

  /** A page that records a 1080p camera with its sound, at a clock that the timers move. */
  async function recordingRoom() {
    vi.useFakeTimers();
    const contexts = stubSyncSound();
    const camera = fakeCamera(1920, 1080);
    const mediaStream = { getVideoTracks: () => [camera.track] };
    const recorders: { ids: unknown[]; bitrate?: number; sound?: number }[] =
      [];
    const segments: SealedSegmentDescriptor[] = [];
    const startMs = performance.now();
    const writer = makeMemoryWriter();
    const adapter = makeAdapter();
    const pacerOptions = { clock: makeFakeClock() };
    const captureFactories: BrowserVideoCaptureFactories = {
      isMediaRecorderTypeSupported: () => true,
      joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
      createMediaRecorder: (stream, options) => {
        recorders.push({
          ids: stream.getVideoTracks().map(({ id }) => id),
          bitrate: options.videoBitsPerSecond,
          sound: options.audioBitsPerSecond,
        });
        return tickingRecorder();
      },
    };
    const { result, rerender, unmount } = renderHook(
      ({ takeIndex }: { takeIndex: number }) =>
        useVideoKeeperCapture({
          enabled: true,
          cameraGranted: true,
          takeIndex,
          adapter,
          writer,
          digestSha256: async () => "1".padStart(64, "0"),
          pacerOptions,
          mediaStream,
          takeClockSec: () => (performance.now() - startMs) / 1000,
          captureFactories,
          onSegmentSealed: (segment) => segments.push(segment),
        }),
      { initialProps: { takeIndex: 0 } },
    );
    const run = async (step: () => Promise<unknown>) => {
      await act(async () => {
        const done = step();
        await vi.advanceTimersByTimeAsync(500);
        await done;
      });
    };
    await run(() => result.current.startRecording());
    const end = () => {
      unmount();
      vi.unstubAllGlobals();
      vi.useRealTimers();
    };
    const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    return {
      result,
      rerender,
      run,
      pass,
      end,
      camera,
      contexts,
      recorders,
      segments,
    };
  }

  it("goes on with a smaller picture in the middle of a take, with its sound and no hole", async () => {
    const room = await recordingRoom();
    const { result, run, pass, recorders, segments, camera } = room;
    try {
      await pass(9500);
      await run(() => result.current.stepDown("busy", true));
      await pass(9500);
      expect(result.current.status).toMatchObject({
        phase: "recording",
        rung: "720p30",
        load: { rung: "720p30", reason: "busy" },
      });
      await run(() => result.current.stopRecording());
      expect(recorders.map(({ ids }) => ids[0])).toEqual(["camera", "copy-1"]);
      expect(recorders.map(({ sound }) => sound)).toEqual([64_000, 64_000]);
      expect(room.contexts).toHaveLength(1);
      expect(segments.map((s) => [s.segmentIndex, s.rung])).toEqual([
        [0, "1080p30"],
        [1, "720p30"],
      ]);
      const [first, second] = segments;
      expect(first?.segmentStartedSec).toBeCloseTo(0, 0);
      // No more than the step between two pictures lies between the files.
      expect(second?.segmentStartedSec).toBeGreaterThanOrEqual(
        first?.segmentEndedSec ?? Infinity,
      );
      expect(second?.segmentStartedSec).toBeCloseTo(
        first?.segmentEndedSec ?? 0,
        1,
      );
      expect(second?.durationSec).toBeCloseTo(10, 0);
      expect(camera.copies.every(({ stopped }) => stopped)).toBe(true);
    } finally {
      room.end();
    }
  });

  it("stays at the smaller picture after a pause, and starts the next take at the full one", async () => {
    const room = await recordingRoom();
    const { result, run, pass, recorders } = room;
    try {
      await pass(4000);
      await run(() => result.current.stepDown("busy", true));
      await run(() => result.current.stopRecording());
      await run(() => result.current.startRecording());
      expect(result.current.status).toMatchObject({
        rung: "720p30",
        load: { rung: "720p30", reason: "busy" },
      });
      expect(recorders.at(-1)?.ids[0]).toBe("copy-2");
      await pass(4000);
      await run(() => result.current.stopRecording());
      room.rerender({ takeIndex: 1 });
      await run(() => result.current.startRecording());
      expect(result.current.status).toMatchObject({
        rung: "1080p30",
        load: null,
      });
      expect(recorders.at(-1)?.ids[0]).toBe("camera");
    } finally {
      room.end();
    }
  });

  it("ends the video below the smallest picture, for the rest of the take", async () => {
    const room = await recordingRoom();
    const { result, run, pass, recorders, segments } = room;
    try {
      for (let i = 0; i < 3; i += 1) {
        await pass(4000);
        await run(() => result.current.stepDown("busy", true));
      }
      expect(result.current.status).toMatchObject({
        videoStopped: true,
        load: { rung: "audio-only", reason: "busy" },
      });
      // Also what the recorder still held is there.
      expect(segments.map((s) => s.rung)).toEqual([
        "1080p30",
        "720p30",
        "360p30",
      ]);
      expect(segments.at(-1)?.durationSec).toBeCloseTo(4.5, 0);
      await run(() => result.current.stopRecording());
      await run(() => result.current.startRecording());
      expect(result.current.status?.videoStopped).toBe(true);
      expect(recorders).toHaveLength(3);
      room.rerender({ takeIndex: 1 });
      await run(() => result.current.startRecording());
      expect(result.current.status).toMatchObject({ rung: "1080p30" });
    } finally {
      room.end();
    }
  });

  it("records on with the picture alone, in a segment of its own, when the sound stalls", async () => {
    vi.useFakeTimers();
    const contexts = stubSyncSound();
    let clockSec = 10;
    const bitrates: (number | undefined)[] = [];
    const spans: [number, number][] = [];
    const recording = concatBytes(
      fmp4Init(),
      fmp4Fragment({ startSec: 0, durationSec: 2 }),
    );
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter: makeAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
        }),
        writer: makeMemoryWriter(),
        digestSha256: async () => "1".padStart(64, "0"),
        pacerOptions: { clock: makeFakeClock() },
        mediaStream: { getVideoTracks: () => [{ id: "live-cam" }] },
        takeClockSec: () => clockSec,
        captureFactories: {
          isMediaRecorderTypeSupported: () => true,
          joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
          createMediaRecorder: (_stream, options) => {
            bitrates.push(options.audioBitsPerSecond);
            return flushOnStopRecorder(recording);
          },
        },
        onSegmentSealed: (segment) =>
          spans.push([segment.segmentIndex, segment.segmentStartedSec]),
      }),
    );
    try {
      await act(async () => {
        await result.current.startRecording();
      });
      clockSec = 17;
      for (const context of contexts) context.state = "interrupted";
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(bitrates).toEqual([64_000, undefined]);
      expect(result.current.status?.phase).toBe("recording");
      // Without sound there is nothing left to stall.
      await act(() => vi.advanceTimersByTimeAsync(60_000));
      expect(bitrates).toHaveLength(2);
      await act(async () => {
        await result.current.stopRecording();
      });
      expect(spans.map(([index]) => index)).toEqual([0, 1]);
      expect(spans[1]?.[1]).toBeGreaterThanOrEqual(17);
    } finally {
      unmount();
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });

  it("keeps the last pictures when a pause meets a recorder that is stopping, and doesn't start again", async () => {
    vi.useFakeTimers();
    const contexts = stubSyncSound();
    const sizes: number[] = [];
    const recording = concatBytes(
      fmp4Init(),
      fmp4Fragment({ startSec: 0, durationSec: 2 }),
    );
    let made = 0;
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter: makeAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
        }),
        writer: makeMemoryWriter(),
        digestSha256: async () => "1".padStart(64, "0"),
        pacerOptions: { clock: makeFakeClock() },
        mediaStream: { getVideoTracks: () => [{ id: "live-cam" }] },
        captureFactories: {
          isMediaRecorderTypeSupported: () => true,
          joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
          createMediaRecorder: () => {
            made += 1;
            const recorder = flushOnStopRecorder(recording);
            const { stop } = recorder;
            recorder.stop = () => setTimeout(() => stop?.call(recorder), 1000);
            return recorder;
          },
        },
        onSegmentSealed: (segment) => sizes.push(segment.durableLenBytes),
      }),
    );
    try {
      await act(async () => {
        await result.current.startRecording();
      });
      // After 2 s without its sound the recorder is asked to stop.
      for (const context of contexts) context.state = "interrupted";
      await act(() => vi.advanceTimersByTimeAsync(2500));
      await act(async () => {
        const paused = result.current.stopRecording();
        await vi.advanceTimersByTimeAsync(5000);
        await paused;
      });
      expect(sizes).toEqual([recording.length]);
      expect(made).toBe(1);
      expect(result.current.status?.phase).toBe("stopped");
    } finally {
      unmount();
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });

  it("clears runtimeRef and surfaces error if startBrowserVideoCapture throws during startRecording", async () => {
    const { result } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter: makeAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          hasVideoEncoder: () => false,
          isMediaRecorderTypeSupported: () => true,
        }),
        writer: makeMemoryWriter(),
        pacerOptions: { clock: makeFakeClock() },
        mediaStream: { getVideoTracks: () => [{ id: "live-cam" }] },
        captureFactories: {
          isMediaRecorderTypeSupported: () => false,
          createMediaRecorder: () => {
            throw new Error("recorder start failed");
          },
        },
      }),
    );

    await act(async () => {
      await expect(result.current.startRecording()).resolves.toBeNull();
    });

    expect(result.current.status).toBeNull();
    expect(result.current.error).toMatch(/recorder start failed/);
  });

  it("auto-wires OPFS storageBackend, falls back cleanly on invalid IDs or denied OPFS, and closes handles on rollover/disable/unmount", async () => {
    const closeCounts: number[] = [];
    const baseStorage = createCrashableVideoStorage();
    const trackedBackend: VideoSegmentStorageBackend = {
      ...baseStorage,
      openSegmentFile: async (segmentIndex) => {
        const idx = closeCounts.length;
        closeCounts.push(0);
        const inner = await baseStorage.openSegmentFile(segmentIndex);
        return {
          ...inner,
          close: async () => {
            closeCounts[idx] = (closeCounts[idx] ?? 0) + 1;
            await inner.close();
          },
        };
      },
    };

    const { result, rerender, unmount } = renderHook(
      ({
        enabled,
        takeIndex,
        sessionId,
        participantId,
      }: {
        enabled: boolean;
        takeIndex: number;
        sessionId: string;
        participantId: string;
      }) =>
        useVideoKeeperCapture({
          enabled,
          sessionId,
          participantId,
          takeIndex,
          cameraGranted: true,
          adapter: makeAdapter(),
          storageBackend: trackedBackend,
          digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
          pacerOptions: { clock: makeFakeClock() },
        }),
      {
        initialProps: {
          enabled: true,
          takeIndex: 0,
          sessionId: "room-opfs-1",
          participantId: "p_1",
        },
      },
    );

    expect(result.current.storageMode).toBe("opfs");

    await act(async () => {
      await result.current.startRecording();
      await result.current.pushFragment({
        data: new Uint8Array([9, 8, 7, 6]),
        durationSec: 2,
        ptsSec: 2,
      });
    });

    expect(baseStorage.inspectRawFile(0)).toEqual(new Uint8Array([9, 8, 7, 6]));
    expect(closeCounts).toEqual([0]);

    await act(async () => {
      await result.current.stopRecording();
    });

    // Take rollover must trigger closeAll() on take 0's owned writer.
    rerender({
      enabled: true,
      takeIndex: 1,
      sessionId: "room-opfs-1",
      participantId: "p_1",
    });

    await waitFor(() => {
      expect(closeCounts[0]).toBe(1);
    });

    // Start take 1 and verify disable closes its handle cleanly.
    await act(async () => {
      await result.current.startRecording();
      await result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: 2,
        ptsSec: 2,
      });
    });
    expect(closeCounts).toHaveLength(3);
    expect(closeCounts[2]).toBe(0);

    rerender({
      enabled: false,
      takeIndex: 1,
      sessionId: "room-opfs-1",
      participantId: "p_1",
    });

    await waitFor(() => {
      expect(closeCounts[1]).toBe(1);
    });
    expect(result.current.storageMode).toBe("memory");

    unmount();

    // Missing or invalid identifiers / denied OPFS fall back gracefully to memory.
    const origNav = globalThis.navigator;
    vi.stubGlobal("navigator", {
      storage: {
        getDirectory: vi.fn(async () => {
          throw new DOMException("Denied", "SecurityError");
        }),
      },
    });
    try {
      const invalidIds = renderHook(() =>
        useVideoKeeperCapture({
          enabled: true,
          sessionId: "../escape",
          participantId: "p_ok",
          takeIndex: 0,
          cameraGranted: true,
          adapter: makeAdapter(),
        }),
      );
      expect(invalidIds.result.current.storageMode).toBe("memory");
      invalidIds.unmount();

      const deniedHook = renderHook(() =>
        useVideoKeeperCapture({
          enabled: true,
          sessionId: "room-denied",
          participantId: "p_ok",
          takeIndex: 0,
          cameraGranted: true,
          adapter: makeAdapter(),
        }),
      );
      expect(deniedHook.result.current.storageMode).toBe("opfs");
      await act(async () => {
        const started = await deniedHook.result.current.startRecording();
        expect(started?.phase).toBe("recording");
      });
      expect(deniedHook.result.current.storageMode).toBe("memory");
      deniedHook.unmount();
    } finally {
      vi.stubGlobal("navigator", origNav);
    }
  });

  it("enqueues sealed segments onto pacer behind audioUploadActive, tracks retry recovery, and runs OPFS crash recovery", async () => {
    const storage = createCrashableVideoStorage();
    const uploadedPayloads: Uint8Array[] = [];
    let shouldFail = true;
    let currentAudioActive = true;

    const { result, rerender, unmount } = renderHook(
      ({ audioUploadActive }: { audioUploadActive: boolean }) =>
        useVideoKeeperCapture({
          enabled: true,
          sessionId: "room-pace-1",
          participantId: "p_pace",
          takeIndex: 0,
          cameraGranted: true,
          audioUploadActive,
          adapter: makeAdapter(),
          storageBackend: storage,
          digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
          pacerOptions: {
            clock: makeFakeClock(),
            defaultRetry: { maxAttempts: 1 },
          },
          uploader: testUploader(
            oneStep(async ({ read }) => {
              const bytes = await read(0, 1024);
              if (shouldFail) {
                throw new Error("Transient upload failure");
              }
              uploadedPayloads.push(bytes);
            }),
          ),
        }),
      { initialProps: { audioUploadActive: currentAudioActive } },
    );

    await act(async () => {
      await result.current.startRecording();
      await result.current.pushFragment({
        data: new Uint8Array([10, 20, 30, 40]),
        durationSec: 2,
        ptsSec: 2,
      });
      await result.current.stopRecording();
    });

    // Video segment upload must stay queued while audioUploadActive holds the gate.
    expect(uploadedPayloads).toHaveLength(0);
    expect(result.current.pacerSnapshot?.queued.video).toBe(1);
    expect(result.current.pacerSnapshot?.videoPausedReason).toBe(
      "high_priority_active",
    );

    // Clearing audioUploadActive lets the pacer dispatch the video upload (which transiently fails).
    currentAudioActive = false;
    rerender({ audioUploadActive: false });

    await waitFor(() => {
      expect(sendCounts(result.current.send).failed).toBe(1);
    });
    expect(sendCounts(result.current.send).uploaded).toBe(0);

    // Recover and retry failed uploads.
    shouldFail = false;
    await act(async () => {
      result.current.retryFailedUploads();
    });

    await waitFor(() => {
      expect(sendCounts(result.current.send).uploaded).toBe(1);
    });
    expect(sendCounts(result.current.send).failed).toBe(0);
    expect(uploadedPayloads).toEqual([new Uint8Array([10, 20, 30, 40])]);

    // Crash recovery truncates unflushed trailing bytes past durableLenBytes.
    storage.simulateCrashWrite(0, new Uint8Array([99, 100, 101]));
    expect(storage.inspectRawFile(0)).toEqual(
      new Uint8Array([10, 20, 30, 40, 99, 100, 101]),
    );

    let reports: readonly {
      segmentIndex: number;
      observedBytes: number;
      truncatedToBytes: number;
      discardedTrailingBytes: number;
    }[] = [];
    await act(async () => {
      reports = await result.current.recoverSegments([
        { segmentIndex: 0, durableLenBytes: 4 },
      ]);
    });

    expect(reports).toEqual([
      {
        segmentIndex: 0,
        observedBytes: 7,
        truncatedToBytes: 4,
        discardedTrailingBytes: 3,
      },
    ]);
    expect(storage.inspectRawFile(0)).toEqual(new Uint8Array([10, 20, 30, 40]));

    unmount();
  });

  it("keeps each take's own fallback writer and failed uploads across takeIndex rollovers in memory mode", async () => {
    const uploadedTakes: number[] = [];
    const { result, rerender, unmount } = renderHook(
      ({ takeIndex }: { takeIndex: number }) =>
        useVideoKeeperCapture({
          enabled: true,
          takeIndex,
          cameraGranted: true,
          adapter: makeAdapter(),
          digestSha256: async (idx) => (idx + 1).toString(16).padStart(64, "0"),
          pacerOptions: {
            clock: makeFakeClock(),
            defaultRetry: { maxAttempts: 1 },
          },
          uploader: testUploader(
            oneStep(async ({ segment, read }) => {
              const bytes = await read(0, 64);
              uploadedTakes.push(bytes[0] ?? -1);
              if (segment.segment === 0 && (bytes[0] ?? 0) === 11) {
                throw new Error("Take 0 failure");
              }
            }),
          ),
        }),
      { initialProps: { takeIndex: 0 } },
    );

    expect(result.current.storageMode).toBe("memory");
    await act(async () => {
      await result.current.startRecording();
      await result.current.pushFragment({
        data: new Uint8Array([11, 22]),
        durationSec: 2,
        ptsSec: 2,
      });
      await result.current.stopRecording();
    });
    await waitFor(() => expect(sendCounts(result.current.send).failed).toBe(1));

    rerender({ takeIndex: 1 });
    expect(sendCounts(result.current.send).failed).toBe(1);
    await act(async () => {
      await result.current.startRecording();
      await result.current.pushFragment({
        data: new Uint8Array([33, 44]),
        durationSec: 2,
        ptsSec: 2,
      });
      await result.current.stopRecording();
    });
    await waitFor(() =>
      expect(sendCounts(result.current.send).uploaded).toBe(1),
    );
    await act(async () => {
      result.current.retryFailedUploads();
    });
    await waitFor(() => expect(uploadedTakes).toHaveLength(3));
    expect(uploadedTakes).toEqual([11, 33, 11]);
    unmount();
  });

  it("retires late OPFS writers and in-flight recoverSegments handles cleanly on unmount", async () => {
    const base = createCrashableVideoStorage();
    let openHandles = 0;
    let releaseGetDir!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseGetDir = resolve;
    });
    const delayedBackend: VideoSegmentStorageBackend = {
      ...base,
      openSegmentFile: async (idx) => {
        await gate;
        const handle = await base.openSegmentFile(idx);
        openHandles += 1;
        return {
          ...handle,
          close: () => {
            openHandles -= 1;
            return handle.close();
          },
        };
      },
    };

    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        enabled: true,
        sessionId: "room-rec-1",
        participantId: "p_rec",
        takeIndex: 0,
        storageBackend: delayedBackend,
      }),
    );
    const pending = result.current.recoverSegments([
      { segmentIndex: 0, durableLenBytes: 4 },
    ]);
    await Promise.resolve();
    unmount();
    releaseGetDir();
    await pending;
    await waitFor(() => expect(openHandles).toBe(0));
  });
});

describe("useVideoKeeperCapture upload pipe defects", () => {
  function hookOptions() {
    return {
      enabled: true,
      cameraGranted: true,
      adapter: makeAdapter(),
      digestSha256: async (idx: number) =>
        (idx + 1).toString(16).padStart(64, "0"),
      pacerOptions: { clock: makeFakeClock() },
    };
  }

  type Keeper = ReturnType<typeof useVideoKeeperCapture>;

  async function recordSegment(keeper: () => Keeper, data: Uint8Array) {
    await act(async () => {
      await keeper().startRecording();
      await keeper().pushFragment({ data, durationSec: 2, ptsSec: 2 });
      await keeper().stopRecording();
    });
  }

  it("uploads a segment one pacer task per step so queued audio goes before the next step", async () => {
    const order: string[] = [];
    let releaseAudio!: () => void;
    const audioGate = new Promise<void>((resolve) => {
      releaseAudio = resolve;
    });
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        uploader: testUploader(() => {
          let steps = 0;
          return {
            storedBytes: () => 0,
            step: async () => {
              order.push("video");
              steps += 1;
              if (steps === 1) {
                void result.current.enqueueUpload!({
                  lane: "audio",
                  id: "audio-part",
                  run: async () => {
                    order.push("audio-start");
                    await audioGate;
                    order.push("audio-end");
                  },
                }).promise;
              }
              return steps < 3 ? "more" : "done";
            },
          };
        }),
      }),
    );

    await recordSegment(() => result.current, new Uint8Array(8));
    await waitFor(() => expect(order).toContain("audio-start"));
    await act(async () => {
      releaseAudio();
    });
    await waitFor(() =>
      expect(sendCounts(result.current.send).uploaded).toBe(1),
    );

    expect(order).toEqual([
      "video",
      "audio-start",
      "audio-end",
      "video",
      "video",
    ]);
    unmount();
  });

  it("hands the upload handler the pacer abort signal", async () => {
    const calls: AbortSignal[] = [];
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        uploader: testUploader(
          oneStep(async (_source, signal) => {
            calls.push(signal);
          }),
        ),
      }),
    );

    await recordSegment(() => result.current, new Uint8Array(8));
    await waitFor(() => expect(calls).toHaveLength(1));

    expect(calls[0]).toBeInstanceOf(AbortSignal);
    unmount();
  });

  it("runs one video upload at a time by default", async () => {
    let started = 0;
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        uploader: testUploader(
          oneStep(async () => {
            started += 1;
            await gate;
          }),
        ),
      }),
    );

    await recordSegment(() => result.current, new Uint8Array([1]));
    await recordSegment(() => result.current, new Uint8Array([2]));
    await waitFor(() => expect(started).toBeGreaterThan(0));

    expect(result.current.pacerSnapshot?.active.video).toBe(1);
    await act(async () => {
      release();
    });
    unmount();
  });

  it("finishes a take 0 upload after take 1 begins", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const reads: number[][] = [];
    const errors: string[] = [];
    let entered = false;
    const storage = createCrashableVideoStorage();
    const { result, rerender, unmount } = renderHook(
      ({ takeIndex }: { takeIndex: number }) =>
        useVideoKeeperCapture({
          ...hookOptions(),
          sessionId: "room-takes",
          participantId: "p_takes",
          takeIndex,
          storageBackend: storage,
          uploader: testUploader(
            oneStep(async ({ read }) => {
              entered = true;
              await gate;
              try {
                reads.push(Array.from(await read(0, 4)));
              } catch (err) {
                errors.push((err as Error).message);
                throw err;
              }
            }),
          ),
        }),
      { initialProps: { takeIndex: 0 } },
    );

    await recordSegment(() => result.current, new Uint8Array([1, 2, 3, 4]));
    await waitFor(() => expect(entered).toBe(true));
    rerender({ takeIndex: 1 });
    await act(async () => {
      release();
    });
    await waitFor(() => expect(reads.length + errors.length).toBe(1));

    expect(errors).toEqual([]);
    expect(reads).toEqual([[1, 2, 3, 4]]);
    await waitFor(() =>
      expect(sendCounts(result.current.send).uploaded).toBe(1),
    );
    unmount();
  });

  it("keeps a failed take 0 upload retryable after take 1 begins", async () => {
    let fail = true;
    const { result, rerender, unmount } = renderHook(
      ({ takeIndex }: { takeIndex: number }) =>
        useVideoKeeperCapture({
          ...hookOptions(),
          takeIndex,
          writer: makeMemoryWriter(),
          pacerOptions: {
            clock: makeFakeClock(),
            defaultRetry: { maxAttempts: 1 },
          },
          uploader: testUploader(
            oneStep(async () => {
              if (fail) throw new Error("Network down");
            }),
          ),
        }),
      { initialProps: { takeIndex: 0 } },
    );

    await recordSegment(() => result.current, new Uint8Array([1]));
    await waitFor(() => expect(sendCounts(result.current.send).failed).toBe(1));
    rerender({ takeIndex: 1 });

    expect(sendCounts(result.current.send).failed).toBe(1);
    fail = false;
    await act(async () => {
      result.current.retryFailedUploads();
    });
    await waitFor(() =>
      expect(sendCounts(result.current.send).uploaded).toBe(1),
    );
    unmount();
  });

  it("starts at the true clock again after a pause it heard of late", async () => {
    let clockSec = 30;
    const spans: [number, number, number][] = [];
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        takeClockSec: () => clockSec,
        // The room paused at 31 s.
        askedForSec: (take, startSec, lengthSec) =>
          take === 0 && startSec === 30 ? 1 : lengthSec,
        onSegmentSealed: (segment) =>
          spans.push([
            segment.segmentStartedSec,
            segment.segmentEndedSec,
            segment.durableLenBytes,
          ]),
      }),
    );
    await act(async () => {
      await result.current.startRecording();
      for (const ptsSec of [2, 4, 6]) {
        await result.current.pushFragment({
          data: new Uint8Array(5),
          durationSec: 2,
          ptsSec,
        });
      }
      await result.current.stopRecording();
    });
    clockSec = 31.1;
    await recordSegment(() => result.current, new Uint8Array([2]));
    expect(spans).toEqual([
      [30, 31, 5],
      [31.1, 33.1, 1],
    ]);
    unmount();
  });

  it("starts at the true clock after a pause it missed, and keeps all up to the next one", async () => {
    let clockSec = 0;
    const kept: [number, number][] = [];
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        takeClockSec: () => clockSec,
        // The room paused at 26 s of its clock.
        askedForSec: (_take, startSec, lengthSec) =>
          Math.min(lengthSec, 26 - startSec),
        onSegmentSealed: (segment) =>
          kept.push([segment.segmentStartedSec, segment.durableLenBytes]),
      }),
    );
    const recordFor = async (lengthSec: number) => {
      await act(async () => {
        await result.current.startRecording();
        for (let ptsSec = 2; ptsSec <= lengthSec; ptsSec += 2) {
          await result.current.pushFragment({
            data: new Uint8Array(5),
            durationSec: 2,
            ptsSec,
          });
        }
        await result.current.stopRecording();
      });
    };
    // Offline over a pause of 10 s: 20 s of picture, 10 s on the room's clock.
    await recordFor(20);
    clockSec = 10;
    await recordFor(16);
    expect(kept).toEqual([
      [0, 50],
      [10, 40],
    ]);
    unmount();
  });

  it("starts a camera enabled mid-take at the take recording clock, not at zero", async () => {
    let clockSec = 30;
    const spans: [number, number][] = [];
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        takeClockSec: () => clockSec,
        onSegmentSealed: (segment) =>
          spans.push([segment.segmentStartedSec, segment.segmentEndedSec]),
      }),
    );

    await recordSegment(() => result.current, new Uint8Array([1]));
    clockSec = 45;
    await recordSegment(() => result.current, new Uint8Array([2]));

    expect(spans).toEqual([
      [30, 32],
      [45, 47],
    ]);
    unmount();
  });

  it.each([
    ["sessionId", { sessionId: "room-b", participantId: "p_a" }],
    ["participantId", { sessionId: "room-a", participantId: "p_b" }],
  ])("starts take progress over when %s changes mid-take", async (_, next) => {
    let clockSec = 100;
    const spans: [number, number, number][] = [];
    const { result, rerender, unmount } = renderHook(
      (scope: { sessionId: string; participantId: string }) =>
        useVideoKeeperCapture({
          ...hookOptions(),
          ...scope,
          writer: makeMemoryWriter(),
          takeClockSec: () => clockSec,
          onSegmentSealed: (segment) =>
            spans.push([
              segment.segmentIndex,
              segment.segmentStartedSec,
              segment.segmentEndedSec,
            ]),
        }),
      { initialProps: { sessionId: "room-a", participantId: "p_a" } },
    );

    await act(async () => {
      await result.current.startRecording();
      await result.current.pushFragment({
        data: new Uint8Array([1]),
        durationSec: 2,
        ptsSec: 2,
      });
    });
    rerender(next);
    clockSec = 0;
    await act(async () => {
      await result.current.stopRecording();
    });
    await recordSegment(() => result.current, new Uint8Array([2]));

    expect(spans).toEqual([
      [0, 100, 102],
      [0, 0, 2],
    ]);
    unmount();
  });

  it("does not call a memory-held take's bytes saved after the take changes", async () => {
    vi.stubGlobal("navigator", {
      storage: {
        getDirectory: async () => {
          throw new DOMException("Denied", "SecurityError");
        },
      },
    });
    try {
      const { result, rerender, unmount } = renderHook(
        ({ takeIndex }: { takeIndex: number }) =>
          useVideoKeeperCapture({
            ...hookOptions(),
            sessionId: "room-denied",
            participantId: "p_ok",
            takeIndex,
          }),
        { initialProps: { takeIndex: 0 } },
      );
      await recordSegment(() => result.current, new Uint8Array([1, 2]));
      expect(result.current.storageMode).toBe("memory");

      rerender({ takeIndex: 1 });

      expect(result.current.status?.totalDurableBytes).toBe(2);
      expect(result.current.storageMode).toBe("memory");
      unmount();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("frees a sealed segment's file and still sends it after the take changes", async () => {
    const base = createCrashableVideoStorage();
    let closed = 0;
    const storage: VideoSegmentStorageBackend = {
      ...base,
      openSegmentFile: async (idx) => {
        const handle = await base.openSegmentFile(idx);
        return {
          ...handle,
          close: async () => {
            closed += 1;
            await handle.close();
          },
        };
      },
    };
    let fail = true;
    const { result, rerender, unmount } = renderHook(
      ({ takeIndex }: { takeIndex: number }) =>
        useVideoKeeperCapture({
          ...hookOptions(),
          sessionId: "room-hold",
          participantId: "p_hold",
          takeIndex,
          storageBackend: storage,
          pacerOptions: {
            clock: makeFakeClock(),
            defaultRetry: { maxAttempts: 1 },
          },
          uploader: testUploader(
            oneStep(async ({ read }) => {
              await read(0, 1);
              if (fail) throw new Error("Network down");
            }),
          ),
        }),
      { initialProps: { takeIndex: 0 } },
    );

    await recordSegment(() => result.current, new Uint8Array([1]));
    await waitFor(() => expect(sendCounts(result.current.send).failed).toBe(1));
    rerender({ takeIndex: 1 });
    await act(async () => {
      await Promise.resolve();
    });
    expect(closed).toBe(1);

    fail = false;
    await act(async () => {
      result.current.retryFailedUploads();
    });
    await waitFor(() =>
      expect(sendCounts(result.current.send).uploaded).toBe(1),
    );
    unmount();
  });

  it("retries from the failed step instead of resending the earlier ones", async () => {
    const parts: number[] = [];
    let fail = true;
    const { result, unmount } = renderHook(() =>
      useVideoKeeperCapture({
        ...hookOptions(),
        writer: makeMemoryWriter(),
        pacerOptions: {
          clock: makeFakeClock(),
          defaultRetry: { maxAttempts: 1 },
        },
        uploader: testUploader(() => {
          let part = 1;
          return {
            storedBytes: () => 0,
            step: async () => {
              parts.push(part);
              if (fail && part === 2) throw new Error("Network down");
              part += 1;
              return part > 3 ? "done" : "more";
            },
          };
        }),
      }),
    );

    await recordSegment(() => result.current, new Uint8Array(8));
    await waitFor(() => expect(sendCounts(result.current.send).failed).toBe(1));
    fail = false;
    await act(async () => {
      result.current.retryFailedUploads();
    });
    await waitFor(() =>
      expect(sendCounts(result.current.send).uploaded).toBe(1),
    );

    expect(parts).toEqual([1, 2, 2, 3]);
    unmount();
  });
});
