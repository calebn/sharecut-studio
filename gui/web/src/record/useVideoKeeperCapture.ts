import { useCallback, useEffect, useRef, useState } from "react";
import {
  type BrowserVideoCaptureFactories,
  type BrowserVideoCaptureSession,
  type MediaStreamLike,
  startBrowserVideoCapture,
} from "./keeper/browserVideoCapture";
import type {
  DataChannelLike,
  PeerConnectionLike,
} from "./keeper/directChannelGuard";
import type { PressureTelemetry } from "./keeper/pressureLadder";
import type {
  Measured4kProbe,
  VideoKeeperCapabilityReport,
} from "./keeper/videoCapabilities";
import type { ActiveVideoRungId } from "./keeper/videoKeeperJournal";
import {
  createVideoKeeperRuntime,
  type KeeperNotice,
  type SealedSegmentDescriptor,
  type VideoKeeperRuntime,
  type VideoKeeperRuntimeDeps,
  type VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import {
  createVideoUploadPacer,
  type UploadPacerSnapshot,
  type VideoUploadPacer,
  type VideoUploadPacerOptions,
} from "./keeper/videoUploadPacer";
import {
  acquireScreenWakeLock,
  defaultBrowserVideoAdapter,
  probeVideoPreflight,
  type VideoPreflightBrowserAdapter,
  type VideoPreflightReport,
} from "./videoPreflight";

export type VideoKeeperStatus = ReturnType<VideoKeeperRuntime["status"]>;

export type UseVideoKeeperCaptureOptions = {
  readonly enabled: boolean;
  readonly cameraId?: string;
  readonly takeIndex?: number;
  readonly bucketConfigured?: boolean;
  readonly cameraGranted?: boolean;
  readonly cameraMaxWidth?: number;
  readonly cameraMaxHeight?: number;
  readonly cameraMaxFps?: number;
  readonly deviceFormFactor?: "desktop" | "phone";
  readonly desktop4k60OptIn?: boolean;
  readonly hostForced4kOnPhone?: boolean;
  readonly expectedTakeMinutes?: number;
  readonly pacedUplinkBps?: number;
  readonly measured4kProbe?: Measured4kProbe;
  readonly audioUploadActive?: boolean;
  readonly online?: boolean;
  readonly adapter?: VideoPreflightBrowserAdapter;
  readonly writer?: VideoWriterSink;
  readonly digestSha256?: VideoKeeperRuntimeDeps["digestSha256"];
  readonly audioClockSec?: () => number;
  readonly pacerOptions?: VideoUploadPacerOptions;
  readonly peer?: PeerConnectionLike;
  readonly channel?: DataChannelLike;
  readonly mediaStream?: MediaStreamLike | null;
  readonly captureFactories?: BrowserVideoCaptureFactories;
  readonly onSegmentSealed?: (segment: SealedSegmentDescriptor) => void;
  readonly onNotice?: (notice: KeeperNotice) => void;
  readonly nowMs?: () => number;
};

export type UseVideoKeeperCaptureResult = {
  readonly enabled: boolean;
  readonly preflight: VideoPreflightReport | null;
  readonly preflighting: boolean;
  readonly tier: VideoKeeperCapabilityReport["tier"] | null;
  readonly badge: "Reduced recovery" | null;
  readonly status: VideoKeeperStatus | null;
  readonly pacerSnapshot: UploadPacerSnapshot | null;
  readonly audioUploadActive: boolean;
  readonly error: string | null;
  readonly runPreflight: () => Promise<VideoPreflightReport | null>;
  readonly startRecording: () => Promise<VideoKeeperStatus | null>;
  readonly stopRecording: () => Promise<VideoKeeperStatus | null>;
  readonly pushFragment: (fragment: {
    readonly data: Uint8Array;
    readonly durationSec: number;
    readonly ptsSec: number;
    readonly hasKeyframe?: boolean;
  }) => Promise<void>;
  readonly setAudioUploadActive: (active: boolean) => void;
  readonly reportPressure: (signals: PressureTelemetry) => Promise<void>;
  readonly enqueueUpload: VideoUploadPacer["enqueue"] | null;
};

function createMemoryWriterSink(): VideoWriterSink {
  const pending = new Map<number, Uint8Array[]>();
  const flushed = new Map<number, Uint8Array>();

  return {
    open: async (segmentIndex: number) => {
      pending.set(segmentIndex, []);
      flushed.delete(segmentIndex);
    },
    append: (segmentIndex: number, data: Uint8Array) => {
      const list = pending.get(segmentIndex) ?? [];
      list.push(new Uint8Array(data));
      pending.set(segmentIndex, list);
    },
    flush: async (segmentIndex: number) => {
      const parts = pending.get(segmentIndex) ?? [];
      const total = parts.reduce((sum, part) => sum + part.byteLength, 0);
      const merged = new Uint8Array(total);
      let offset = 0;
      for (const part of parts) {
        merged.set(part, offset);
        offset += part.byteLength;
      }
      flushed.set(segmentIndex, merged);
    },
    read: async (
      segmentIndex: number,
      startBytes: number,
      endBytes: number,
    ) => {
      const data = flushed.get(segmentIndex) ?? new Uint8Array(0);
      return data.slice(startBytes, endBytes);
    },
  };
}

async function computeFallbackDigest(
  writer: VideoWriterSink,
  segmentIndex: number,
  durableLenBytes: number,
): Promise<string> {
  const bytes = await writer.read(segmentIndex, 0, durableLenBytes);
  const cryptoSubtle =
    typeof crypto !== "undefined" ? crypto.subtle : undefined;
  if (cryptoSubtle && typeof cryptoSubtle.digest === "function") {
    const hashInput = new Uint8Array(bytes.byteLength);
    hashInput.set(bytes);
    const digest = await cryptoSubtle.digest("SHA-256", hashInput.buffer);
    return Array.from(new Uint8Array(digest), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
  }
  return segmentIndex.toString(16).padStart(64, "0");
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

const defaultNowMs = (): number => Date.now();

/**
 * React lifecycle hook bridging browser preflight probes, Wake Lock, upload
 * priority pacing (`heartbeat > audio > video`), and `createVideoKeeperRuntime`.
 *
 * Strictly inactive when `enabled === false` (zero probes, timers, wake locks,
 * or audio capture impact).
 */
export function useVideoKeeperCapture(
  options: UseVideoKeeperCaptureOptions,
): UseVideoKeeperCaptureResult {
  const {
    enabled,
    cameraId = "default-camera",
    takeIndex = 0,
    bucketConfigured = false,
    cameraGranted = false,
    cameraMaxWidth = 1920,
    cameraMaxHeight = 1080,
    cameraMaxFps = 30,
    deviceFormFactor = "desktop",
    desktop4k60OptIn = false,
    hostForced4kOnPhone = false,
    expectedTakeMinutes = 60,
    pacedUplinkBps,
    measured4kProbe,
    audioUploadActive: audioUploadActiveProp = false,
    online = true,
    adapter,
    writer,
    digestSha256,
    audioClockSec,
    pacerOptions,
    peer,
    channel,
    mediaStream = null,
    captureFactories,
    onSegmentSealed,
    onNotice,
    nowMs = defaultNowMs,
  } = options;
  const normalizedCameraId = cameraId.trim() || "default-camera";

  const [prevEnabled, setPrevEnabled] = useState(enabled);
  const [prevAudioUploadProp, setPrevAudioUploadProp] = useState(
    audioUploadActiveProp,
  );
  const [preflight, setPreflight] = useState<VideoPreflightReport | null>(null);
  const [preflighting, setPreflighting] = useState(false);
  const [status, setStatus] = useState<VideoKeeperStatus | null>(null);
  const [pacerSnapshot, setPacerSnapshot] =
    useState<UploadPacerSnapshot | null>(null);
  const [audioUploadOverride, setAudioUploadOverride] = useState<
    boolean | null
  >(null);
  const [error, setError] = useState<string | null>(null);

  if (prevEnabled !== enabled) {
    setPrevEnabled(enabled);
    setPreflight(null);
    setPreflighting(false);
    setStatus(null);
    setPacerSnapshot(null);
    setAudioUploadOverride(null);
    setError(null);
  }
  if (prevAudioUploadProp !== audioUploadActiveProp) {
    setPrevAudioUploadProp(audioUploadActiveProp);
    setAudioUploadOverride(null);
  }

  const audioUploadActive = audioUploadOverride ?? audioUploadActiveProp;

  const mountedRef = useRef(true);
  const epochRef = useRef(0);
  const recordingEpochRef = useRef(0);
  const runtimeRef = useRef<VideoKeeperRuntime | null>(null);
  const captureRef = useRef<BrowserVideoCaptureSession | null>(null);
  const pacerRef = useRef<VideoUploadPacer | null>(null);
  const pacerUnsubRef = useRef<(() => void) | null>(null);
  const audioGateReleaseRef = useRef<(() => void) | null>(null);
  const fallbackWriterRef = useRef<VideoWriterSink | null>(null);
  const takeProgressRef = useRef<{
    takeIndex: number;
    nextSegmentIndex: number;
    totalDurableBytes: number;
  }>({ takeIndex, nextSegmentIndex: 0, totalDurableBytes: 0 });
  const runtimeTakeIndexRef = useRef<number>(takeIndex);

  const releaseAudioGate = useCallback(() => {
    const release = audioGateReleaseRef.current;
    audioGateReleaseRef.current = null;
    release?.();
  }, []);

  const syncAudioGate = useCallback(
    (active: boolean, pacer: VideoUploadPacer | null) => {
      if (!active) {
        releaseAudioGate();
        return;
      }
      if (!pacer || audioGateReleaseRef.current) return;
      let gateStarted = false;
      let releaseGate: () => void = () => undefined;
      const gatePromise = new Promise<void>((resolve) => {
        releaseGate = resolve;
      });
      const task = pacer.enqueue({
        lane: "audio",
        id: "audio-upload-priority-gate",
        tag: "audio-priority-gate",
        run: () => {
          gateStarted = true;
          return gatePromise;
        },
      });
      // Prevent unhandled rejection when pacer.cancelAll runs on unmount/disable.
      void task.promise.catch(() => undefined);
      audioGateReleaseRef.current = () => {
        resolveSafe(releaseGate);
        if (!gateStarted) {
          task.cancel("audio-upload-idle");
        }
      };
    },
    [releaseAudioGate],
  );

  const ensurePacer = useCallback((): VideoUploadPacer | null => {
    if (!enabled) return null;
    if (pacerRef.current) return pacerRef.current;
    const nextPacer = createVideoUploadPacer(pacerOptions);
    nextPacer.setOnline(online);
    pacerRef.current = nextPacer;
    pacerUnsubRef.current = nextPacer.subscribe((snap) => {
      if (mountedRef.current) {
        setPacerSnapshot(snap);
        if (runtimeRef.current) {
          setStatus(runtimeRef.current.status());
        }
      }
    });
    if (mountedRef.current) {
      setPacerSnapshot(nextPacer.snapshot());
    }
    if (audioUploadActive) {
      syncAudioGate(true, nextPacer);
    }
    return nextPacer;
  }, [enabled, pacerOptions, online, audioUploadActive, syncAudioGate]);

  const teardownActive = useCallback(() => {
    epochRef.current += 1;
    recordingEpochRef.current += 1;
    releaseAudioGate();
    takeProgressRef.current = {
      takeIndex,
      nextSegmentIndex: 0,
      totalDurableBytes: 0,
    };

    const activeCapture = captureRef.current;
    captureRef.current = null;
    const activeRuntime = runtimeRef.current;
    runtimeRef.current = null;
    if (activeCapture) {
      void activeCapture
        .stop()
        .catch(() => undefined)
        .finally(() => {
          if (activeRuntime) {
            void activeRuntime.stop().catch(() => undefined);
          }
        });
    } else if (activeRuntime) {
      void activeRuntime.stop().catch(() => undefined);
    }

    pacerUnsubRef.current?.();
    pacerUnsubRef.current = null;
    const activePacer = pacerRef.current;
    pacerRef.current = null;
    activePacer?.cancelAll("disabled");
  }, [releaseAudioGate, takeIndex]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      teardownActive();
    };
  }, [teardownActive]);

  useEffect(() => {
    if (!enabled) {
      teardownActive();
      return;
    }
    const pacer = pacerRef.current;
    if (pacer) {
      pacer.setOnline(online);
      syncAudioGate(audioUploadActive, pacer);
    }
  }, [enabled, online, audioUploadActive, syncAudioGate, teardownActive]);

  const setAudioUploadActive = useCallback(
    (active: boolean) => {
      if (!enabled) return;
      setAudioUploadOverride(active);
      const pacer = ensurePacer();
      syncAudioGate(active, pacer);
      if (runtimeRef.current && mountedRef.current) {
        setStatus(runtimeRef.current.status());
      }
    },
    [enabled, ensurePacer, syncAudioGate],
  );

  const runPreflight =
    useCallback(async (): Promise<VideoPreflightReport | null> => {
      if (!enabled || !mountedRef.current) return null;
      const epoch = epochRef.current;
      setPreflighting(true);
      setError(null);
      try {
        const report = await probeVideoPreflight({
          cameraGranted,
          cameraMaxWidth,
          cameraMaxHeight,
          cameraMaxFps,
          deviceFormFactor,
          desktop4k60OptIn,
          hostForced4kOnPhone,
          expectedTakeMinutes,
          pacedUplinkBps,
          measured4kProbe,
          adapter,
        });
        if (!mountedRef.current || epochRef.current !== epoch) {
          return null;
        }
        setPreflight(report);
        return report;
      } catch (err) {
        if (mountedRef.current && epochRef.current === epoch) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        if (mountedRef.current && epochRef.current === epoch) {
          setPreflighting(false);
        }
      }
    }, [
      enabled,
      cameraGranted,
      cameraMaxWidth,
      cameraMaxHeight,
      cameraMaxFps,
      deviceFormFactor,
      desktop4k60OptIn,
      hostForced4kOnPhone,
      expectedTakeMinutes,
      pacedUplinkBps,
      measured4kProbe,
      adapter,
    ]);

  const startRecording =
    useCallback(async (): Promise<VideoKeeperStatus | null> => {
      if (!enabled || !mountedRef.current) return null;
      if (runtimeRef.current) {
        const currentStatus = runtimeRef.current.status();
        if (currentStatus.phase === "recording") {
          setStatus(currentStatus);
          return currentStatus;
        }
      }

      const epoch = epochRef.current;
      const startEpoch = recordingEpochRef.current + 1;
      recordingEpochRef.current = startEpoch;
      setError(null);

      const activeAdapter = adapter ?? defaultBrowserVideoAdapter();
      const wakeLockAdapter = adapter ? (adapter.wakeLock ?? {}) : undefined;
      const pacer = ensurePacer();
      if (!pacer) return null;

      const resolvedWriter =
        writer ?? (fallbackWriterRef.current ??= createMemoryWriterSink());
      if (takeProgressRef.current.takeIndex !== takeIndex) {
        takeProgressRef.current = {
          takeIndex,
          nextSegmentIndex: 0,
          totalDurableBytes: 0,
        };
      }
      const startProgress = takeProgressRef.current;
      let runtime: VideoKeeperRuntime | null = null;

      try {
        const preflightReport = await probeVideoPreflight({
          cameraGranted,
          cameraMaxWidth,
          cameraMaxHeight,
          cameraMaxFps,
          deviceFormFactor,
          desktop4k60OptIn,
          hostForced4kOnPhone,
          expectedTakeMinutes,
          pacedUplinkBps,
          measured4kProbe,
          adapter: activeAdapter,
        });

        if (
          !mountedRef.current ||
          epochRef.current !== epoch ||
          recordingEpochRef.current !== startEpoch
        ) {
          return null;
        }
        setPreflight(preflightReport);

        const activeRuntime = createVideoKeeperRuntime({
          cameraId: normalizedCameraId,
          takeIndex,
          initialSegmentIndex: startProgress.nextSegmentIndex,
          initialTotalDurableBytes: startProgress.totalDurableBytes,
          bucketConfigured,
          rungInput: {
            deviceFormFactor,
            cameraMaxWidth,
            cameraMaxHeight,
            cameraMaxFps,
            desktop4k60OptIn,
            hostForced4kOnPhone,
            expectedTakeMinutes,
            pacedUplinkBps,
            measured4kProbe,
          },
          probeCapabilities: async () => ({
            isNativeApp: activeAdapter.isNativeApp?.() ?? false,
            cameraGranted,
            workerHasMediaStreamTrackProcessor:
              preflightReport.workerHasMediaStreamTrackProcessor,
            hasVideoEncoder: preflightReport.hasVideoEncoder,
            supportsWebCodecsH264: preflightReport.supportsWebCodecsH264,
            mediaRecorderMp4MimeType: preflightReport.mediaRecorderMp4MimeType,
            opfsWritable: preflightReport.opfsWritable,
            storageEstimate: preflightReport.storage.estimate,
            signals: preflightReport.signals,
          }),
          nowMs,
          audioClockSec,
          writer: resolvedWriter,
          digestSha256:
            digestSha256 ??
            ((segmentIndex, durableLenBytes) =>
              computeFallbackDigest(
                resolvedWriter,
                segmentIndex,
                durableLenBytes,
              )),
          requestWakeLock: async () => {
            const lock = await acquireScreenWakeLock(wakeLockAdapter);
            if (!lock.held) {
              throw new Error("Screen wake lock unavailable");
            }
            return lock;
          },
          requestStoragePersist: () =>
            activeAdapter.persistStorage
              ? activeAdapter.persistStorage()
              : Promise.resolve(false),
          pacer,
          peer,
          channel,
          onSegmentSealed,
          onNotice,
        });
        runtime = activeRuntime;

        const nextStatus = await activeRuntime.start();
        if (
          !mountedRef.current ||
          epochRef.current !== epoch ||
          recordingEpochRef.current !== startEpoch
        ) {
          await activeRuntime.stop().catch(() => undefined);
          return null;
        }
        runtimeRef.current = activeRuntime;
        runtimeTakeIndexRef.current = takeIndex;
        if (
          mediaStream &&
          (nextStatus.tier === "K2" || nextStatus.tier === "K3") &&
          !nextStatus.videoStopped
        ) {
          try {
            const session = startBrowserVideoCapture({
              tier: nextStatus.tier,
              stream: mediaStream,
              initialRung: nextStatus.rung as ActiveVideoRungId,
              mimeType: preflightReport.mediaRecorderMp4MimeType,
              factories: captureFactories,
              onFragment: async (fragment) => {
                if (runtimeRef.current !== activeRuntime) return;
                const snap = activeRuntime.snapshot();
                if (
                  snap.durableLenBytes === 0 &&
                  snap.pendingFragments.length === 0 &&
                  fragment.hasKeyframe === false
                ) {
                  return;
                }
                await activeRuntime.pushFragment(fragment);
                if (
                  mountedRef.current &&
                  runtimeRef.current === activeRuntime
                ) {
                  setStatus(activeRuntime.status());
                }
              },
              onError: (err) => {
                if (
                  mountedRef.current &&
                  runtimeRef.current === activeRuntime
                ) {
                  setError(err.message);
                }
              },
            });
            captureRef.current = session;
          } catch (err) {
            runtimeRef.current = null;
            throw err;
          }
        }
        setStatus(nextStatus);
        setPacerSnapshot(pacer.snapshot());
        return nextStatus;
      } catch (err) {
        if (runtime) {
          await runtime.stop().catch(() => undefined);
        }
        if (
          mountedRef.current &&
          epochRef.current === epoch &&
          recordingEpochRef.current === startEpoch
        ) {
          setError(errorMessage(err));
        }
        return null;
      }
    }, [
      enabled,
      adapter,
      ensurePacer,
      writer,
      cameraGranted,
      cameraMaxWidth,
      cameraMaxHeight,
      cameraMaxFps,
      deviceFormFactor,
      desktop4k60OptIn,
      hostForced4kOnPhone,
      expectedTakeMinutes,
      pacedUplinkBps,
      measured4kProbe,
      normalizedCameraId,
      takeIndex,
      bucketConfigured,
      nowMs,
      audioClockSec,
      digestSha256,
      peer,
      channel,
      mediaStream,
      captureFactories,
      onSegmentSealed,
      onNotice,
    ]);

  const stopRecording =
    useCallback(async (): Promise<VideoKeeperStatus | null> => {
      recordingEpochRef.current += 1;
      const capture = captureRef.current;
      captureRef.current = null;
      const runtime = runtimeRef.current;
      try {
        if (capture) {
          await capture.stop().catch(() => undefined);
        }
        if (!runtime) return null;
        const nextStatus = await runtime.stop();
        const runtimeTakeIndex = runtimeTakeIndexRef.current;
        const currentProgress = takeProgressRef.current;
        if (
          currentProgress.takeIndex === runtimeTakeIndex &&
          nextStatus.totalDurableBytes > currentProgress.totalDurableBytes
        ) {
          takeProgressRef.current = {
            takeIndex: runtimeTakeIndex,
            nextSegmentIndex: Math.max(
              currentProgress.nextSegmentIndex,
              nextStatus.segmentIndex,
            ),
            totalDurableBytes: Math.max(
              currentProgress.totalDurableBytes,
              nextStatus.totalDurableBytes,
            ),
          };
        }
        if (mountedRef.current) {
          setStatus(nextStatus);
          if (pacerRef.current) {
            setPacerSnapshot(pacerRef.current.snapshot());
          }
        }
        return nextStatus;
      } catch (err) {
        if (mountedRef.current) {
          setError(errorMessage(err));
        }
        return null;
      }
    }, []);

  const pushFragment = useCallback(
    async (fragment: {
      readonly data: Uint8Array;
      readonly durationSec: number;
      readonly ptsSec: number;
      readonly hasKeyframe?: boolean;
    }): Promise<void> => {
      if (!enabled || !runtimeRef.current) return;
      try {
        await runtimeRef.current.pushFragment(fragment);
      } finally {
        if (mountedRef.current && runtimeRef.current) {
          setStatus(runtimeRef.current.status());
        }
      }
    },
    [enabled],
  );

  const reportPressure = useCallback(
    async (signals: PressureTelemetry): Promise<void> => {
      if (!enabled || !runtimeRef.current) return;
      const prevRung = runtimeRef.current.status().rung;
      let decision: Awaited<
        ReturnType<VideoKeeperRuntime["reportSignals"]>
      > | null = null;
      try {
        decision = await runtimeRef.current.reportSignals(signals);
        if (captureRef.current && decision) {
          if (decision.videoStopped) {
            const cap = captureRef.current;
            captureRef.current = null;
            await cap.stop().catch(() => undefined);
          } else if (
            decision.rung &&
            decision.rung !== "audio-only" &&
            decision.rung !== prevRung
          ) {
            await captureRef.current.reconfigure(
              decision.rung as ActiveVideoRungId,
            );
          }
        }
      } finally {
        if (mountedRef.current && runtimeRef.current) {
          setStatus(runtimeRef.current.status());
          if (decision && pacerRef.current) {
            setPacerSnapshot(pacerRef.current.snapshot());
          }
        }
      }
    },
    [enabled],
  );

  const enqueueUploadTask = useCallback<VideoUploadPacer["enqueue"]>(
    (taskOptions) => {
      const pacer = ensurePacer();
      if (!pacer) {
        throw new Error("Video keeper capture is disabled");
      }
      return pacer.enqueue(taskOptions);
    },
    [ensurePacer],
  );

  const activePreflight = enabled ? preflight : null;
  const activeStatus = enabled ? status : null;
  const tier = activeStatus?.tier ?? activePreflight?.capabilities.tier ?? null;
  const badge: "Reduced recovery" | null = activeStatus?.reducedRecoveryBadge
    ? "Reduced recovery"
    : (activePreflight?.capabilities.badge ?? null);

  return {
    enabled,
    preflight: activePreflight,
    preflighting: enabled && preflighting,
    tier,
    badge,
    status: activeStatus,
    pacerSnapshot: enabled ? pacerSnapshot : null,
    audioUploadActive: enabled ? audioUploadActive : false,
    error: enabled ? error : null,
    runPreflight,
    startRecording,
    stopRecording,
    pushFragment,
    setAudioUploadActive,
    reportPressure,
    enqueueUpload: enabled ? enqueueUploadTask : null,
  };
}

function resolveSafe(fn: () => void): void {
  try {
    fn();
  } catch {
    // Ignore duplicate gate settlement.
  }
}
