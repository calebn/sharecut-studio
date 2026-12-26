import { e2eVideoRotateSec } from "../monitor/e2eHook";
import type { GuestVideoUploader } from "../upload/videoSegmentUpload";
import type { TrackedSegments } from "../useVideoSendQueue";
import {
  acquireScreenWakeLock,
  defaultBrowserVideoAdapter,
  probeVideoPreflight,
  type VideoPreflightBrowserAdapter,
  type VideoPreflightReport,
} from "../videoPreflight";
import type { VideoSendView } from "../videoSendStatus";
import {
  type BrowserVideoCaptureFactories,
  type BrowserVideoCaptureSession,
  type MediaStreamLike,
  startBrowserVideoCapture,
} from "./browserVideoCapture";
import type { DataChannelLike, PeerConnectionLike } from "./directChannelGuard";
import type { PressureTelemetry } from "./pressureLadder";
import type {
  Measured4kProbe,
  VideoKeeperCapabilityReport,
} from "./videoCapabilities";
import type { VideoCopiesSource } from "./videoCopies";
import type { ActiveVideoRungId } from "./videoKeeperJournal";
import {
  createVideoKeeperRuntime,
  type KeeperNotice,
  type SealedSegmentDescriptor,
  type VideoKeeperRuntime,
  type VideoKeeperRuntimeDeps,
  type VideoWriterSink,
} from "./videoKeeperRuntime";
import {
  computeFallbackDigest,
  createSegmentRecordKeeper,
  errorMessage,
  hasBrowserOpfsDirectory,
  type OwnedOpfsWriter,
  resolveValidStoragePart,
  retireOwnedVideoWriter,
  type SegmentOutcomeRecord,
  type VideoKeeperStorageMode,
  type VideoRecoveryDescriptor,
} from "./videoKeeperWriterHelpers";
import type {
  VideoSegmentRecoveryReport,
  VideoSegmentStorageBackend,
} from "./videoOpfsWriter";
import type {
  UploadPacerSnapshot,
  VideoUploadPacer,
  VideoUploadPacerOptions,
} from "./videoUploadPacer";

export type VideoKeeperStatus = ReturnType<VideoKeeperRuntime["status"]>;

export type UseVideoKeeperCaptureOptions = {
  readonly enabled: boolean;
  readonly keepSegmentRecords?: boolean;
  readonly sessionId?: string;
  readonly participantId?: string;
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
  readonly opfsRoot?: FileSystemDirectoryHandle;
  readonly storageBackend?: VideoSegmentStorageBackend;
  readonly uploader?: GuestVideoUploader;
  readonly roomStopped?: boolean;
  readonly digestSha256?: VideoKeeperRuntimeDeps["digestSha256"];
  readonly audioClockSec?: () => number;
  readonly takeClockSec?: () => number;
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
  readonly storageMode: VideoKeeperStorageMode;
  readonly pacerSnapshot: UploadPacerSnapshot | null;
  readonly send: VideoSendView | null;
  readonly copies: VideoCopiesSource;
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
  readonly retryFailedUploads: () => void;
  readonly recoverSegments: (
    descriptors: readonly VideoRecoveryDescriptor[],
  ) => Promise<readonly VideoSegmentRecoveryReport[]>;
  readonly enqueueUpload: VideoUploadPacer["enqueue"] | null;
};

export type PreflightProbeParams = {
  readonly cameraGranted: boolean;
  readonly cameraMaxWidth: number;
  readonly cameraMaxHeight: number;
  readonly cameraMaxFps: number;
  readonly deviceFormFactor: "desktop" | "phone";
  readonly desktop4k60OptIn: boolean;
  readonly hostForced4kOnPhone: boolean;
  readonly expectedTakeMinutes: number;
  readonly pacedUplinkBps?: number;
  readonly measured4kProbe?: Measured4kProbe;
  readonly adapter?: VideoPreflightBrowserAdapter;
};

function resolveSafe(fn: () => void): void {
  try {
    fn();
  } catch {
    // Ignore duplicate gate settlement.
  }
}

export function enqueueAudioPriorityGate(pacer: VideoUploadPacer): () => void {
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
  return () => {
    resolveSafe(releaseGate);
    if (!gateStarted) {
      task.cancel("audio-upload-idle");
    }
  };
}

export function createConfiguredKeeperRuntime(params: {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly initialSegmentIndex: number;
  readonly initialTotalDurableBytes: number;
  readonly bucketConfigured: boolean;
  readonly preflightParams: PreflightProbeParams;
  readonly preflightReport: VideoPreflightReport;
  readonly activeAdapter?: VideoPreflightBrowserAdapter;
  readonly resolvedWriter: VideoWriterSink;
  readonly nowMs: () => number;
  readonly audioClockSec?: () => number;
  readonly takeClockSec?: () => number;
  readonly digestSha256?: VideoKeeperRuntimeDeps["digestSha256"];
  readonly pacer: VideoUploadPacer;
  readonly peer?: PeerConnectionLike;
  readonly channel?: DataChannelLike;
  readonly onSegmentOpened?: VideoKeeperRuntimeDeps["onSegmentOpened"];
  readonly onSegmentSealed: (segment: SealedSegmentDescriptor) => void;
  readonly onStopped?: VideoKeeperRuntimeDeps["onStopped"];
  readonly onNotice?: (notice: KeeperNotice) => void;
}): VideoKeeperRuntime {
  const {
    preflightParams,
    preflightReport,
    resolvedWriter,
    digestSha256,
    onSegmentSealed,
  } = params;
  const activeAdapter = params.activeAdapter ?? defaultBrowserVideoAdapter();
  const wakeLockAdapter = params.activeAdapter
    ? (params.activeAdapter.wakeLock ?? {})
    : undefined;

  return createVideoKeeperRuntime({
    cameraId: params.cameraId,
    takeIndex: params.takeIndex,
    initialSegmentIndex: params.initialSegmentIndex,
    initialTotalDurableBytes: params.initialTotalDurableBytes,
    bucketConfigured: params.bucketConfigured,
    rungInput: {
      deviceFormFactor: preflightParams.deviceFormFactor,
      cameraMaxWidth: preflightParams.cameraMaxWidth,
      cameraMaxHeight: preflightParams.cameraMaxHeight,
      cameraMaxFps: preflightParams.cameraMaxFps,
      desktop4k60OptIn: preflightParams.desktop4k60OptIn,
      hostForced4kOnPhone: preflightParams.hostForced4kOnPhone,
      expectedTakeMinutes: preflightParams.expectedTakeMinutes,
      pacedUplinkBps: preflightParams.pacedUplinkBps,
      measured4kProbe: preflightParams.measured4kProbe,
    },
    probeCapabilities: async () => ({
      isNativeApp: activeAdapter.isNativeApp?.() ?? false,
      cameraGranted: preflightParams.cameraGranted,
      workerHasMediaStreamTrackProcessor:
        preflightReport.workerHasMediaStreamTrackProcessor,
      hasVideoEncoder: preflightReport.hasVideoEncoder,
      supportsWebCodecsH264: preflightReport.supportsWebCodecsH264,
      mediaRecorderMp4MimeType: preflightReport.mediaRecorderMp4MimeType,
      opfsWritable: preflightReport.opfsWritable,
      storageEstimate: preflightReport.storage.estimate,
      signals: preflightReport.signals,
    }),
    nowMs: params.nowMs,
    audioClockSec: params.audioClockSec,
    takeClockSec: params.takeClockSec,
    writer: resolvedWriter,
    digestSha256:
      digestSha256 ??
      ((segmentIndex, durableLenBytes) =>
        computeFallbackDigest(resolvedWriter, segmentIndex, durableLenBytes)),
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
    pacer: params.pacer,
    rotateSec: e2eVideoRotateSec(),
    peer: params.peer,
    channel: params.channel,
    onSegmentOpened: params.onSegmentOpened,
    onSegmentSealed,
    onStopped: params.onStopped,
    onNotice: params.onNotice,
  });
}

export function startHookCaptureSession(params: {
  readonly tier: "K2" | "K3";
  readonly stream: MediaStreamLike;
  readonly initialRung: ActiveVideoRungId;
  readonly mimeType: string | null;
  readonly factories?: BrowserVideoCaptureFactories;
  readonly activeRuntime: VideoKeeperRuntime;
  readonly isRuntimeCurrent: () => boolean;
  readonly onStatusUpdate: (status: VideoKeeperStatus) => void;
  readonly onErrorMessage: (message: string) => void;
}): BrowserVideoCaptureSession {
  const { activeRuntime, isRuntimeCurrent, onStatusUpdate, onErrorMessage } =
    params;
  return startBrowserVideoCapture({
    tier: params.tier,
    stream: params.stream,
    initialRung: params.initialRung,
    mimeType: params.mimeType,
    factories: params.factories,
    onFragment: async (fragment) => {
      // A runtime that is no longer current still owns its recorder's last bytes.
      if (activeRuntime.status().phase !== "recording") return;
      const snap = activeRuntime.snapshot();
      if (
        snap.durableLenBytes === 0 &&
        snap.pendingFragments.length === 0 &&
        fragment.hasKeyframe === false
      ) {
        return;
      }
      await activeRuntime.pushFragment(fragment);
      if (isRuntimeCurrent()) {
        onStatusUpdate(activeRuntime.status());
      }
    },
    onError: (err) => {
      if (isRuntimeCurrent()) {
        onErrorMessage(err.message);
      }
    },
  });
}

export function retireCaptureAndRuntime(params: {
  readonly activeCapture: BrowserVideoCaptureSession | null;
  readonly activeRuntime: VideoKeeperRuntime | null;
  readonly owned: OwnedOpfsWriter | null;
  readonly runtimeOwned: OwnedOpfsWriter | null;
}): void {
  const { activeCapture, activeRuntime, owned, runtimeOwned } = params;
  const retireTarget = owned ?? runtimeOwned;
  const retireAll = () => {
    retireOwnedVideoWriter(owned);
    if (runtimeOwned && runtimeOwned !== owned) {
      retireOwnedVideoWriter(runtimeOwned);
    }
  };
  if (activeCapture) {
    void activeCapture
      .stop()
      .catch(() => undefined)
      .finally(() => {
        if (activeRuntime) {
          void activeRuntime
            .stop()
            .catch(() => undefined)
            .finally(retireAll);
        } else {
          retireAll();
        }
      });
  } else if (activeRuntime) {
    void activeRuntime
      .stop()
      .catch(() => undefined)
      .finally(retireAll);
  } else if (retireTarget) {
    retireAll();
  }
}

export async function recoverOpfsDescriptors(params: {
  readonly opfsWriter: OwnedOpfsWriter;
  readonly descriptors: readonly VideoRecoveryDescriptor[];
  readonly isActive: () => boolean;
}): Promise<readonly VideoSegmentRecoveryReport[]> {
  const reports: VideoSegmentRecoveryReport[] = [];
  for (const descriptor of params.descriptors) {
    if (!params.isActive()) break;
    const recoveryPromise = params.opfsWriter.writer.recoverDurableSegment(
      descriptor.segmentIndex,
      descriptor.durableLenBytes,
    );
    params.opfsWriter.inFlightReads.add(recoveryPromise);
    try {
      const report = await recoveryPromise;
      reports.push(report);
    } finally {
      params.opfsWriter.inFlightReads.delete(recoveryPromise);
    }
  }
  return reports;
}

export type HookStorageIdentity = {
  readonly validSessionId: string | null;
  readonly validParticipantId: string | null;
  readonly validTakeIndex: boolean;
  readonly opfsEligible: boolean;
  readonly writerKey: string;
  readonly storageResetKey: string;
  readonly uploadScopeKey: string;
};

export function resolveHookStorageIdentity(params: {
  readonly sessionId?: string;
  readonly participantId?: string;
  readonly takeIndex: number;
  readonly hasWriter: boolean;
  readonly hasStorageBackend: boolean;
  readonly hasOpfsRoot: boolean;
}): HookStorageIdentity {
  const validSessionId = resolveValidStoragePart(params.sessionId);
  const validParticipantId = resolveValidStoragePart(params.participantId);
  const validTakeIndex =
    Number.isSafeInteger(params.takeIndex) && params.takeIndex >= 0;
  const opfsEligible =
    params.hasStorageBackend ||
    (validSessionId !== null &&
      validParticipantId !== null &&
      validTakeIndex &&
      (params.hasOpfsRoot || hasBrowserOpfsDirectory()));
  const writerKey = `${validSessionId ?? ""}|${validParticipantId ?? ""}|${String(params.takeIndex)}|${params.hasStorageBackend ? "backend" : params.hasOpfsRoot ? "root" : "nav"}`;
  const storageResetKey = `${writerKey}|${String(params.hasWriter)}|${String(params.hasStorageBackend)}|${String(params.hasOpfsRoot)}`;
  return {
    validSessionId,
    validParticipantId,
    validTakeIndex,
    opfsEligible,
    writerKey,
    storageResetKey,
    uploadScopeKey: `${validSessionId ?? ""}|${validParticipantId ?? ""}`,
  };
}

export type TakeProgress = {
  readonly takeKey: string;
  readonly nextSegmentIndex: number;
  readonly totalDurableBytes: number;
  readonly endSec: number;
};

export function advanceTakeProgress(
  currentProgress: TakeProgress,
  runtimeTakeKey: string,
  nextStatus: VideoKeeperStatus,
): TakeProgress {
  if (
    currentProgress.takeKey !== runtimeTakeKey ||
    nextStatus.totalDurableBytes <= currentProgress.totalDurableBytes
  ) {
    return currentProgress;
  }
  return {
    ...currentProgress,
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

export async function applyHookPressureDecision(params: {
  readonly runtime: VideoKeeperRuntime;
  readonly captureRef: { current: BrowserVideoCaptureSession | null };
  readonly signals: PressureTelemetry;
}): Promise<boolean> {
  const { runtime, captureRef, signals } = params;
  const prevRung = runtime.status().rung;
  const decision = await runtime.reportSignals(signals);
  if (captureRef.current) {
    if (decision.videoStopped) {
      const cap = captureRef.current;
      captureRef.current = null;
      await cap.stop().catch(() => undefined);
    } else if (
      decision.rung &&
      decision.rung !== "audio-only" &&
      decision.rung !== prevRung
    ) {
      await captureRef.current.reconfigure(decision.rung as ActiveVideoRungId);
    }
  }
  return true;
}

export async function stopHookCaptureAndRuntime(params: {
  readonly capture: BrowserVideoCaptureSession | null;
  readonly runtime: VideoKeeperRuntime | null;
}): Promise<VideoKeeperStatus | null> {
  if (params.capture) {
    await params.capture.stop().catch(() => undefined);
  }
  if (!params.runtime) return null;
  return params.runtime.stop();
}

export async function executeHookStartRecording(params: {
  readonly keepSegmentRecords: boolean;
  readonly takeIndex: number;
  readonly uploadScopeKey: string;
  readonly cameraId: string;
  readonly bucketConfigured: boolean;
  readonly preflightParams: PreflightProbeParams;
  readonly activeAdapter?: VideoPreflightBrowserAdapter;
  readonly writer?: VideoWriterSink;
  readonly pacer: VideoUploadPacer;
  readonly nowMs: () => number;
  readonly audioClockSec?: () => number;
  readonly takeClockSec?: () => number;
  readonly digestSha256?: VideoKeeperRuntimeDeps["digestSha256"];
  readonly peer?: PeerConnectionLike;
  readonly channel?: DataChannelLike;
  readonly mediaStream: MediaStreamLike | null;
  readonly captureFactories?: BrowserVideoCaptureFactories;
  readonly uploadSignal: AbortSignal;
  readonly trackSegments: (
    takeIndex: number,
    durable: boolean,
  ) => TrackedSegments;
  readonly isCurrentStart: () => boolean;
  readonly ensureOwnedOpfsWriter: () => Promise<OwnedOpfsWriter | null>;
  readonly getOrCreateFallbackWriter: () => VideoWriterSink;
  readonly takeProgressRef: { current: TakeProgress };
  readonly runtimeRef: { current: VideoKeeperRuntime | null };
  readonly runtimeTakeKeyRef: { current: string };
  readonly runtimeOwnedWriterRef: { current: OwnedOpfsWriter | null };
  readonly ownedOpfsWriterRef: { current: OwnedOpfsWriter | null };
  readonly captureRef: { current: BrowserVideoCaptureSession | null };
  readonly isMounted: () => boolean;
  readonly onSegmentSealed?: (segment: SealedSegmentDescriptor) => void;
  readonly enqueueSealedSegment: (
    segment: SealedSegmentDescriptor,
    targetWriter: VideoWriterSink,
    inFlightReads: Set<Promise<unknown>> | null,
    signal: AbortSignal,
    record: SegmentOutcomeRecord | null,
  ) => void;
  readonly onNotice?: (notice: KeeperNotice) => void;
  readonly setPreflight: (report: VideoPreflightReport) => void;
  readonly setStatus: (status: VideoKeeperStatus) => void;
  readonly setPacerSnapshot: (snapshot: UploadPacerSnapshot) => void;
  readonly setError: (message: string) => void;
}): Promise<VideoKeeperStatus | null> {
  const {
    takeIndex,
    isCurrentStart,
    takeProgressRef,
    runtimeOwnedWriterRef,
    ownedOpfsWriterRef,
  } = params;
  const takeKey = `${params.uploadScopeKey}|${String(takeIndex)}`;
  if (takeProgressRef.current.takeKey !== takeKey) {
    takeProgressRef.current = {
      takeKey,
      nextSegmentIndex: 0,
      totalDurableBytes: 0,
      endSec: 0,
    };
  }
  const startProgress = takeProgressRef.current;
  let runtime: VideoKeeperRuntime | null = null;
  let ownedEntry: OwnedOpfsWriter | null = null;

  try {
    ownedEntry =
      params.writer === undefined ? await params.ensureOwnedOpfsWriter() : null;
    if (!isCurrentStart()) {
      return null;
    }
    const resolvedWriter: VideoWriterSink =
      params.writer ?? ownedEntry?.writer ?? params.getOrCreateFallbackWriter();

    const preflightReport = await probeVideoPreflight(params.preflightParams);
    if (!isCurrentStart()) {
      return null;
    }
    params.setPreflight(preflightReport);

    const records =
      params.keepSegmentRecords && ownedEntry?.records
        ? createSegmentRecordKeeper(ownedEntry.records, takeIndex)
        : null;

    const tracked = params.trackSegments(
      takeIndex,
      resolvedWriter.durable !== false,
    );
    const activeRuntime = createConfiguredKeeperRuntime({
      cameraId: params.cameraId,
      takeIndex,
      initialSegmentIndex: startProgress.nextSegmentIndex,
      initialTotalDurableBytes: startProgress.totalDurableBytes,
      bucketConfigured: params.bucketConfigured,
      preflightParams: params.preflightParams,
      preflightReport,
      activeAdapter: params.activeAdapter,
      resolvedWriter,
      nowMs: params.nowMs,
      audioClockSec: params.audioClockSec,
      takeClockSec: () =>
        Math.max(params.takeClockSec?.() ?? 0, takeProgressRef.current.endSec),
      digestSha256: params.digestSha256,
      pacer: params.pacer,
      peer: params.peer,
      channel: params.channel,
      onSegmentOpened: (segment) => {
        records?.opened(segment);
        tracked.opened(segment.segmentIndex);
      },
      onStopped: (bytesUnsealed) => {
        records?.close();
        tracked.stopped(bytesUnsealed);
      },
      onSegmentSealed: (segment) => {
        const record = records?.sealed(segment) ?? null;
        const progress = takeProgressRef.current;
        if (progress.takeKey === takeKey) {
          takeProgressRef.current = {
            ...progress,
            endSec: Math.max(progress.endSec, segment.segmentEndedSec),
          };
        }
        params.onSegmentSealed?.(segment);
        params.enqueueSealedSegment(
          segment,
          resolvedWriter,
          ownedEntry?.inFlightReads ?? null,
          params.uploadSignal,
          record,
        );
      },
      onNotice: params.onNotice,
    });
    runtime = activeRuntime;
    runtimeOwnedWriterRef.current = ownedEntry;

    const nextStatus = await activeRuntime.start();
    if (!isCurrentStart()) {
      await activeRuntime.stop().catch(() => undefined);
      if (runtimeOwnedWriterRef.current === ownedEntry) {
        runtimeOwnedWriterRef.current = null;
      }
      if (ownedEntry && ownedOpfsWriterRef.current !== ownedEntry) {
        retireOwnedVideoWriter(ownedEntry);
      }
      return null;
    }
    params.runtimeRef.current = activeRuntime;
    params.runtimeTakeKeyRef.current = takeKey;
    if (
      params.mediaStream &&
      (nextStatus.tier === "K2" || nextStatus.tier === "K3") &&
      !nextStatus.videoStopped
    ) {
      try {
        params.captureRef.current = startHookCaptureSession({
          tier: nextStatus.tier,
          stream: params.mediaStream,
          initialRung: nextStatus.rung as ActiveVideoRungId,
          mimeType: preflightReport.mediaRecorderMp4MimeType,
          factories: params.captureFactories,
          activeRuntime,
          isRuntimeCurrent: () =>
            params.isMounted() && params.runtimeRef.current === activeRuntime,
          onStatusUpdate: params.setStatus,
          onErrorMessage: params.setError,
        });
      } catch (err) {
        params.runtimeRef.current = null;
        throw err;
      }
    }
    params.setStatus(nextStatus);
    params.setPacerSnapshot(params.pacer.snapshot());
    return nextStatus;
  } catch (err) {
    if (runtime) {
      await runtime.stop().catch(() => undefined);
    }
    if (runtimeOwnedWriterRef.current === ownedEntry) {
      runtimeOwnedWriterRef.current = null;
    }
    if (ownedEntry && ownedOpfsWriterRef.current !== ownedEntry) {
      retireOwnedVideoWriter(ownedEntry);
    }
    if (isCurrentStart()) {
      params.setError(errorMessage(err));
    }
    return null;
  }
}
