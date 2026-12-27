/**
 * Pure capability detection and initial rung selection for browser/native video
 * keepers (`D-video-keeper-tiers`, `D-video-4k-policy`, Spikes S3/S5/S8/S13).
 *
 * Strictly zero DOM-global assumptions at import time so Node/Vitest and worker
 * callers share one deterministic implementation.
 */

export const AUDIO_STORAGE_RESERVE_BYTES = 700 * 1024 * 1024;
export const VIDEO_CAPTURE_FRAGMENT_SEC = 2;
export const VIDEO_CAPTURE_SEGMENT_SEC = 300;
export const MAX_PROJECTED_BACKLOG_SEC = 30 * 60;
export const MIN_4K_WIDTH = 3840;
export const MIN_4K_HEIGHT = 2160;
export const MEASURED_4K_MIN_SEC = 10;
export const MEASURED_4K_MIN_FPS = 29;
export const MEASURED_4K_MAX_QUEUE = 5;

export type VideoKeeperTier = "K1" | "K2" | "K3" | "K4";

export type VideoRungId =
  "4k60" | "4k30" | "1080p60" | "1080p30" | "720p30" | "360p30" | "audio-only";

export type VideoRungSpec = {
  readonly id: VideoRungId;
  readonly label: string;
  readonly width: number;
  readonly height: number;
  readonly fps: number;
  readonly targetBitrateBps: number;
  readonly codecString: string | null;
};

export const VIDEO_RUNG_SPECS: Readonly<Record<VideoRungId, VideoRungSpec>> = {
  "4k60": {
    id: "4k60",
    label: "4K60",
    width: 3840,
    height: 2160,
    fps: 60,
    targetBitrateBps: 50_000_000,
    codecString: "avc1.640034",
  },
  "4k30": {
    id: "4k30",
    label: "4K30",
    width: 3840,
    height: 2160,
    fps: 30,
    targetBitrateBps: 35_000_000,
    codecString: "avc1.640033",
  },
  "1080p60": {
    id: "1080p60",
    label: "1080p60",
    width: 1920,
    height: 1080,
    fps: 60,
    targetBitrateBps: 15_000_000,
    codecString: "avc1.64002a",
  },
  "1080p30": {
    id: "1080p30",
    label: "1080p30",
    width: 1920,
    height: 1080,
    fps: 30,
    targetBitrateBps: 10_000_000,
    codecString: "avc1.640028",
  },
  "720p30": {
    id: "720p30",
    label: "720p30",
    width: 1280,
    height: 720,
    fps: 30,
    targetBitrateBps: 5_000_000,
    codecString: "avc1.4D401F",
  },
  "360p30": {
    id: "360p30",
    label: "360p30",
    width: 640,
    height: 360,
    fps: 30,
    targetBitrateBps: 1_500_000,
    codecString: "avc1.42E01E",
  },
  "audio-only": {
    id: "audio-only",
    label: "Audio only",
    width: 0,
    height: 0,
    fps: 0,
    targetBitrateBps: 0,
    codecString: null,
  },
};

export const K2_RUNG_ORDER: readonly VideoRungId[] = [
  "4k60",
  "4k30",
  "1080p60",
  "1080p30",
  "720p30",
  "360p30",
  "audio-only",
];

export const K3_RUNG_ORDER: readonly VideoRungId[] = [
  "1080p30",
  "720p30",
  "360p30",
  "audio-only",
];

export type K4ReasonCode =
  | "camera_denied"
  | "storage_below_reserve"
  | "opfs_unavailable"
  | "unsupported_browser";

const K4_REASON_MESSAGES: Readonly<Record<K4ReasonCode, string>> = {
  camera_denied: "Camera access was not granted, so only audio is recording.",
  storage_below_reserve:
    "Less than 700 MB of free storage is available, so video is off to protect your audio recording.",
  opfs_unavailable:
    "Private or restricted browser storage does not support local video files, so only audio is recording.",
  unsupported_browser:
    "This browser cannot record local H.264 video safely, so only audio is recording.",
};

export type StorageEstimateSnapshot = {
  readonly quotaBytes: number;
  readonly usageBytes: number;
};

export type KeeperPlatformSignals = {
  readonly wakeLock: boolean;
  readonly pressureObserver: boolean;
  readonly backgroundFetch: boolean;
};

export type KeeperEnvironmentInput = {
  readonly isNativeApp?: boolean;
  readonly cameraGranted: boolean;
  /** Must be probed strictly inside a dedicated Worker (Spike S3: Chromium lacks Worker MSTP). */
  readonly workerHasMediaStreamTrackProcessor: boolean;
  readonly hasVideoEncoder: boolean;
  readonly supportsWebCodecsH264?: boolean;
  readonly hasWebCodecsMp4Muxer?: boolean;
  readonly mediaRecorderMp4MimeType: string | null;
  /** True only when OPFS directory + SyncAccessHandle actually succeed (Spike S5 WebKit private mode). */
  readonly opfsWritable: boolean;
  readonly storageEstimate: StorageEstimateSnapshot | null;
  /** False when the device had no room for the audio's reserve. */
  readonly audioReserveFits?: boolean;
  readonly signals?: Partial<KeeperPlatformSignals>;
};

export type VideoKeeperCapabilityReport = {
  readonly tier: VideoKeeperTier;
  readonly badge: "Reduced recovery" | null;
  readonly lossWindowSec: number;
  readonly fragmentSec: number;
  readonly segmentSec: number;
  readonly k4Reason: K4ReasonCode | null;
  readonly k4Message: string | null;
  readonly mediaRecorderMimeType: string | null;
  readonly audioReserveBytes: number;
  readonly maxVideoBytes: number | null;
  readonly signals: KeeperPlatformSignals;
};

/**
 * The most that can be free, by the browser's estimate. The device may have far
 * less: only a low number says something (#6894).
 */
export function storageUpperBounds(estimate: StorageEstimateSnapshot | null): {
  maxFreeBytes: number | null;
  maxVideoBytes: number | null;
} {
  if (!estimate) {
    return { maxFreeBytes: null, maxVideoBytes: null };
  }
  const quota = Number.isFinite(estimate.quotaBytes)
    ? Math.max(0, estimate.quotaBytes)
    : 0;
  const usage = Number.isFinite(estimate.usageBytes)
    ? Math.max(0, estimate.usageBytes)
    : 0;
  const maxFreeBytes = Math.max(0, quota - usage);
  return {
    maxFreeBytes,
    maxVideoBytes: Math.max(0, maxFreeBytes - AUDIO_STORAGE_RESERVE_BYTES),
  };
}

function buildK4Report(
  reason: K4ReasonCode,
  maxVideoBytes: number | null,
  signals: KeeperPlatformSignals,
): VideoKeeperCapabilityReport {
  return {
    tier: "K4",
    badge: null,
    lossWindowSec: 0,
    fragmentSec: 0,
    segmentSec: 0,
    k4Reason: reason,
    k4Message: K4_REASON_MESSAGES[reason],
    mediaRecorderMimeType: null,
    audioReserveBytes: AUDIO_STORAGE_RESERVE_BYTES,
    maxVideoBytes,
    signals,
  };
}

/**
 * Pick the highest safe video keeper tier per `D-video-keeper-tiers`.
 */
export function detectVideoKeeperCapabilities(
  input: KeeperEnvironmentInput,
): VideoKeeperCapabilityReport {
  const signals: KeeperPlatformSignals = {
    wakeLock: Boolean(input.signals?.wakeLock),
    pressureObserver: Boolean(input.signals?.pressureObserver),
    backgroundFetch: Boolean(input.signals?.backgroundFetch),
  };
  const { maxFreeBytes, maxVideoBytes } = storageUpperBounds(
    input.storageEstimate,
  );

  if (!input.cameraGranted) {
    return buildK4Report("camera_denied", maxVideoBytes, signals);
  }
  if (
    input.audioReserveFits === false ||
    (maxFreeBytes !== null && maxFreeBytes <= AUDIO_STORAGE_RESERVE_BYTES)
  ) {
    return buildK4Report("storage_below_reserve", maxVideoBytes, signals);
  }

  if (input.isNativeApp) {
    return {
      tier: "K1",
      badge: null,
      lossWindowSec: 2,
      fragmentSec: VIDEO_CAPTURE_FRAGMENT_SEC,
      segmentSec: VIDEO_CAPTURE_SEGMENT_SEC,
      k4Reason: null,
      k4Message: null,
      mediaRecorderMimeType: null,
      audioReserveBytes: AUDIO_STORAGE_RESERVE_BYTES,
      maxVideoBytes,
      signals,
    };
  }

  if (!input.opfsWritable) {
    return buildK4Report("opfs_unavailable", maxVideoBytes, signals);
  }

  const webCodecsReady =
    Boolean(input.hasWebCodecsMp4Muxer) &&
    input.workerHasMediaStreamTrackProcessor &&
    input.hasVideoEncoder &&
    (input.supportsWebCodecsH264 ?? true);

  if (webCodecsReady) {
    return {
      tier: "K2",
      badge: null,
      lossWindowSec: 2.5,
      fragmentSec: VIDEO_CAPTURE_FRAGMENT_SEC,
      segmentSec: VIDEO_CAPTURE_SEGMENT_SEC,
      k4Reason: null,
      k4Message: null,
      mediaRecorderMimeType: null,
      audioReserveBytes: AUDIO_STORAGE_RESERVE_BYTES,
      maxVideoBytes,
      signals,
    };
  }

  const mime = input.mediaRecorderMp4MimeType?.trim() || null;
  if (mime) {
    return {
      tier: "K3",
      badge: "Reduced recovery",
      lossWindowSec: 10,
      fragmentSec: VIDEO_CAPTURE_FRAGMENT_SEC,
      segmentSec: VIDEO_CAPTURE_SEGMENT_SEC,
      k4Reason: null,
      k4Message: null,
      mediaRecorderMimeType: mime,
      audioReserveBytes: AUDIO_STORAGE_RESERVE_BYTES,
      maxVideoBytes,
      signals,
    };
  }

  return buildK4Report("unsupported_browser", maxVideoBytes, signals);
}

export type Measured4kProbe = {
  readonly fps: number;
  readonly maxQueueDepth: number;
  readonly durationSec: number;
};

export type InitialRungInput = {
  readonly capabilities: VideoKeeperCapabilityReport;
  readonly deviceFormFactor: "desktop" | "phone";
  readonly cameraMaxWidth: number;
  readonly cameraMaxHeight: number;
  readonly cameraMaxFps: number;
  readonly measured4kProbe?: Measured4kProbe | null;
  readonly pacedUplinkBps?: number | null;
  readonly expectedTakeMinutes?: number;
  readonly desktop4k60OptIn?: boolean;
  readonly hostForced4kOnPhone?: boolean;
};

export type InitialRungSelection = {
  readonly rung: VideoRungSpec;
  readonly labelKind:
    | "measured"
    | "1080p default"
    | "stepped down"
    | "audio only";
  readonly reason: string;
};

export function passes4kEncodeProbe(
  probe: Measured4kProbe | null | undefined,
  requiredFps = MEASURED_4K_MIN_FPS,
): boolean {
  if (!probe) return false;
  return (
    Number.isFinite(probe.durationSec) &&
    probe.durationSec >= MEASURED_4K_MIN_SEC &&
    Number.isFinite(probe.fps) &&
    probe.fps >= requiredFps &&
    Number.isFinite(probe.maxQueueDepth) &&
    probe.maxQueueDepth <= MEASURED_4K_MAX_QUEUE
  );
}

export function projectedBacklogSecAfterStop(
  targetBitrateBps: number,
  pacedUplinkBps: number | null | undefined,
  expectedTakeMinutes = 60,
): number {
  if (
    !pacedUplinkBps ||
    !Number.isFinite(pacedUplinkBps) ||
    pacedUplinkBps <= 0
  ) {
    return Number.POSITIVE_INFINITY;
  }
  if (targetBitrateBps <= pacedUplinkBps) {
    return 0;
  }
  const takeSec = Math.max(0, expectedTakeMinutes) * 60;
  const unuploadedBits = (targetBitrateBps - pacedUplinkBps) * takeSec;
  return unuploadedBits / pacedUplinkBps;
}

/**
 * Select the initial capture rung per `D-video-4k-policy`.
 *
 * Never uses the word "hardware" in `labelKind` or `reason`: 4K capture is
 * labeled `"measured"` when the 10 s encode + uplink backlog gates pass.
 */
export function selectInitialVideoRung(
  input: InitialRungInput,
): InitialRungSelection {
  const { capabilities } = input;
  if (capabilities.tier === "K4") {
    return {
      rung: VIDEO_RUNG_SPECS["audio-only"],
      labelKind: "audio only",
      reason: capabilities.k4Message ?? K4_REASON_MESSAGES.unsupported_browser,
    };
  }

  const camIs4k =
    input.cameraMaxWidth >= MIN_4K_WIDTH &&
    input.cameraMaxHeight >= MIN_4K_HEIGHT;
  const camIs60 = input.cameraMaxFps >= 60;

  // K3 MediaRecorder is capped at 1080p30.
  if (capabilities.tier === "K3") {
    return {
      rung: VIDEO_RUNG_SPECS["1080p30"],
      labelKind: camIs4k ? "stepped down" : "1080p default",
      reason: "Browser capture is limited to 1080p30 on this device.",
    };
  }

  const want4k =
    camIs4k &&
    (input.deviceFormFactor === "desktop" ||
      Boolean(input.hostForced4kOnPhone));

  if (want4k) {
    const can4k60 =
      camIs60 &&
      (capabilities.tier === "K1" || Boolean(input.desktop4k60OptIn)) &&
      input.deviceFormFactor === "desktop" &&
      passes4kEncodeProbe(input.measured4kProbe, 58);

    const candidate = can4k60
      ? VIDEO_RUNG_SPECS["4k60"]
      : VIDEO_RUNG_SPECS["4k30"];
    const encodeOk =
      capabilities.tier === "K1" ||
      passes4kEncodeProbe(input.measured4kProbe, MEASURED_4K_MIN_FPS);
    const backlogSec = projectedBacklogSecAfterStop(
      candidate.targetBitrateBps,
      input.pacedUplinkBps,
      input.expectedTakeMinutes ?? 60,
    );
    const storageBytesNeeded =
      (candidate.targetBitrateBps / 8) * VIDEO_CAPTURE_FRAGMENT_SEC * 5;
    const storageOk =
      capabilities.maxVideoBytes === null ||
      capabilities.maxVideoBytes >= storageBytesNeeded;

    if (encodeOk && storageOk && backlogSec <= MAX_PROJECTED_BACKLOG_SEC) {
      return {
        rung: candidate,
        labelKind: "measured",
        reason: `4K capture verified (${candidate.label} measured sustainable).`,
      };
    }

    if (can4k60) {
      const f4k30 = VIDEO_RUNG_SPECS["4k30"];
      const backlog30 = projectedBacklogSecAfterStop(
        f4k30.targetBitrateBps,
        input.pacedUplinkBps,
        input.expectedTakeMinutes ?? 60,
      );
      if (
        passes4kEncodeProbe(input.measured4kProbe, MEASURED_4K_MIN_FPS) &&
        storageOk &&
        backlog30 <= MAX_PROJECTED_BACKLOG_SEC
      ) {
        return {
          rung: f4k30,
          labelKind: "measured",
          reason: "4K capture verified (4K30 measured sustainable).",
        };
      }
    }

    return {
      rung: VIDEO_RUNG_SPECS["1080p30"],
      labelKind: "stepped down",
      reason:
        "Stepped down to 1080p30 because sustained 4K capture or upload backlog exceeded limits.",
    };
  }

  return {
    rung: VIDEO_RUNG_SPECS["1080p30"],
    labelKind: "1080p default",
    reason:
      input.deviceFormFactor === "phone"
        ? "Phone browser defaults to 1080p30 to keep recording steady."
        : "Using 1080p30 to match your camera resolution.",
  };
}

export const MP4_MEDIARECORDER_CANDIDATES = [
  "video/mp4;codecs=avc1.640028",
  "video/mp4;codecs=avc1.4d4028",
  "video/mp4;codecs=avc1.42E01E",
  "video/mp4",
] as const;

/**
 * *videoMime* for a recorder that also gets sound. Opus first: every Chromium can
 * encode it and none delays it. AAC is what WebKit has.
 */
export function mp4MimesWithSound(videoMime: string): readonly string[] {
  const codec = /codecs="?([^",]+)"?$/.exec(videoMime)?.[1];
  // Without one the browser picks both itself.
  if (!codec) return [videoMime];
  return ["opus", "mp4a.40.2"].map(
    (sound) => `video/mp4;codecs="${codec},${sound}"`,
  );
}

export function pickSupportedMime(
  mimes: readonly string[],
  isTypeSupported: (mime: string) => boolean,
): string | null {
  for (const mime of mimes) {
    try {
      if (isTypeSupported(mime)) {
        return mime;
      }
    } catch {
      // Some engines throw on parameterized codec strings; keep probing simpler types.
    }
  }
  return null;
}

export function pickSupportedMediaRecorderMp4Mime(
  isTypeSupported: (mime: string) => boolean,
): string | null {
  return pickSupportedMime(MP4_MEDIARECORDER_CANDIDATES, isTypeSupported);
}
