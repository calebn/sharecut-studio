import {
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useModels } from "../models";
import {
  askedForMs,
  type BrowserVideoCaptureFactories,
  type CameraPermissionsNavigator,
  cameraGrantFailed,
  canRecordLocalRoomVideo,
  defaultBrowserVideoAdapter,
  deriveLiveCallMetrics,
  type GuestVideoUploader,
  type HostCamera,
  type LiveVideoSendCaps,
  type LocalLiveVideoMode,
  livePictureOffLine,
  liveTakeOpen,
  lowerRung,
  type MediaStreamTrackLike,
  type MeshIceDiagnostics,
  mapRoomToLiveVideo,
  type PressureParts,
  parkedVideoSend,
  pictureLines,
  prefersReducedMotionNow,
  type RecordSnapshot,
  recordingClockMs,
  resolveLiveVideoRoomGate,
  setLocalLiveVideo,
  useAudioReserve,
  useCameraPermission,
  useVideoKeeperCapture,
  useVideoPressure,
  useVideoReport,
  type VideoPreflightBrowserAdapter,
  type VideoPreflightReport,
  type VideoSegmentStorageBackend,
  type VideoSendSummary,
  type VideoWriterSink,
  videoLoadLine,
  videoSendSummary,
} from "../record";
import type { ViewerWidth } from "../system/roomViewModel";
import { RecordLiveVideoPanel } from "./RecordLiveVideoPanel";
import { VideoCopies } from "./VideoCopies";

export type RecordRoomLiveVideoProps = {
  readonly snapshot: RecordSnapshot | null;
  readonly localParticipantId?: string | null;
  readonly online?: boolean;
  readonly viewerWidth?: ViewerWidth;
  readonly audioUploadActive?: boolean;
  readonly snapshotReceivedAtMs?: number | null;
  readonly people?: readonly {
    readonly id?: string;
    readonly speaking?: boolean;
  }[];
  readonly headingLevel?: 2 | 3;
  /** `sfu` when live media goes through the host's media server (#6557). */
  readonly liveMedia?: "mesh" | "sfu";
  /** Live-call ICE diagnostics (RTT, jitter, outgoing bitrate) for upload pacing. */
  readonly iceDiagnostics?: MeshIceDiagnostics | null;
  readonly videoEnabled?: boolean;
  readonly keepSegmentRecords?: boolean;
  /** Where the panel shows, when that isn't here: null while that place isn't on screen. */
  readonly slot?: HTMLElement | null;
  /** The camera isn't recorded while this holds; its live picture goes on. */
  readonly holdRecording?: boolean;
  /** Tells how the camera is, now and when that changes. */
  readonly onCameraChange?: (camera: HostCamera) => void;
  /** What stands under the camera about its recording, in place of the guest's lines. */
  readonly recordingNote?: (facts: {
    readonly cameraOn: boolean;
    /** What a busy computer or a low battery did to the pictures in the open take. */
    readonly load: readonly string[];
    readonly preflight: VideoPreflightReport | null;
  }) => ReactNode;
  readonly bootstrapCapabilities?: readonly string[] | null;
  readonly bootstrapVideoEnabled?: boolean;
  readonly cameraNavigator?: CameraPermissionsNavigator;
  readonly preflightAdapter?: VideoPreflightBrowserAdapter;
  readonly captureFactories?: BrowserVideoCaptureFactories;
  readonly pressureParts?: (camera: MediaStreamTrackLike) => PressureParts;
  readonly videoWriter?: VideoWriterSink;
  readonly opfsRoot?: FileSystemDirectoryHandle;
  readonly storageBackend?: VideoSegmentStorageBackend;
  readonly uploader?: GuestVideoUploader;
  readonly onSendSummary?: (summary: VideoSendSummary) => void;
  readonly quietSend?: boolean;
};

const PACER_OPTIONS = { preemptActiveVideo: true } as const;

type RecordRoomLiveVideoActiveProps = RecordRoomLiveVideoProps & {
  readonly snapshot: RecordSnapshot;
  readonly effectiveVideoEnabled: boolean;
  readonly roomCapabilityVideo: boolean;
};

function RecordRoomLiveVideoActive({
  snapshot,
  snapshotReceivedAtMs,
  localParticipantId,
  online = true,
  viewerWidth = "desktop",
  audioUploadActive = false,
  people,
  headingLevel = 2,
  liveMedia,
  iceDiagnostics,
  effectiveVideoEnabled,
  roomCapabilityVideo,
  cameraNavigator,
  preflightAdapter,
  captureFactories,
  pressureParts,
  videoWriter,
  opfsRoot,
  storageBackend,
  uploader = null,
  onSendSummary,
  quietSend,
  keepSegmentRecords = false,
  slot,
  holdRecording = false,
  onCameraChange,
  recordingNote,
}: RecordRoomLiveVideoActiveProps) {
  const [preferredDeviceId, setPreferredDeviceId] = useState("");
  const [persistedOverride, setPersistedOverride] = useState<boolean | null>(
    null,
  );
  const [persisting, setPersisting] = useState(false);
  const [lifecycleError, setLifecycleError] = useState<string | null>(null);
  const [effectiveVideoMode, setEffectiveVideoMode] =
    useState<LocalLiveVideoMode | null>(null);
  const [sendCaps, setSendCaps] = useState<LiveVideoSendCaps | null>(null);

  const camera = useCameraPermission({
    enabled: true,
    deviceId: preferredDeviceId,
    navigator: cameraNavigator,
  });
  const {
    requestCamera,
    stopCamera,
    stream: cameraStream,
    status: cameraStatus,
    copy: cameraCopy,
    promptSlow: cameraPromptSlow,
    devices: cameraDevices,
    selectedDeviceId: cameraSelectedDeviceId,
  } = camera;

  const normalizedLocalId = localParticipantId?.trim() || undefined;
  const [knownLocalId, setKnownLocalId] = useState(normalizedLocalId);
  if (normalizedLocalId && normalizedLocalId !== knownLocalId) {
    setKnownLocalId(normalizedLocalId);
  }
  const cameraGranted = cameraStatus === "granted";
  const preflightCameraGranted =
    !cameraGrantFailed(cameraStatus) && cameraStatus !== "lost";
  const clockRef = useRef({
    snapshot,
    receivedAtMs: snapshotReceivedAtMs ?? performance.now(),
  });
  useEffect(() => {
    clockRef.current = {
      snapshot,
      receivedAtMs: snapshotReceivedAtMs ?? performance.now(),
    };
  }, [snapshot, snapshotReceivedAtMs]);
  const takeClockSec = useCallback(() => {
    const { snapshot: latest, receivedAtMs } = clockRef.current;
    return recordingClockMs(latest, performance.now() - receivedAtMs) / 1000;
  }, []);
  const participantId = normalizedLocalId ?? knownLocalId ?? "local";
  const askedForSec = useCallback(
    (takeIndex: number, startSec: number, lengthSec: number) => {
      const { takes = [] } = clockRef.current.snapshot;
      const take = takes.find((row) => row.take_index === takeIndex);
      return take
        ? askedForMs(take, participantId, startSec * 1000, lengthSec * 1000) /
            1000
        : lengthSec;
    },
    [participantId],
  );
  const localVideoConsented = canRecordLocalRoomVideo(
    snapshot,
    normalizedLocalId,
  );
  const cameraActiveInRoom =
    cameraGranted && effectiveVideoMode === "camera_on";
  const sendTrack =
    localVideoConsented && cameraActiveInRoom && sendCaps
      ? (cameraStream?.getVideoTracks()[0] ?? null)
      : null;
  const remotePeerCount = snapshot.participants.filter(
    ({ participant_id, connected, removed }) =>
      participant_id !== normalizedLocalId && connected && !removed,
  ).length;
  const localParticipant = snapshot.participants.find(
    (person) => person.participant_id === normalizedLocalId,
  );
  const liveCallMetrics = deriveLiveCallMetrics({
    iceDiagnostics,
    liveMedia,
    remotePeerCount,
    sendingAudio:
      localParticipant !== undefined &&
      localParticipant.role !== "producer" &&
      !localParticipant.muted,
    videoSendBitrateBps: sendTrack && sendCaps ? sendCaps.maxBitrateBps : 0,
  });
  const keeper = useVideoKeeperCapture({
    enabled: true,
    keepSegmentRecords,
    sessionId: snapshot.session_id,
    participantId,
    cameraId: cameraSelectedDeviceId || "default-camera",
    takeIndex: snapshot.take_index,
    cameraGranted: preflightCameraGranted,
    deviceFormFactor: viewerWidth === "phone" ? "phone" : "desktop",
    audioUploadActive,
    online,
    adapter: preflightAdapter,
    writer: videoWriter,
    opfsRoot,
    storageBackend,
    uploader,
    roomStopped: snapshot.state === "stopped",
    pacerOptions: PACER_OPTIONS,
    liveCallMetrics,
    mediaStream: cameraStream,
    captureFactories,
    takeClockSec,
    askedForSec,
  });

  useVideoReport(snapshot, normalizedLocalId, keeper.send, uploader);

  const sendSummary = videoSendSummary(
    keeper.send,
    keeper.pacerSnapshot?.videoPausedReason ?? null,
  );
  const [offered, setOffered] = useState(false);
  const offers = sendSummary.unsentCount > 0 || sendSummary.unplacedCount > 0;
  if (offers && !offered) setOffered(true);
  const sendReportRef = useRef({ summary: sendSummary, onSendSummary });
  const {
    phase,
    reason,
    sentBytes,
    totalBytes,
    percent,
    unsentCount,
    unplacedCount,
    pageOnly,
    onDevice,
    inProject,
    deviceCopy,
    freedForRoom,
    freedLost,
  } = sendSummary;
  useLayoutEffect(() => {
    sendReportRef.current = { summary: sendSummary, onSendSummary };
  });
  useLayoutEffect(() => {
    sendReportRef.current.onSendSummary?.(sendReportRef.current.summary);
  }, [
    phase,
    reason,
    sentBytes,
    totalBytes,
    percent,
    unsentCount,
    unplacedCount,
    pageOnly,
    onDevice,
    inProject,
    deviceCopy,
    freedForRoom,
    freedLost,
  ]);
  useLayoutEffect(
    () => () => {
      const { summary, onSendSummary: report } = sendReportRef.current;
      report?.(parkedVideoSend(summary));
    },
    [],
  );

  const mountedRef = useRef(true);
  const adapterRef = useRef(preflightAdapter);
  const keeperActionsRef = useRef({
    runPreflight: keeper.runPreflight,
    startRecording: keeper.startRecording,
    stopRecording: keeper.stopRecording,
  });
  const desiredTakeRef = useRef<{
    takeKey: string;
    stream: MediaStream;
  } | null>(null);
  const activeTakeRef = useRef<{
    takeKey: string;
    stream: MediaStream;
  } | null>(null);
  const captureLifecycleRef = useRef<Promise<void>>(Promise.resolve());

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      desiredTakeRef.current = null;
    };
  }, []);

  useEffect(() => {
    adapterRef.current = preflightAdapter;
    keeperActionsRef.current = {
      runPreflight: keeper.runPreflight,
      startRecording: keeper.startRecording,
      stopRecording: keeper.stopRecording,
    };
  }, [
    preflightAdapter,
    keeper.runPreflight,
    keeper.startRecording,
    keeper.stopRecording,
  ]);

  // The host's video goes to the server, which keeps room on the disk itself.
  const reservesAudio =
    videoWriter === undefined &&
    localVideoConsented &&
    effectiveVideoMode === "camera_on" &&
    cameraStream !== null;
  const takeOpen = liveTakeOpen(snapshot.state);
  useAudioReserve(reservesAudio, takeOpen ? snapshot.take_index : null);
  const reservesInTake = reservesAudio && takeOpen;

  useEffect(() => {
    void keeperActionsRef.current.runPreflight();
  }, [
    preflightCameraGranted,
    reservesAudio,
    reservesInTake,
    snapshot.session_id,
    snapshot.take_index,
  ]);

  const recordingActive =
    snapshot.state === "recording" &&
    localVideoConsented &&
    cameraActiveInRoom &&
    !holdRecording &&
    cameraStream !== null;
  // Not for someone who then chose to go on without it.
  const cameraLost =
    cameraStatus === "lost" && effectiveVideoMode !== "audio_only";
  const cameraFaulty = (keeper.error ?? lifecycleError) !== null;
  const { status: kept, stepDown } = keeper;
  const videoLoad = kept?.takeIndex === snapshot.take_index ? kept.load : null;
  const overloaded = videoLoad?.rung === "audio-only" ? videoLoad.reason : null;
  useEffect(
    () =>
      onCameraChange?.({
        on: cameraGranted,
        lost: cameraLost,
        faulty: cameraFaulty,
        overloaded,
      }),
    [onCameraChange, cameraGranted, cameraLost, cameraFaulty, overloaded],
  );
  const takeKey = `${snapshot.session_id}:${String(snapshot.take_index)}`;

  // Live room video (VID-16): offer the camera to peers only while it is on in
  // the room, consented, and admitted by the paced plan. Audio stays first.
  useEffect(() => {
    // The mesh skips an offer with the same track and caps, so a re-render
    // never blinks the camera; only unmount below withdraws it.
    setLocalLiveVideo(
      sendTrack && sendCaps ? { track: sendTrack, caps: sendCaps } : null,
    );
  }, [sendTrack, sendCaps]);
  useEffect(() => () => setLocalLiveVideo(null), []);

  const cameraTrack = cameraStream?.getVideoTracks()[0] ?? null;
  const someoneElse = remotePeerCount > 0;
  const live = useVideoPressure({
    takeKey,
    camera:
      recordingActive && kept?.phase === "recording" && !kept.videoStopped
        ? cameraTrack
        : null,
    sendsLive: sendTrack !== null && someoneElse,
    load: videoLoad,
    smallest:
      cameraTrack !== null &&
      kept?.tier != null &&
      kept.rung !== null &&
      lowerRung(kept.tier, kept.rung, pictureLines(cameraTrack)) ===
        "audio-only",
    stepDown,
    partsFor: pressureParts,
  });
  const livePressure = takeOpen ? live.level : "nominal";
  const loadLines = [
    ...(videoLoad && !overloaded && takeOpen ? [videoLoadLine(videoLoad)] : []),
    ...(livePressure === "critical" ? [livePictureOffLine(live.reason)] : []),
  ];

  useEffect(() => {
    const nextTarget =
      recordingActive && cameraStream !== null
        ? { takeKey, stream: cameraStream }
        : null;
    desiredTakeRef.current = nextTarget;

    captureLifecycleRef.current = captureLifecycleRef.current
      .then(async () => {
        const current = activeTakeRef.current;
        const sameTarget =
          current !== null &&
          nextTarget !== null &&
          current.takeKey === nextTarget.takeKey &&
          current.stream === nextTarget.stream;
        if (sameTarget) return;

        if (current !== null) {
          activeTakeRef.current = null;
          await keeperActionsRef.current.stopRecording();
        }
        if (nextTarget !== null && mountedRef.current) {
          const desired = desiredTakeRef.current;
          if (
            desired?.takeKey !== nextTarget.takeKey ||
            desired?.stream !== nextTarget.stream
          ) {
            return;
          }
          setLifecycleError(null);
          const started = await keeperActionsRef.current.startRecording(
            () => desiredTakeRef.current === nextTarget,
          );
          if (started !== null) {
            activeTakeRef.current = nextTarget;
          }
        }
      })
      .catch((err: unknown) => {
        if (mountedRef.current) {
          setLifecycleError(err instanceof Error ? err.message : String(err));
        }
      });
  }, [recordingActive, takeKey, cameraStream]);

  const handleRequestCamera = useCallback(() => {
    void requestCamera(preferredDeviceId || undefined);
  }, [requestCamera, preferredDeviceId]);

  const handleSelectDevice = useCallback(
    (nextDeviceId: string) => {
      setPreferredDeviceId(nextDeviceId);
      if (cameraStream !== null) {
        void requestCamera(nextDeviceId);
      }
    },
    [cameraStream, requestCamera],
  );

  const handleRequestPersist = useCallback(() => {
    if (persisting) return;
    const activeAdapter = adapterRef.current ?? defaultBrowserVideoAdapter();
    if (!activeAdapter.persistStorage) return;
    setPersisting(true);
    setLifecycleError(null);
    void activeAdapter
      .persistStorage()
      .then((granted) => {
        if (!mountedRef.current) return;
        setPersistedOverride(granted);
        return keeperActionsRef.current.runPreflight();
      })
      .catch((err: unknown) => {
        if (mountedRef.current) {
          setLifecycleError(err instanceof Error ? err.message : String(err));
        }
      })
      .finally(() => {
        if (mountedRef.current) {
          setPersisting(false);
        }
      });
  }, [persisting]);

  const effectivePreflight: VideoPreflightReport | null =
    keeper.preflight && persistedOverride !== null
      ? {
          ...keeper.preflight,
          storage: {
            ...keeper.preflight.storage,
            persisted: persistedOverride,
          },
        }
      : keeper.preflight;

  const cameraPermissionState: "granted" | "denied" | "prompt" =
    cameraStatus === "granted"
      ? "granted"
      : cameraStatus === "denied" || cameraStatus === "lost"
        ? "denied"
        : "prompt";

  const participantOverrides =
    normalizedLocalId && cameraActiveInRoom
      ? { [normalizedLocalId]: { cameraEnabled: true } }
      : undefined;

  return (
    <RecordLiveVideoPanel
      headingLevel={headingLevel}
      onEffectiveModeChange={setEffectiveVideoMode}
      onLocalSendCaps={setSendCaps}
      slot={slot}
      recordingNote={recordingNote?.({
        cameraOn: cameraActiveInRoom,
        load: loadLines,
        preflight: keeper.preflight,
      })}
      {...mapRoomToLiveVideo({
        videoEnabled: effectiveVideoEnabled,
        roomCapabilityVideo,
        snapshot,
        localParticipantId,
        online,
        prefersReducedMotion: prefersReducedMotionNow(),
        viewerWidth,
        people,
        cameraPermissionState,
        participantOverrides,
        liveMedia,
        pressureLevel: livePressure,
      })}
      localCamera={{
        status: cameraStatus,
        copy: cameraCopy,
        promptSlow: cameraPromptSlow,
        stream: cameraStream,
        devices: cameraDevices,
        selectedDeviceId: cameraSelectedDeviceId || preferredDeviceId,
        onRequestCamera: handleRequestCamera,
        onStopCamera: stopCamera,
        onSelectDevice: handleSelectDevice,
      }}
      browserKeeper={{
        preflight: effectivePreflight,
        preflighting: keeper.preflighting,
        tier: keeper.tier,
        badge: keeper.badge,
        status: keeper.status,
        // Why it ended stays until the next take. The host has the Alert slot for it.
        loadLines:
          videoLoad && overloaded
            ? [videoLoadLine(videoLoad), ...loadLines]
            : loadLines,
        storageMode: keeper.storageMode,
        pacerSnapshot: keeper.pacerSnapshot,
        sendSummary,
        quietSend,
        audioUploadActive: keeper.audioUploadActive,
        error: keeper.error ?? lifecycleError,
        onRequestPersist: handleRequestPersist,
        onRetryUploads: keeper.retryFailedUploads,
        persisting,
        videoCopies:
          offered && !takeOpen ? (
            <VideoCopies
              key={snapshot.session_id}
              place="room"
              load={keeper.copies.load}
              version={keeper.copies.version}
              startOpen={
                phase === "held" ||
                phase === "stopped" ||
                sendSummary.unplacedCount > 0
              }
            />
          ) : undefined,
      }}
    />
  );
}

/**
 * Shared `PODCAST_VIDEO` + room `video` capability gate (`VID-16` Slice 2)
 * for both Guest/Producer (`GuestRoomApp`) and Host (`RecordStage`) Record
 * rooms. Renders `null` with zero DOM nodes, storage reads, or network calls
 * when either gate is off.
 */
export function RecordRoomLiveVideo(props: RecordRoomLiveVideoProps) {
  const modelsVideo = useModels().video;
  const { effectiveVideoEnabled, roomCapabilityVideo } =
    resolveLiveVideoRoomGate({
      videoEnabled: props.videoEnabled,
      bootstrapVideoEnabled: props.bootstrapVideoEnabled,
      modelsVideo,
      bootstrapCapabilities: props.bootstrapCapabilities,
      snapshot: props.snapshot,
    });
  if (!props.snapshot || !effectiveVideoEnabled || !roomCapabilityVideo) {
    return null;
  }

  return (
    <RecordRoomLiveVideoActive
      {...props}
      snapshot={props.snapshot}
      effectiveVideoEnabled={effectiveVideoEnabled}
      roomCapabilityVideo={roomCapabilityVideo}
    />
  );
}
