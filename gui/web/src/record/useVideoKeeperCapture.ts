import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { PressureReason } from "./keeper/pressureLadder";
import type { BrowserVideoCaptureSession } from "./keeper/videoCaptureTypes";
import {
  advanceTakeProgress,
  enqueueAudioPriorityGate,
  executeHookStartRecording,
  type PreflightProbeParams,
  recoverOpfsDescriptors,
  resolveHookStorageIdentity,
  retireCaptureAndRuntime,
  stepVideoDown,
  stopHookCaptureAndRuntime,
  type TakeProgress,
  type UseVideoKeeperCaptureOptions,
  type UseVideoKeeperCaptureResult,
  type VideoKeeperStatus,
} from "./keeper/videoKeeperHookHelpers";
import type {
  VideoKeeperRuntime,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import {
  createMemoryWriterSink,
  errorMessage,
  type OwnedOpfsWriter,
  openOwnedOpfsWriterEntry,
  retireOwnedVideoWriter,
  type VideoKeeperStorageMode,
  type VideoRecoveryDescriptor,
  type VideoSegmentUploadHandler,
} from "./keeper/videoKeeperWriterHelpers";
import type { VideoSegmentRecoveryReport } from "./keeper/videoOpfsWriter";
import {
  createVideoUploadPacer,
  type UploadPacerSnapshot,
  type VideoUploadPacer,
} from "./keeper/videoUploadPacer";
import { useVideoSendQueue } from "./useVideoSendQueue";
import {
  probeVideoPreflight,
  type VideoPreflightReport,
} from "./videoPreflight";

export type {
  UseVideoKeeperCaptureOptions,
  UseVideoKeeperCaptureResult,
  VideoKeeperStatus,
  VideoKeeperStorageMode,
  VideoRecoveryDescriptor,
  VideoSegmentUploadHandler,
};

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
    keepSegmentRecords = false,
    sessionId,
    participantId,
    cameraId = "default-camera",
    takeIndex = 0,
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
    opfsRoot,
    storageBackend,
    uploader = null,
    roomStopped = false,
    digestSha256,
    audioClockSec,
    takeClockSec,
    askedForSec,
    pacerOptions,
    liveCallMetrics = null,
    mediaStream = null,
    captureFactories,
    onSegmentSealed,
    onNotice,
    nowMs = defaultNowMs,
  } = options;
  const normalizedCameraId = cameraId.trim() || "default-camera";
  const {
    validSessionId,
    validParticipantId,
    validTakeIndex,
    opfsEligible,
    writerKey,
    storageResetKey,
    uploadScopeKey,
  } = resolveHookStorageIdentity({
    sessionId,
    participantId,
    takeIndex,
    hasWriter: writer !== undefined,
    hasStorageBackend: storageBackend !== undefined,
    hasOpfsRoot: opfsRoot !== undefined,
  });

  const [prevEnabled, setPrevEnabled] = useState(enabled);
  const [prevAudioUploadProp, setPrevAudioUploadProp] = useState(
    audioUploadActiveProp,
  );
  const [prevUploadScopeKey, setPrevUploadScopeKey] = useState(uploadScopeKey);
  const [opfsDeniedKey, setOpfsDeniedKey] = useState<string | null>(null);
  const [preflight, setPreflight] = useState<VideoPreflightReport | null>(null);
  const [preflighting, setPreflighting] = useState(false);
  const [status, setStatus] = useState<VideoKeeperStatus | null>(null);
  const [pacerSnapshot, setPacerSnapshot] =
    useState<UploadPacerSnapshot | null>(null);
  const [audioUploadOverride, setAudioUploadOverride] = useState<
    boolean | null
  >(null);
  /** Why video doesn't record in this take. A preflight doesn't clear it. */
  const [error, setError] = useState<string | null>(null);
  const [preflightError, setPreflightError] = useState<string | null>(null);
  const takeKey = `${uploadScopeKey}|${String(takeIndex)}`;
  const [prevTakeKey, setPrevTakeKey] = useState(takeKey);

  if (prevEnabled !== enabled) {
    setPrevEnabled(enabled);
    setPreflight(null);
    setPreflighting(false);
    setStatus(null);
    setPacerSnapshot(null);
    setOpfsDeniedKey(null);
    setAudioUploadOverride(null);
    setError(null);
    setPreflightError(null);
  }
  if (prevTakeKey !== takeKey) {
    setPrevTakeKey(takeKey);
    setError(null);
  }
  if (prevAudioUploadProp !== audioUploadActiveProp) {
    setPrevAudioUploadProp(audioUploadActiveProp);
    setAudioUploadOverride(null);
  }
  if (prevUploadScopeKey !== uploadScopeKey) {
    setPrevUploadScopeKey(uploadScopeKey);
    setOpfsDeniedKey(null);
  }

  const storageMode: VideoKeeperStorageMode =
    writer !== undefined
      ? "custom"
      : storageBackend !== undefined || (opfsEligible && opfsDeniedKey === null)
        ? "opfs"
        : "memory";

  const audioUploadActive = audioUploadOverride ?? audioUploadActiveProp;

  const mountedRef = useRef(true);
  const epochRef = useRef(0);
  const recordingEpochRef = useRef(0);
  const runtimeRef = useRef<VideoKeeperRuntime | null>(null);
  const runtimeOwnedWriterRef = useRef<OwnedOpfsWriter | null>(null);
  const captureRef = useRef<BrowserVideoCaptureSession | null>(null);
  const pacerRef = useRef<VideoUploadPacer | null>(null);
  const pacerUnsubRef = useRef<(() => void) | null>(null);
  const audioGateReleaseRef = useRef<(() => void) | null>(null);
  const fallbackWriterRef = useRef<VideoWriterSink | null>(null);
  const ownedOpfsWriterRef = useRef<OwnedOpfsWriter | null>(null);
  const takeProgressRef = useRef<TakeProgress>({
    takeKey: "",
    nextSegmentIndex: 0,
    totalDurableBytes: 0,
    load: null,
  });
  const runtimeTakeKeyRef = useRef("");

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
      audioGateReleaseRef.current = enqueueAudioPriorityGate(pacer);
    },
    [releaseAudioGate],
  );

  const liveCallMetricsRef = useRef(liveCallMetrics);
  useInsertionEffect(() => {
    liveCallMetricsRef.current = liveCallMetrics;
  });

  const ensurePacer = useCallback((): VideoUploadPacer | null => {
    if (!enabled) return null;
    if (pacerRef.current) return pacerRef.current;
    const nextPacer = createVideoUploadPacer(pacerOptions);
    nextPacer.setOnline(online);
    if (liveCallMetricsRef.current) {
      nextPacer.setLiveCallMetrics(liveCallMetricsRef.current);
    }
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

  const {
    send,
    copies,
    signal: uploadSignal,
    trackSegments,
    retry: retrySend,
    reset: resetSend,
    makeRoom,
  } = useVideoSendQueue({
    enabled,
    uploader,
    ensurePacer,
    scopeKey: uploadScopeKey,
    sessionId: validSessionId,
    participantId: validParticipantId,
    opfsRoot,
    scansDisk:
      keepSegmentRecords &&
      writer === undefined &&
      storageBackend === undefined,
    roomStopped,
    askedForSec,
  });

  const writerKeyRef = useRef(writerKey);
  const prevResetKeyRef = useRef(storageResetKey);
  useInsertionEffect(() => {
    writerKeyRef.current = writerKey;
  }, [writerKey]);

  const ensureOwnedOpfsWriter =
    useCallback(async (): Promise<OwnedOpfsWriter | null> => {
      if (writer !== undefined) return null;
      const existing = ownedOpfsWriterRef.current;
      if (existing && existing.key === writerKey) {
        return existing;
      }
      if (!opfsEligible || opfsDeniedKey === writerKey) {
        return null;
      }
      const callEpoch = epochRef.current;
      const callWriterKey = writerKey;
      const nextEntry = await openOwnedOpfsWriterEntry({
        writerKey: callWriterKey,
        storageBackend,
        validSessionId,
        validParticipantId,
        validTakeIndex,
        takeIndex,
        opfsRoot,
        makeRoom,
        onOpfsDenied: () => {
          if (mountedRef.current) setOpfsDeniedKey(callWriterKey);
        },
      });
      if (!nextEntry) return null;
      if (
        !mountedRef.current ||
        epochRef.current !== callEpoch ||
        writerKeyRef.current !== callWriterKey
      ) {
        retireOwnedVideoWriter(nextEntry);
        return null;
      }
      const winner = ownedOpfsWriterRef.current;
      if (winner && winner.key === callWriterKey) {
        retireOwnedVideoWriter(nextEntry);
        return winner;
      }
      if (winner && winner !== runtimeOwnedWriterRef.current) {
        retireOwnedVideoWriter(winner);
      }
      ownedOpfsWriterRef.current = nextEntry;
      setOpfsDeniedKey(null);
      return nextEntry;
    }, [
      writer,
      writerKey,
      opfsEligible,
      opfsDeniedKey,
      storageBackend,
      validSessionId,
      validParticipantId,
      validTakeIndex,
      opfsRoot,
      takeIndex,
      makeRoom,
    ]);

  const teardownActive = useCallback(() => {
    epochRef.current += 1;
    recordingEpochRef.current += 1;
    releaseAudioGate();
    resetSend();
    fallbackWriterRef.current = null;
    takeProgressRef.current = {
      takeKey: "",
      nextSegmentIndex: 0,
      totalDurableBytes: 0,
      load: null,
    };

    const owned = ownedOpfsWriterRef.current;
    ownedOpfsWriterRef.current = null;
    const runtimeOwned = runtimeOwnedWriterRef.current;
    runtimeOwnedWriterRef.current = null;
    const activeCapture = captureRef.current;
    captureRef.current = null;
    const activeRuntime = runtimeRef.current;
    runtimeRef.current = null;
    retireCaptureAndRuntime({
      activeCapture,
      activeRuntime,
      owned,
      runtimeOwned,
    });

    pacerUnsubRef.current?.();
    pacerUnsubRef.current = null;
    const activePacer = pacerRef.current;
    pacerRef.current = null;
    activePacer?.cancelAll("disabled");
  }, [releaseAudioGate, resetSend]);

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

  const liveMetricsUplink = liveCallMetrics?.measuredUplinkBps ?? null;
  const liveMetricsSend = liveCallMetrics?.liveCallSendBitrateBps ?? null;
  const liveMetricsRtt = liveCallMetrics?.rttMs ?? null;
  const liveMetricsJitter = liveCallMetrics?.jitterMs ?? null;
  const liveMetricsAt = liveCallMetrics?.observedAtMs ?? null;
  const hasLiveMetrics = liveCallMetrics !== null;
  useEffect(() => {
    if (!enabled) return;
    const pacer = pacerRef.current;
    if (!pacer) return;
    pacer.setLiveCallMetrics(
      hasLiveMetrics
        ? {
            measuredUplinkBps: liveMetricsUplink,
            liveCallSendBitrateBps: liveMetricsSend ?? 0,
            rttMs: liveMetricsRtt,
            jitterMs: liveMetricsJitter,
            observedAtMs: liveMetricsAt ?? undefined,
          }
        : null,
    );
  }, [
    enabled,
    hasLiveMetrics,
    liveMetricsUplink,
    liveMetricsSend,
    liveMetricsRtt,
    liveMetricsJitter,
    liveMetricsAt,
  ]);

  useEffect(() => {
    const changed = prevResetKeyRef.current !== storageResetKey;
    prevResetKeyRef.current = storageResetKey;
    if (!enabled) return;
    if (changed) fallbackWriterRef.current = null;
    const owned = ownedOpfsWriterRef.current;
    if (owned && owned.key !== writerKey) {
      ownedOpfsWriterRef.current = null;
      if (owned !== runtimeOwnedWriterRef.current) {
        retireOwnedVideoWriter(owned);
      }
    }
  }, [enabled, storageResetKey, writerKey]);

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

  const preflightParams = useMemo<PreflightProbeParams>(
    () => ({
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
    }),
    [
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
    ],
  );

  const runPreflight =
    useCallback(async (): Promise<VideoPreflightReport | null> => {
      if (!enabled || !mountedRef.current) return null;
      const epoch = epochRef.current;
      setPreflighting(true);
      setPreflightError(null);
      try {
        const report = await probeVideoPreflight(preflightParams);
        if (!mountedRef.current || epochRef.current !== epoch) {
          return null;
        }
        setPreflight(report);
        return report;
      } catch (err) {
        if (mountedRef.current && epochRef.current === epoch) {
          setPreflightError(errorMessage(err));
        }
        return null;
      } finally {
        if (mountedRef.current && epochRef.current === epoch) {
          setPreflighting(false);
        }
      }
    }, [enabled, preflightParams]);

  const stopRecording =
    useCallback(async (): Promise<VideoKeeperStatus | null> => {
      recordingEpochRef.current += 1;
      // Kept until it stopped: whoever else stops meanwhile waits for its last pictures.
      const capture = captureRef.current;
      const runtime = runtimeRef.current;
      const runtimeOwned = runtimeOwnedWriterRef.current;
      const showStopped = (stopped: VideoKeeperStatus) => {
        takeProgressRef.current = advanceTakeProgress(
          takeProgressRef.current,
          runtimeTakeKeyRef.current,
          stopped,
        );
        if (mountedRef.current) {
          setStatus(stopped);
          if (pacerRef.current) {
            setPacerSnapshot(pacerRef.current.snapshot());
          }
        }
      };
      try {
        const nextStatus = await stopHookCaptureAndRuntime({
          capture,
          runtime,
        });
        if (nextStatus) showStopped(nextStatus);
        return nextStatus;
      } catch (err) {
        if (runtime) showStopped(runtime.status());
        if (mountedRef.current) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        if (captureRef.current === capture) captureRef.current = null;
        if (runtimeOwnedWriterRef.current === runtimeOwned) {
          runtimeOwnedWriterRef.current = null;
        }
        if (
          runtimeOwned &&
          runtimeOwned.key !== writerKeyRef.current &&
          ownedOpfsWriterRef.current !== runtimeOwned
        ) {
          retireOwnedVideoWriter(runtimeOwned);
        }
      }
    }, []);

  const record = useCallback(
    async function record(
      stillWanted: () => boolean,
      withSound: boolean,
    ): Promise<VideoKeeperStatus | null> {
      if (!enabled || !mountedRef.current) return null;
      if (runtimeRef.current) {
        const currentStatus = runtimeRef.current.status();
        // For good in a take: audio may need the space, or the computer's time.
        const over =
          (runtimeRef.current.stoppedForRoom() ||
            currentStatus.load?.rung === "audio-only") &&
          runtimeTakeKeyRef.current === takeKey;
        if (currentStatus.phase === "recording" || over) {
          setStatus(currentStatus);
          return currentStatus;
        }
      }

      const epoch = epochRef.current;
      const startEpoch = recordingEpochRef.current + 1;
      recordingEpochRef.current = startEpoch;
      setError(null);
      setPreflightError(null);

      const pacer = ensurePacer();
      if (!pacer) return null;

      /** In a new segment, at its own place on the clock. */
      const startAgain = (sound: boolean) => {
        void stopRecording().then(() => {
          const nobodyElse = recordingEpochRef.current === startEpoch + 1;
          return nobodyElse ? record(stillWanted, sound) : null;
        });
      };

      return executeHookStartRecording({
        keepSegmentRecords,
        takeIndex,
        takeKey,
        cameraId: normalizedCameraId,
        preflightParams,
        activeAdapter: adapter,
        writer,
        pacer,
        nowMs,
        audioClockSec,
        takeClockSec,
        askedForSec,
        digestSha256,
        withSound,
        onSoundStalled: () => startAgain(false),
        onSmallerFailed: () => {
          takeProgressRef.current = {
            ...takeProgressRef.current,
            smallerFailed: true,
          };
          startAgain(withSound);
        },
        mediaStream,
        captureFactories,
        uploadSignal: uploadSignal(),
        trackSegments,
        isCurrentStart: () =>
          stillWanted() &&
          mountedRef.current &&
          epochRef.current === epoch &&
          recordingEpochRef.current === startEpoch,
        ensureOwnedOpfsWriter,
        getOrCreateFallbackWriter: () =>
          (fallbackWriterRef.current ??= createMemoryWriterSink()),
        takeProgressRef,
        runtimeRef,
        runtimeTakeKeyRef,
        runtimeOwnedWriterRef,
        ownedOpfsWriterRef,
        captureRef,
        isMounted: () => mountedRef.current,
        onSegmentSealed,
        onNotice,
        setPreflight,
        setStatus,
        setPacerSnapshot,
        setError,
      });
    },
    [
      enabled,
      keepSegmentRecords,
      adapter,
      ensurePacer,
      ensureOwnedOpfsWriter,
      uploadSignal,
      trackSegments,
      writer,
      preflightParams,
      normalizedCameraId,
      takeIndex,
      takeKey,
      nowMs,
      audioClockSec,
      takeClockSec,
      askedForSec,
      digestSha256,
      stopRecording,
      mediaStream,
      captureFactories,
      onSegmentSealed,
      onNotice,
    ],
  );

  const startRecording = useCallback(
    (stillWanted: () => boolean = () => true) => record(stillWanted, true),
    [record],
  );

  const pushFragment = useCallback(
    async (fragment: {
      readonly data: Uint8Array;
      readonly durationSec: number;
      readonly ptsSec: number;
      readonly hasKeyframe?: boolean;
      readonly startDelaySec?: number;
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

  const stepDown = useCallback(
    async (reason: PressureReason, mayEnd: boolean): Promise<boolean> => {
      const runtime = runtimeRef.current;
      if (!enabled || !runtime) return false;
      const epoch = recordingEpochRef.current;
      try {
        return await stepVideoDown({
          runtime,
          captureRef,
          camera: mediaStream?.getVideoTracks()[0] ?? null,
          reason,
          smallerFailed: takeProgressRef.current.smallerFailed === true,
          mayEnd,
          isCurrent: () => recordingEpochRef.current === epoch,
        });
      } catch (err) {
        if (mountedRef.current) setError(errorMessage(err));
        return true;
      } finally {
        if (mountedRef.current && runtimeRef.current === runtime) {
          setStatus(runtime.status());
        }
      }
    },
    [enabled, mediaStream],
  );

  const retryFailedUploads = useCallback(() => {
    if (!enabled || !mountedRef.current) return;
    retrySend();
  }, [enabled, retrySend]);

  const recoverSegments = useCallback(
    async (
      descriptors: readonly VideoRecoveryDescriptor[],
    ): Promise<readonly VideoSegmentRecoveryReport[]> => {
      if (!enabled || !mountedRef.current || descriptors.length === 0) {
        return [];
      }
      if (writer !== undefined) {
        return [];
      }
      const callEpoch = epochRef.current;
      const callWriterKey = writerKeyRef.current;
      const opfsWriter = await ensureOwnedOpfsWriter();
      if (
        !opfsWriter ||
        !mountedRef.current ||
        epochRef.current !== callEpoch ||
        writerKeyRef.current !== callWriterKey
      ) {
        return [];
      }
      return recoverOpfsDescriptors({
        opfsWriter,
        descriptors,
        isActive: () =>
          mountedRef.current &&
          epochRef.current === callEpoch &&
          writerKeyRef.current === callWriterKey &&
          ownedOpfsWriterRef.current === opfsWriter,
      });
    },
    [enabled, writer, ensureOwnedOpfsWriter],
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
    storageMode: enabled ? storageMode : "memory",
    pacerSnapshot: enabled ? pacerSnapshot : null,
    send,
    copies,
    audioUploadActive: enabled ? audioUploadActive : false,
    error: enabled ? (error ?? preflightError) : null,
    runPreflight,
    startRecording,
    stopRecording,
    pushFragment,
    setAudioUploadActive,
    stepDown,
    retryFailedUploads,
    recoverSegments,
    enqueueUpload: enabled ? enqueueUploadTask : null,
  };
}
