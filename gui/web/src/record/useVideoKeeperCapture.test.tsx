import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
} from "./index";
import type { VideoWriterSink } from "./keeper/videoKeeperRuntime";
import type { PacerClock } from "./keeper/videoUploadPacer";

const GIB = 1024 * 1024 * 1024;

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
        bucketConfigured: false,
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

  it("steps down rung cleanly on pressure signals and tears down cleanly when disabled", async () => {
    const wakeRelease = vi.fn(async () => undefined);
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) =>
        useVideoKeeperCapture({
          enabled,
          cameraGranted: true,
          cameraMaxWidth: 3840,
          cameraMaxHeight: 2160,
          cameraMaxFps: 30,
          measured4kProbe: { durationSec: 12, fps: 30, maxQueueDepth: 2 },
          pacedUplinkBps: 50_000_000,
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
      expect(started?.rung).toBe("4k30");
    });

    await act(async () => {
      await result.current.reportPressure({
        freeBytes: 10 * GIB,
        computePressure: "critical",
      });
    });

    expect(result.current.status?.rung).toBe("1080p60");

    await act(async () => {
      await result.current.reportPressure({
        freeBytes: 10 * GIB,
        computePressure: "critical",
      });
    });

    expect(result.current.status?.rung).toBe("1080p30");

    rerender({ enabled: false });
    expect(result.current.status).toBeNull();
    expect(result.current.preflight).toBeNull();
    await act(async () => {
      await Promise.resolve();
    });
    expect(wakeRelease).toHaveBeenCalledTimes(1);
  });
});
