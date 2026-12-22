import { describe, expect, it, vi } from "vitest";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./keeper/videoCapabilities";
import {
  acquireScreenWakeLock,
  defaultBrowserVideoAdapter,
  estimateVideoBytesForTake,
  probeVideoPreflight,
  type VideoPreflightBrowserAdapter,
} from "./videoPreflight";

const GIB = 1024 * 1024 * 1024;

function makeAdapter(
  overrides: Partial<VideoPreflightBrowserAdapter> = {},
): VideoPreflightBrowserAdapter {
  return {
    isNativeApp: () => false,
    probeWorkerMediaStreamTrackProcessor: async () => true,
    hasVideoEncoder: () => true,
    supportsWebCodecsH264: async () => true,
    isMediaRecorderTypeSupported: (mime) =>
      mime === "video/mp4;codecs=avc1.640028,mp4a.40.2",
    probeOpfsWritable: async () => true,
    estimateStorage: async () => ({ quota: 25 * GIB, usage: GIB }),
    persistStorage: async () => true,
    getBattery: async () => ({ level: 0.85, charging: false }),
    hasWakeLock: () => true,
    hasPressureObserver: () => true,
    hasBackgroundFetch: () => false,
    ...overrides,
  };
}

describe("videoPreflight", () => {
  it("falls back to K3 while K2 has no MP4 muxer, even where WebCodecs passes", async () => {
    const persistStorage = vi.fn(async () => true);
    const report = await probeVideoPreflight({
      cameraGranted: true,
      cameraMaxWidth: 3840,
      cameraMaxHeight: 2160,
      cameraMaxFps: 30,
      measured4kProbe: { durationSec: 12, fps: 30, maxQueueDepth: 2 },
      pacedUplinkBps: 50_000_000,
      expectedTakeMinutes: 60,
      adapter: makeAdapter({ persistStorage }),
    });

    expect(report.capabilities.tier).toBe("K3");
    expect(report.capabilities.badge).toBe("Reduced recovery");
    expect(report.rungSelection.rung.id).toBe("1080p30");
    expect(report.storage.persisted).toBeNull();
    expect(persistStorage).not.toHaveBeenCalled();
    expect(report.storage.availableVideoBytes).toBe(
      24 * GIB - AUDIO_STORAGE_RESERVE_BYTES,
    );
    expect(report.storage.estimatedBytesNeeded).toBe(
      estimateVideoBytesForTake(report.rungSelection.rung, 60),
    );
    expect(report.storage.sufficientForExpectedTake).toBe(true);
    expect(report.battery).toEqual({
      supported: true,
      level: 0.85,
      charging: false,
    });
  });

  it("degrades Chromium-style window-only MSTP cleanly to K3 with Reduced recovery badge", async () => {
    const report = await probeVideoPreflight({
      cameraGranted: true,
      cameraMaxWidth: 3840,
      cameraMaxHeight: 2160,
      cameraMaxFps: 30,
      requestPersist: true,
      adapter: makeAdapter({
        probeWorkerMediaStreamTrackProcessor: async () => false,
        hasVideoEncoder: () => true,
        isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
      }),
    });

    expect(report.capabilities.tier).toBe("K3");
    expect(report.capabilities.badge).toBe("Reduced recovery");
    expect(report.mediaRecorderMp4MimeType).toBe("video/mp4");
    expect(report.rungSelection.rung.id).toBe("1080p30");
    expect(report.storage.persisted).toBe(true);
  });

  it("falls back to K4 on blocked OPFS, <=700 MB reserve, or denied camera", async () => {
    const opfsBlocked = await probeVideoPreflight({
      cameraGranted: true,
      adapter: makeAdapter({ probeOpfsWritable: async () => false }),
    });
    expect(opfsBlocked.capabilities.tier).toBe("K4");
    expect(opfsBlocked.capabilities.k4Reason).toBe("opfs_unavailable");

    const tightReserve = await probeVideoPreflight({
      cameraGranted: true,
      adapter: makeAdapter({
        estimateStorage: async () => ({
          quota: AUDIO_STORAGE_RESERVE_BYTES + 1024,
          usage: 1024,
        }),
      }),
    });
    expect(tightReserve.capabilities.tier).toBe("K4");
    expect(tightReserve.capabilities.k4Reason).toBe("storage_below_reserve");
    expect(tightReserve.storage.availableVideoBytes).toBe(0);
    expect(tightReserve.storage.sufficientForExpectedTake).toBe(false);

    const noBattery = await probeVideoPreflight({
      cameraGranted: false,
      adapter: makeAdapter({ getBattery: undefined }),
    });
    expect(noBattery.capabilities.tier).toBe("K4");
    expect(noBattery.capabilities.k4Reason).toBe("camera_denied");
    expect(noBattery.battery).toEqual({
      supported: false,
      level: null,
      charging: null,
    });
  });

  it("manages Screen Wake Lock idempotently and fails open when unsupported or rejected", async () => {
    const unsupported = await acquireScreenWakeLock(undefined);
    expect(unsupported.held).toBe(false);
    await expect(unsupported.release()).resolves.toBeUndefined();

    const rejected = await acquireScreenWakeLock({
      request: async () => {
        throw new DOMException("not visible", "NotAllowedError");
      },
    });
    expect(rejected.held).toBe(false);
    await expect(rejected.release()).resolves.toBeUndefined();

    const releaseSpy = vi.fn(async () => {
      throw new Error("tab already hidden");
    });
    const held = await acquireScreenWakeLock({
      request: async () => ({ released: false, release: releaseSpy }),
    });
    expect(held.held).toBe(true);
    await held.release();
    await held.release();
    expect(releaseSpy).toHaveBeenCalledTimes(1);
  });

  it("provides a safe default browser adapter and delegates OPFS probe via createOpfsSink", async () => {
    const adapter = defaultBrowserVideoAdapter();
    expect(adapter.isNativeApp?.()).toBe(false);
    expect(adapter.hasVideoEncoder?.()).toBe(false);
    await expect(
      adapter.probeWorkerMediaStreamTrackProcessor?.(),
    ).resolves.toBe(false);
    await expect(adapter.probeOpfsWritable?.()).resolves.toBe(false);

    const removeEntry = vi.fn(async () => undefined);
    const write = vi.fn(async () => undefined);
    const close = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", {
      storage: {
        getDirectory: async () => ({
          getDirectoryHandle: async () => ({
            getFileHandle: async () => ({
              createWritable: async () => ({ write, close }),
            }),
            removeEntry,
          }),
        }),
      },
    });
    try {
      await expect(adapter.probeOpfsWritable?.()).resolves.toBe(true);
      expect(write).toHaveBeenCalledTimes(1);
      expect(close).toHaveBeenCalledTimes(1);
      expect(removeEntry).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
