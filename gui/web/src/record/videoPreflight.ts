import {
  computeFreeAndVideoBytes,
  detectVideoKeeperCapabilities,
  type InitialRungSelection,
  type KeeperPlatformSignals,
  type Measured4kProbe,
  MP4_MEDIARECORDER_CANDIDATES,
  pickSupportedMediaRecorderMp4Mime,
  type StorageEstimateSnapshot,
  selectInitialVideoRung,
  type VideoKeeperCapabilityReport,
  type VideoRungSpec,
} from "./keeper/videoCapabilities";
import type { WakeLockHandle } from "./keeper/videoKeeperRuntime";

export type WakeLockSentinelLike = {
  readonly released?: boolean;
  readonly release?: () => Promise<void> | void;
};

export type WakeLockAdapter = {
  readonly request?: (type: "screen") => Promise<WakeLockSentinelLike>;
};

export type BatteryManagerLike = {
  readonly level?: number;
  readonly charging?: boolean;
};

export type VideoPreflightBrowserAdapter = {
  readonly isNativeApp?: () => boolean;
  readonly probeWorkerMediaStreamTrackProcessor?: () => Promise<boolean>;
  readonly hasVideoEncoder?: () => boolean;
  readonly supportsWebCodecsH264?: () => Promise<boolean>;
  readonly isMediaRecorderTypeSupported?: (mime: string) => boolean;
  readonly probeOpfsWritable?: () => Promise<boolean>;
  readonly estimateStorage?: () => Promise<{
    readonly quota?: number;
    readonly usage?: number;
  } | null>;
  readonly persistStorage?: () => Promise<boolean>;
  readonly getBattery?: () => Promise<BatteryManagerLike | null>;
  readonly hasWakeLock?: () => boolean;
  readonly hasPressureObserver?: () => boolean;
  readonly hasBackgroundFetch?: () => boolean;
  readonly wakeLock?: WakeLockAdapter;
};

export type VideoPreflightOptions = {
  readonly cameraGranted: boolean;
  readonly cameraMaxWidth?: number;
  readonly cameraMaxHeight?: number;
  readonly cameraMaxFps?: number;
  readonly deviceFormFactor?: "desktop" | "phone";
  readonly desktop4k60OptIn?: boolean;
  readonly hostForced4kOnPhone?: boolean;
  readonly expectedTakeMinutes?: number;
  readonly pacedUplinkBps?: number;
  readonly measured4kProbe?: Measured4kProbe;
  readonly requestPersist?: boolean;
  readonly adapter?: VideoPreflightBrowserAdapter;
};

export type VideoPreflightReport = {
  readonly capabilities: VideoKeeperCapabilityReport;
  readonly rungSelection: InitialRungSelection;
  readonly storage: {
    readonly estimate: StorageEstimateSnapshot | null;
    readonly freeBytes: number | null;
    readonly availableVideoBytes: number;
    readonly estimatedBytesNeeded: number;
    readonly sufficientForExpectedTake: boolean;
    readonly persisted: boolean | null;
  };
  readonly battery: {
    readonly supported: boolean;
    readonly level: number | null;
    readonly charging: boolean | null;
  };
  readonly signals: KeeperPlatformSignals;
  readonly mediaRecorderMp4MimeType: string | null;
  readonly workerHasMediaStreamTrackProcessor: boolean;
  readonly hasVideoEncoder: boolean;
  readonly supportsWebCodecsH264: boolean;
  readonly opfsWritable: boolean;
};

const WORKER_MSTP_PROBE_TIMEOUT_MS = 1_500;
const H264_PROBE_CONFIG = {
  codec: "avc1.640028",
  width: 1280,
  height: 720,
  bitrate: 4_000_000,
  framerate: 30,
} as const;

function probeWorkerMstpDefault(): Promise<boolean> {
  if (
    typeof Worker !== "function" ||
    typeof Blob !== "function" ||
    typeof URL === "undefined" ||
    typeof URL.createObjectURL !== "function"
  ) {
    return Promise.resolve(false);
  }
  let url: string | null = null;
  try {
    const code =
      'self.postMessage(typeof self.MediaStreamTrackProcessor === "function");';
    url = URL.createObjectURL(new Blob([code], { type: "text/javascript" }));
    const worker = new Worker(url);
    return new Promise<boolean>((resolve) => {
      let settled = false;
      const timer = setTimeout(() => {
        finish(false);
      }, WORKER_MSTP_PROBE_TIMEOUT_MS);
      const finish = (ok: boolean) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        try {
          worker.terminate();
        } catch {
          // Ignore worker teardown failures.
        }
        if (url) {
          URL.revokeObjectURL(url);
          url = null;
        }
        resolve(ok);
      };
      worker.onmessage = (event: MessageEvent<unknown>) => {
        finish(event.data === true);
      };
      worker.onerror = () => finish(false);
    });
  } catch {
    if (url) {
      URL.revokeObjectURL(url);
    }
    return Promise.resolve(false);
  }
}

async function probeWebCodecsH264Default(): Promise<boolean> {
  const encoder = (
    globalThis as {
      VideoEncoder?: {
        isConfigSupported?: (
          cfg: typeof H264_PROBE_CONFIG,
        ) => Promise<{ readonly supported?: boolean }>;
      };
    }
  ).VideoEncoder;
  if (!encoder || typeof encoder.isConfigSupported !== "function") {
    return false;
  }
  try {
    const support = await encoder.isConfigSupported(H264_PROBE_CONFIG);
    return support?.supported === true;
  } catch {
    return false;
  }
}

async function probeOpfsWritableDefault(): Promise<boolean> {
  const nav =
    typeof navigator !== "undefined"
      ? (navigator as Navigator & {
          storage?: StorageManager & {
            getDirectory?: () => Promise<FileSystemDirectoryHandle>;
          };
        })
      : undefined;
  if (!nav?.storage || typeof nav.storage.getDirectory !== "function") {
    return false;
  }
  try {
    await nav.storage.getDirectory();
    const fileHandleCtor = Reflect.get(globalThis, "FileSystemFileHandle") as
      | { readonly prototype?: object }
      | undefined;
    const handleProto = fileHandleCtor?.prototype;
    if (!handleProto) return false;
    return (
      "createSyncAccessHandle" in handleProto || "createWritable" in handleProto
    );
  } catch {
    return false;
  }
}

export function defaultBrowserVideoAdapter(): VideoPreflightBrowserAdapter {
  const nav =
    typeof navigator !== "undefined"
      ? (navigator as Navigator & {
          wakeLock?: WakeLockAdapter;
          getBattery?: () => Promise<BatteryManagerLike>;
          storage?: StorageManager & {
            estimate?: () => Promise<StorageEstimate>;
            persist?: () => Promise<boolean>;
          };
        })
      : undefined;

  return {
    isNativeApp: () =>
      typeof window !== "undefined" &&
      "__TAURI_INTERNALS__" in
        (window as Window & { __TAURI_INTERNALS__?: unknown }),
    probeWorkerMediaStreamTrackProcessor: probeWorkerMstpDefault,
    hasVideoEncoder: () =>
      typeof (globalThis as { VideoEncoder?: unknown }).VideoEncoder ===
      "function",
    supportsWebCodecsH264: probeWebCodecsH264Default,
    isMediaRecorderTypeSupported: (mime: string) => {
      const mr = (
        globalThis as {
          MediaRecorder?: { isTypeSupported?: (type: string) => boolean };
        }
      ).MediaRecorder;
      return mr && typeof mr.isTypeSupported === "function"
        ? mr.isTypeSupported(mime)
        : false;
    },
    probeOpfsWritable: probeOpfsWritableDefault,
    estimateStorage: async () => {
      if (!nav?.storage || typeof nav.storage.estimate !== "function") {
        return null;
      }
      try {
        return await nav.storage.estimate();
      } catch {
        return null;
      }
    },
    persistStorage: async () => {
      if (!nav?.storage || typeof nav.storage.persist !== "function") {
        return false;
      }
      try {
        return await nav.storage.persist();
      } catch {
        return false;
      }
    },
    getBattery: async () => {
      if (typeof nav?.getBattery !== "function") return null;
      try {
        return await nav.getBattery();
      } catch {
        return null;
      }
    },
    hasWakeLock: () =>
      Boolean(
        nav && "wakeLock" in nav && typeof nav.wakeLock?.request === "function",
      ),
    hasPressureObserver: () => "PressureObserver" in globalThis,
    hasBackgroundFetch: () => {
      const swCtor = Reflect.get(globalThis, "ServiceWorkerRegistration") as
        | { readonly prototype?: object }
        | undefined;
      const swProto = swCtor?.prototype;
      return Boolean(swProto && "backgroundFetch" in swProto);
    },
    wakeLock: nav?.wakeLock,
  };
}

export function estimateVideoBytesForTake(
  rung: VideoRungSpec,
  expectedTakeMinutes = 60,
): number {
  if (!Number.isFinite(expectedTakeMinutes) || expectedTakeMinutes <= 0) {
    return 0;
  }
  if (!Number.isFinite(rung.targetBitrateBps) || rung.targetBitrateBps <= 0) {
    return 0;
  }
  return Math.ceil((rung.targetBitrateBps / 8) * expectedTakeMinutes * 60);
}

function normalizeStorageEstimate(
  raw: { readonly quota?: number; readonly usage?: number } | null | undefined,
): StorageEstimateSnapshot | null {
  if (
    !raw ||
    typeof raw.quota !== "number" ||
    !Number.isFinite(raw.quota) ||
    raw.quota < 0
  ) {
    return null;
  }
  const usageBytes =
    typeof raw.usage === "number" &&
    Number.isFinite(raw.usage) &&
    raw.usage >= 0
      ? raw.usage
      : 0;
  return {
    quotaBytes: raw.quota,
    usageBytes,
  };
}

function readBatteryField(
  battery: BatteryManagerLike | null,
): VideoPreflightReport["battery"] {
  if (!battery) {
    return { supported: false, level: null, charging: null };
  }
  const level =
    typeof battery.level === "number" &&
    Number.isFinite(battery.level) &&
    battery.level >= 0 &&
    battery.level <= 1
      ? battery.level
      : null;
  const charging =
    typeof battery.charging === "boolean" ? battery.charging : null;
  return {
    supported: true,
    level,
    charging,
  };
}

/**
 * Probes browser video capture capabilities, storage reserve headroom,
 * battery telemetry, and recommended initial rung using `videoCapabilities.ts`.
 */
export async function probeVideoPreflight(
  options: VideoPreflightOptions,
): Promise<VideoPreflightReport> {
  const adapter = options.adapter ?? defaultBrowserVideoAdapter();
  const isNativeApp = adapter.isNativeApp?.() ?? false;
  const hasVideoEncoder = adapter.hasVideoEncoder?.() ?? false;
  const supportsH264 = hasVideoEncoder
    ? await (adapter.supportsWebCodecsH264?.() ?? Promise.resolve(true))
    : false;
  const workerHasMediaStreamTrackProcessor =
    await (adapter.probeWorkerMediaStreamTrackProcessor?.() ??
      Promise.resolve(false));
  const mediaRecorderMp4MimeType = adapter.isMediaRecorderTypeSupported
    ? pickSupportedMediaRecorderMp4Mime(adapter.isMediaRecorderTypeSupported)
    : null;
  const opfsWritable = await (adapter.probeOpfsWritable?.() ??
    Promise.resolve(false));

  const [rawEstimate, batteryRaw, persisted] = await Promise.all([
    adapter.estimateStorage ? adapter.estimateStorage() : Promise.resolve(null),
    adapter.getBattery ? adapter.getBattery() : Promise.resolve(null),
    options.requestPersist && adapter.persistStorage
      ? adapter.persistStorage()
      : Promise.resolve(null),
  ]);

  const storageEstimate = normalizeStorageEstimate(rawEstimate);
  const signals: KeeperPlatformSignals = {
    wakeLock: adapter.hasWakeLock?.() ?? Boolean(adapter.wakeLock?.request),
    pressureObserver: adapter.hasPressureObserver?.() ?? false,
    backgroundFetch: adapter.hasBackgroundFetch?.() ?? false,
  };

  const capabilities = detectVideoKeeperCapabilities({
    isNativeApp,
    cameraGranted: options.cameraGranted,
    workerHasMediaStreamTrackProcessor,
    hasVideoEncoder,
    supportsWebCodecsH264: supportsH264,
    mediaRecorderMp4MimeType,
    opfsWritable,
    storageEstimate,
    signals,
  });

  const expectedTakeMinutes = options.expectedTakeMinutes ?? 60;
  const rungSelection = selectInitialVideoRung({
    capabilities,
    deviceFormFactor: options.deviceFormFactor ?? "desktop",
    cameraMaxWidth: options.cameraMaxWidth ?? 1920,
    cameraMaxHeight: options.cameraMaxHeight ?? 1080,
    cameraMaxFps: options.cameraMaxFps ?? 30,
    desktop4k60OptIn: options.desktop4k60OptIn,
    hostForced4kOnPhone: options.hostForced4kOnPhone,
    measured4kProbe: options.measured4kProbe,
    pacedUplinkBps: options.pacedUplinkBps,
    expectedTakeMinutes,
  });

  const { freeBytes, availableVideoBytes } =
    computeFreeAndVideoBytes(storageEstimate);
  const safeAvailableVideoBytes = availableVideoBytes ?? 0;
  const estimatedBytesNeeded = estimateVideoBytesForTake(
    rungSelection.rung,
    expectedTakeMinutes,
  );

  return {
    capabilities,
    rungSelection,
    storage: {
      estimate: storageEstimate,
      freeBytes,
      availableVideoBytes: safeAvailableVideoBytes,
      estimatedBytesNeeded,
      sufficientForExpectedTake:
        capabilities.k4Reason !== "storage_below_reserve" &&
        safeAvailableVideoBytes >= estimatedBytesNeeded,
      persisted,
    },
    battery: readBatteryField(batteryRaw),
    signals,
    mediaRecorderMp4MimeType,
    workerHasMediaStreamTrackProcessor,
    hasVideoEncoder,
    supportsWebCodecsH264: supportsH264,
    opfsWritable,
  };
}

/**
 * Acquires a Screen Wake Lock when supported and returns an idempotent handle.
 * Unsupported browsers or denied requests fail open safely to a no-op handle.
 */
export async function acquireScreenWakeLock(
  adapter?: WakeLockAdapter,
): Promise<WakeLockHandle> {
  const wakeLock =
    adapter ??
    (typeof navigator !== "undefined"
      ? (navigator as Navigator & { wakeLock?: WakeLockAdapter }).wakeLock
      : undefined);

  if (!wakeLock || typeof wakeLock.request !== "function") {
    return { release: () => Promise.resolve() };
  }

  let sentinel: WakeLockSentinelLike;
  try {
    sentinel = await wakeLock.request("screen");
  } catch {
    return { release: () => Promise.resolve() };
  }

  let released = false;
  return {
    release: async () => {
      if (released || sentinel.released) return;
      released = true;
      try {
        await sentinel.release?.();
      } catch {
        // Ignore browser teardown errors when tab visibility already released lock.
      }
    },
  };
}

export { MP4_MEDIARECORDER_CANDIDATES };
