import { describe, expect, it } from "vitest";
import {
  AUDIO_STORAGE_RESERVE_BYTES,
  detectVideoKeeperCapabilities,
  type KeeperEnvironmentInput,
  passes4kEncodeProbe,
  pickSupportedMediaRecorderMp4Mime,
  projectedBacklogSecAfterStop,
  selectInitialVideoRung,
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_CAPTURE_SEGMENT_SEC,
  VIDEO_RUNG_SPECS,
} from "./videoCapabilities";

const HEALTHY_STORAGE = {
  quotaBytes: 20 * 1024 * 1024 * 1024,
  usageBytes: 1 * 1024 * 1024 * 1024,
};

function baseEnv(
  overrides: Partial<KeeperEnvironmentInput> = {},
): KeeperEnvironmentInput {
  return {
    cameraGranted: true,
    workerHasMediaStreamTrackProcessor: true,
    hasVideoEncoder: true,
    supportsWebCodecsH264: true,
    hasWebCodecsMp4Muxer: true,
    mediaRecorderMp4MimeType: "video/mp4;codecs=avc1.640028,mp4a.40.2",
    opfsWritable: true,
    storageEstimate: HEALTHY_STORAGE,
    signals: {
      wakeLock: true,
      pressureObserver: false,
      backgroundFetch: false,
    },
    ...overrides,
  };
}

describe("detectVideoKeeperCapabilities", () => {
  it("never picks K2 without an MP4 muxer, even where WebCodecs is complete", () => {
    expect(
      detectVideoKeeperCapabilities(
        baseEnv({ hasWebCodecsMp4Muxer: undefined }),
      ).tier,
    ).toBe("K3");
    expect(
      detectVideoKeeperCapabilities(
        baseEnv({
          hasWebCodecsMp4Muxer: undefined,
          mediaRecorderMp4MimeType: null,
        }),
      ).tier,
    ).toBe("K4");
  });

  it("selects K1 for native app builds when camera and 700 MB reserve hold", () => {
    const report = detectVideoKeeperCapabilities(
      baseEnv({
        isNativeApp: true,
        workerHasMediaStreamTrackProcessor: false,
        hasVideoEncoder: false,
        opfsWritable: false,
      }),
    );
    expect(report.tier).toBe("K1");
    expect(report.badge).toBeNull();
    expect(report.lossWindowSec).toBe(2);
    expect(report.fragmentSec).toBe(VIDEO_CAPTURE_FRAGMENT_SEC);
    expect(report.segmentSec).toBe(VIDEO_CAPTURE_SEGMENT_SEC);
  });

  it("picks K2 only when BOTH Worker MediaStreamTrackProcessor and VideoEncoder are supported", () => {
    const safariK2 = detectVideoKeeperCapabilities(baseEnv());
    expect(safariK2.tier).toBe("K2");
    expect(safariK2.badge).toBeNull();
    expect(safariK2.lossWindowSec).toBe(2.5);
    expect(safariK2.audioReserveBytes).toBe(AUDIO_STORAGE_RESERVE_BYTES);

    // Spike S3 finding: Chromium exposes MSTP on Window, NOT inside Worker -> MUST degrade to K3, never K2.
    const chromiumK3 = detectVideoKeeperCapabilities(
      baseEnv({
        workerHasMediaStreamTrackProcessor: false,
        hasVideoEncoder: true,
        signals: {
          wakeLock: true,
          pressureObserver: true,
          backgroundFetch: true,
        },
      }),
    );
    expect(chromiumK3.tier).toBe("K3");
    expect(chromiumK3.badge).toBe("Reduced recovery");
    expect(chromiumK3.lossWindowSec).toBe(10);
    expect(chromiumK3.mediaRecorderMimeType).toBe(
      "video/mp4;codecs=avc1.640028,mp4a.40.2",
    );

    // Worker MSTP without VideoEncoder also drops to K3.
    const noEncoderK3 = detectVideoKeeperCapabilities(
      baseEnv({ hasVideoEncoder: false }),
    );
    expect(noEncoderK3.tier).toBe("K3");
    expect(noEncoderK3.badge).toBe("Reduced recovery");

    // WebCodecs present but H.264 unsupported drops to K3.
    const noH264K3 = detectVideoKeeperCapabilities(
      baseEnv({ supportsWebCodecsH264: false }),
    );
    expect(noH264K3.tier).toBe("K3");
  });

  it("falls back to K4 with explicit reason on denied camera, <=700 MB reserve, non-writable OPFS, or unsupported browser", () => {
    const denied = detectVideoKeeperCapabilities(
      baseEnv({ cameraGranted: false }),
    );
    expect(denied.tier).toBe("K4");
    expect(denied.k4Reason).toBe("camera_denied");
    expect(denied.k4Message).toContain("audio");

    // Exactly at 700 MB reserve fails closed to protect audio.
    const atReserve = detectVideoKeeperCapabilities(
      baseEnv({
        storageEstimate: {
          quotaBytes: AUDIO_STORAGE_RESERVE_BYTES + 1024,
          usageBytes: 1024,
        },
      }),
    );
    expect(atReserve.tier).toBe("K4");
    expect(atReserve.k4Reason).toBe("storage_below_reserve");
    expect(atReserve.availableVideoBytes).toBe(0);

    // Spike S5 finding: WebKit private/ephemeral windows fail OPFS SyncAccessHandle -> K4.
    const opfsBlocked = detectVideoKeeperCapabilities(
      baseEnv({ opfsWritable: false }),
    );
    expect(opfsBlocked.tier).toBe("K4");
    expect(opfsBlocked.k4Reason).toBe("opfs_unavailable");

    const unsupported = detectVideoKeeperCapabilities(
      baseEnv({
        workerHasMediaStreamTrackProcessor: false,
        mediaRecorderMp4MimeType: null,
      }),
    );
    expect(unsupported.tier).toBe("K4");
    expect(unsupported.k4Reason).toBe("unsupported_browser");
  });
});

describe("selectInitialVideoRung", () => {
  it("picks measured 4K30 (avc1.640033) on desktop when probe and <=30 min backlog pass, never saying 'hardware'", () => {
    const k2 = detectVideoKeeperCapabilities(baseEnv());
    const sel = selectInitialVideoRung({
      capabilities: k2,
      deviceFormFactor: "desktop",
      cameraMaxWidth: 3840,
      cameraMaxHeight: 2160,
      cameraMaxFps: 30,
      measured4kProbe: { durationSec: 10, fps: 30, maxQueueDepth: 2 },
      pacedUplinkBps: 30_000_000,
      expectedTakeMinutes: 60,
    });
    expect(sel.rung.id).toBe("4k30");
    expect(sel.rung.codecString).toBe("avc1.640033");
    expect(sel.labelKind).toBe("measured");
    expect(sel.reason.toLowerCase()).not.toContain("hardware");
  });

  it("supports desktop 4K60 opt-in (avc1.640034) and falls back cleanly to 4K30 or 1080p30", () => {
    const k2 = detectVideoKeeperCapabilities(baseEnv());
    const sel4k60 = selectInitialVideoRung({
      capabilities: k2,
      deviceFormFactor: "desktop",
      cameraMaxWidth: 3840,
      cameraMaxHeight: 2160,
      cameraMaxFps: 60,
      desktop4k60OptIn: true,
      measured4kProbe: { durationSec: 10, fps: 60, maxQueueDepth: 1 },
      pacedUplinkBps: 45_000_000,
      expectedTakeMinutes: 60,
    });
    expect(sel4k60.rung.id).toBe("4k60");
    expect(sel4k60.rung.codecString).toBe("avc1.640034");

    // Slow uplink producing >30 min projected backlog steps down to 1080p30.
    const slowUplink = selectInitialVideoRung({
      capabilities: k2,
      deviceFormFactor: "desktop",
      cameraMaxWidth: 3840,
      cameraMaxHeight: 2160,
      cameraMaxFps: 30,
      measured4kProbe: { durationSec: 10, fps: 30, maxQueueDepth: 2 },
      pacedUplinkBps: 10_000_000,
      expectedTakeMinutes: 60,
    });
    expect(slowUplink.rung.id).toBe("1080p30");
    expect(slowUplink.labelKind).toBe("stepped down");

    // High encode queue (>5) fails 4K probe -> steps down to 1080p30.
    const congested = selectInitialVideoRung({
      capabilities: k2,
      deviceFormFactor: "desktop",
      cameraMaxWidth: 3840,
      cameraMaxHeight: 2160,
      cameraMaxFps: 30,
      measured4kProbe: { durationSec: 10, fps: 30, maxQueueDepth: 6 },
      pacedUplinkBps: 40_000_000,
    });
    expect(congested.rung.id).toBe("1080p30");
  });

  it("caps K3 at 1080p30, defaults phone to 1080p30 unless host forces 4K, and returns audio-only for K4", () => {
    const k3 = detectVideoKeeperCapabilities(
      baseEnv({ workerHasMediaStreamTrackProcessor: false }),
    );
    expect(
      selectInitialVideoRung({
        capabilities: k3,
        deviceFormFactor: "desktop",
        cameraMaxWidth: 3840,
        cameraMaxHeight: 2160,
        cameraMaxFps: 30,
      }).rung.id,
    ).toBe("1080p30");

    const k2 = detectVideoKeeperCapabilities(baseEnv());
    expect(
      selectInitialVideoRung({
        capabilities: k2,
        deviceFormFactor: "phone",
        cameraMaxWidth: 3840,
        cameraMaxHeight: 2160,
        cameraMaxFps: 30,
        measured4kProbe: { durationSec: 10, fps: 30, maxQueueDepth: 1 },
        pacedUplinkBps: 40_000_000,
      }).rung.id,
    ).toBe("1080p30");

    expect(
      selectInitialVideoRung({
        capabilities: k2,
        deviceFormFactor: "phone",
        cameraMaxWidth: 3840,
        cameraMaxHeight: 2160,
        cameraMaxFps: 30,
        hostForced4kOnPhone: true,
        measured4kProbe: { durationSec: 10, fps: 30, maxQueueDepth: 1 },
        pacedUplinkBps: 40_000_000,
      }).rung.id,
    ).toBe("4k30");

    const k4 = detectVideoKeeperCapabilities(baseEnv({ cameraGranted: false }));
    const k4Sel = selectInitialVideoRung({
      capabilities: k4,
      deviceFormFactor: "desktop",
      cameraMaxWidth: 1920,
      cameraMaxHeight: 1080,
      cameraMaxFps: 30,
    });
    expect(k4Sel.rung.id).toBe("audio-only");
    expect(k4Sel.labelKind).toBe("audio only");
  });
});

describe("helpers", () => {
  it("validates 4K probe duration/fps/queue thresholds and backlog projection", () => {
    expect(VIDEO_RUNG_SPECS["1080p60"].codecString).toBe("avc1.64002a");
    expect(passes4kEncodeProbe(null)).toBe(false);
    expect(
      passes4kEncodeProbe({ durationSec: 9.9, fps: 30, maxQueueDepth: 0 }),
    ).toBe(false);
    expect(
      passes4kEncodeProbe({ durationSec: 10, fps: 28.9, maxQueueDepth: 0 }),
    ).toBe(false);
    expect(
      passes4kEncodeProbe({ durationSec: 10, fps: 29, maxQueueDepth: 5 }),
    ).toBe(true);
    expect(projectedBacklogSecAfterStop(35_000_000, 35_000_000, 60)).toBe(0);
    expect(projectedBacklogSecAfterStop(35_000_000, 0, 60)).toBe(
      Number.POSITIVE_INFINITY,
    );
  });

  it("picks the strongest supported MP4 MediaRecorder MIME cleanly", () => {
    expect(pickSupportedMediaRecorderMp4Mime(() => false)).toBeNull();
    expect(pickSupportedMediaRecorderMp4Mime((m) => m === "video/mp4")).toBe(
      "video/mp4",
    );
    expect(
      pickSupportedMediaRecorderMp4Mime((m) => {
        if (m.includes("codecs=")) throw new Error("not supported");
        return m === "video/mp4";
      }),
    ).toBe("video/mp4");
  });
});
