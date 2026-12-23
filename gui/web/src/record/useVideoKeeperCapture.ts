import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { BrowserVideoCaptureSession } from "./keeper/browserVideoCapture";
import type { PressureTelemetry } from "./keeper/pressureLadder";
import {
  advanceTakeProgress,
  applyHookPressureDecision,
  enqueueAudioPriorityGate,
  executeHookStartRecording,
  type PreflightProbeParams,
  recoverOpfsDescriptors,
  resolveHookStorageIdentity,
  retireCaptureAndRuntime,
  stopHookCaptureAndRuntime,
  type TakeProgress,
  type UseVideoKeeperCaptureOptions,
  type UseVideoKeeperCaptureResult,
  type VideoKeeperStatus,
} from "./keeper/videoKeeperHookHelpers";
import type {
  SealedSegmentDescriptor,
  VideoKeeperRuntime,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import {
  createMemoryWriterSink,
  createSegmentUploadJob,
  EMPTY_UPLOAD_STATS,
  errorMessage,
  type OwnedOpfsWriter,
  openOwnedOpfsWriterEntry,
  retireOwnedVideoWriter,
  type SegmentOutcomeRecord,
  type SegmentUploadJob,
  scheduleSegmentUploadStep,
  type VideoKeeperStorageMode,
  type VideoRecoveryDescriptor,
  type VideoSegmentUploadHandler,
  type VideoSegmentUploadStats,
} from "./keeper/videoKeeperWriterHelpers";
import type { VideoSegmentRecoveryReport } from "./keeper/videoOpfsWriter";
import {
  createVideoUploadPacer,
  type UploadPacerSnapshot,
  type UploadTaskHandle,
  type VideoUploadPacer,
} from "./keeper/videoUploadPacer";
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
  VideoSegmentUploadStats,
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
    opfsRoot,
    storageBackend,
    uploadSegment,
    digestSha256,
    audioClockSec,
    takeClockSec,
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
  const [uploadStats, setUploadStats] =
    useState<VideoSegmentUploadStats>(EMPTY_UPLOAD_STATS);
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
    setUploadStats(EMPTY_UPLOAD_STATS);
    setOpfsDeniedKey(null);
    setAudioUploadOverride(null);
    setError(null);
  }
  if (prevAudioUploadProp !== audioUploadActiveProp) {
    setPrevAudioUploadProp(audioUploadActiveProp);
    setAudioUploadOverride(null);
  }
  if (prevUploadScopeKey !== uploadScopeKey) {
    setPrevUploadScopeKey(uploadScopeKey);
    setUploadStats(EMPTY_UPLOAD_STATS);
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
  const uploadEpochRef = useRef(0);
  const runtimeRef = useRef<VideoKeeperRuntime | null>(null);
  const runtimeOwnedWriterRef = useRef<OwnedOpfsWriter | null>(null);
  const captureRef = useRef<BrowserVideoCaptureSession | null>(null);
  const pacerRef = useRef<VideoUploadPacer | null>(null);
  const pacerUnsubRef = useRef<(() => void) | null>(null);
  const audioGateReleaseRef = useRef<(() => void) | null>(null);
  const fallbackWriterRef = useRef<VideoWriterSink | null>(null);
  const ownedOpfsWriterRef = useRef<OwnedOpfsWriter | null>(null);
  const uploadAbortRef = useRef<AbortController>(new AbortController());
  const activeUploadTasksRef = useRef<Set<UploadTaskHandle<void>>>(new Set());
  const failedUploadsRef = useRef<Map<string, SegmentUploadJob>>(new Map());
  const uploadSegmentRef = useRef<VideoSegmentUploadHandler | undefined>(
    uploadSegment,
  );
  useInsertionEffect(() => {
    uploadSegmentRef.current = uploadSegment;
  }, [uploadSegment]);
  const takeProgressRef = useRef<TakeProgress>({
    takeKey: "",
    nextSegmentIndex: 0,
    totalDurableBytes: 0,
    endSec: 0,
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

  const writerKeyRef = useRef(writerKey);
  const prevResetKeyRef = useRef(storageResetKey);
  const prevUploadScopeRef = useRef(uploadScopeKey);
  useInsertionEffect(() => {
    writerKeyRef.current = writerKey;
  }, [writerKey]);

  const resetTakeUploads = useCallback(() => {
    uploadEpochRef.current += 1;
    uploadAbortRef.current.abort();
    uploadAbortRef.current = new AbortController();
    for (const task of activeUploadTasksRef.current) {
      task.cancel("retired");
    }
    activeUploadTasksRef.current.clear();
    failedUploadsRef.current.clear();
  }, []);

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
    ]);

  const startUploadJob = useCallback(
    (job: SegmentUploadJob) => {
      const pacer = ensurePacer();
      if (!pacer) return;
      const uploadEpoch = uploadEpochRef.current;
      scheduleSegmentUploadStep({
        job,
        pacer,
        isActive: () =>
          mountedRef.current && uploadEpochRef.current === uploadEpoch,
        activeTasks: activeUploadTasksRef.current,
        onSuccess: (key) => {
          failedUploadsRef.current.delete(key);
          setUploadStats((prev) => ({
            uploadedCount: prev.uploadedCount + 1,
            failedCount: failedUploadsRef.current.size,
            lastUploadError:
              failedUploadsRef.current.size === 0 ? null : prev.lastUploadError,
          }));
        },
        onFailure: (failed, err) => {
          failedUploadsRef.current.set(failed.key, failed);
          setUploadStats((prev) => ({
            ...prev,
            failedCount: failedUploadsRef.current.size,
            lastUploadError: errorMessage(err),
          }));
        },
      });
    },
    [ensurePacer],
  );

  const enqueueSealedSegment = useCallback(
    (
      segment: SealedSegmentDescriptor,
      targetWriter: VideoWriterSink,
      inFlightReads: Set<Promise<unknown>> | null,
      signal: AbortSignal,
      record: SegmentOutcomeRecord | null,
    ) => {
      const handler = uploadSegmentRef.current;
      if (signal.aborted || !handler) return;
      startUploadJob(
        createSegmentUploadJob({
          segment,
          writer: targetWriter,
          inFlightReads,
          signal,
          handler,
          record,
        }),
      );
    },
    [startUploadJob],
  );

  const teardownActive = useCallback(() => {
    epochRef.current += 1;
    recordingEpochRef.current += 1;
    releaseAudioGate();
    resetTakeUploads();
    fallbackWriterRef.current = null;
    takeProgressRef.current = {
      takeKey: "",
      nextSegmentIndex: 0,
      totalDurableBytes: 0,
      endSec: 0,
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
  }, [releaseAudioGate, resetTakeUploads]);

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

  useEffect(() => {
    const changed = prevResetKeyRef.current !== storageResetKey;
    prevResetKeyRef.current = storageResetKey;
    const leftRoom = prevUploadScopeRef.current !== uploadScopeKey;
    prevUploadScopeRef.current = uploadScopeKey;
    if (!enabled) return;
    if (leftRoom) resetTakeUploads();
    if (changed) fallbackWriterRef.current = null;
    const owned = ownedOpfsWriterRef.current;
    if (owned && owned.key !== writerKey) {
      ownedOpfsWriterRef.current = null;
      if (owned !== runtimeOwnedWriterRef.current) {
        retireOwnedVideoWriter(owned);
      }
    }
  }, [enabled, storageResetKey, uploadScopeKey, writerKey, resetTakeUploads]);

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
      setError(null);
      try {
        const report = await probeVideoPreflight(preflightParams);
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
    }, [enabled, preflightParams]);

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

      const pacer = ensurePacer();
      if (!pacer) return null;

      return executeHookStartRecording({
        keepSegmentRecords,
        takeIndex,
        uploadScopeKey,
        cameraId: normalizedCameraId,
        bucketConfigured,
        preflightParams,
        activeAdapter: adapter,
        writer,
        pacer,
        nowMs,
        audioClockSec,
        takeClockSec,
        digestSha256,
        peer,
        channel,
        mediaStream,
        captureFactories,
        uploadSignal: uploadAbortRef.current.signal,
        isCurrentStart: () =>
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
        enqueueSealedSegment,
        onNotice,
        setPreflight,
        setStatus,
        setPacerSnapshot,
        setError,
      });
    }, [
      enabled,
      keepSegmentRecords,
      adapter,
      ensurePacer,
      ensureOwnedOpfsWriter,
      enqueueSealedSegment,
      writer,
      preflightParams,
      normalizedCameraId,
      takeIndex,
      uploadScopeKey,
      bucketConfigured,
      nowMs,
      audioClockSec,
      takeClockSec,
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
      const runtimeOwned = runtimeOwnedWriterRef.current;
      try {
        const nextStatus = await stopHookCaptureAndRuntime({
          capture,
          runtime,
        });
        if (!nextStatus) return null;
        takeProgressRef.current = advanceTakeProgress(
          takeProgressRef.current,
          runtimeTakeKeyRef.current,
          nextStatus,
        );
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
      } finally {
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
      let reported = false;
      try {
        reported = await applyHookPressureDecision({
          runtime: runtimeRef.current,
          captureRef,
          signals,
        });
      } finally {
        if (mountedRef.current && runtimeRef.current) {
          setStatus(runtimeRef.current.status());
          if (reported && pacerRef.current) {
            setPacerSnapshot(pacerRef.current.snapshot());
          }
        }
      }
    },
    [enabled],
  );

  const retryFailedUploads = useCallback(() => {
    if (!enabled || !mountedRef.current) return;
    const entries = Array.from(failedUploadsRef.current.values()).filter(
      (job) => !job.stopped,
    );
    if (entries.length > 0) {
      for (const job of entries) failedUploadsRef.current.delete(job.key);
      const left = failedUploadsRef.current.size;
      setUploadStats((prev) => ({
        ...prev,
        failedCount: left,
        lastUploadError: left === 0 ? null : prev.lastUploadError,
      }));
      for (const job of entries) {
        startUploadJob(job);
      }
    }
    pacerRef.current?.wakeRetries("video-segment");
  }, [enabled, startUploadJob]);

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
    uploadStats: enabled ? uploadStats : EMPTY_UPLOAD_STATS,
    audioUploadActive: enabled ? audioUploadActive : false,
    error: enabled ? error : null,
    runPreflight,
    startRecording,
    stopRecording,
    pushFragment,
    setAudioUploadActive,
    reportPressure,
    retryFailedUploads,
    recoverSegments,
    enqueueUpload: enabled ? enqueueUploadTask : null,
  };
}
