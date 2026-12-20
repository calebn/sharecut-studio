import { useCallback, useEffect, useRef, useState } from "react";
import { useModels } from "../models";
import {
  type CameraPermissionsNavigator,
  cameraGrantFailed,
  defaultBrowserVideoAdapter,
  mapRoomToLiveVideo,
  prefersReducedMotionNow,
  type RecordSnapshot,
  roomHasVideoCapability,
  useCameraPermission,
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
  type VideoPreflightReport,
} from "../record";
import type { ViewerWidth } from "../system/roomViewModel";
import { RecordLiveVideoPanel } from "./RecordLiveVideoPanel";

export type RecordRoomLiveVideoProps = {
  readonly snapshot: RecordSnapshot | null;
  readonly localParticipantId?: string | null;
  readonly online?: boolean;
  readonly viewerWidth?: ViewerWidth;
  readonly people?: readonly {
    readonly id?: string;
    readonly speaking?: boolean;
  }[];
  readonly headingLevel?: 2 | 3;
  readonly videoEnabled?: boolean;
  readonly bootstrapCapabilities?: readonly string[] | null;
  readonly bootstrapVideoEnabled?: boolean;
  readonly cameraNavigator?: CameraPermissionsNavigator;
  readonly preflightAdapter?: VideoPreflightBrowserAdapter;
};

type RecordRoomLiveVideoActiveProps = RecordRoomLiveVideoProps & {
  readonly snapshot: RecordSnapshot;
  readonly effectiveVideoEnabled: boolean;
  readonly roomCapabilityVideo: boolean;
};

function RecordRoomLiveVideoActive({
  snapshot,
  localParticipantId,
  online = true,
  viewerWidth = "desktop",
  people,
  headingLevel = 2,
  effectiveVideoEnabled,
  roomCapabilityVideo,
  cameraNavigator,
  preflightAdapter,
}: RecordRoomLiveVideoActiveProps) {
  const [preferredDeviceId, setPreferredDeviceId] = useState("");
  const [persistedOverride, setPersistedOverride] = useState<boolean | null>(
    null,
  );
  const [persisting, setPersisting] = useState(false);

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

  const cameraGranted = cameraStatus === "granted";
  const preflightCameraGranted =
    !cameraGrantFailed(cameraStatus) && cameraStatus !== "lost";
  const keeper = useVideoKeeperCapture({
    enabled: true,
    cameraId: cameraSelectedDeviceId || "default-camera",
    takeIndex: snapshot.take_index,
    cameraGranted: preflightCameraGranted,
    online,
    adapter: preflightAdapter,
  });

  const mountedRef = useRef(true);
  const adapterRef = useRef(preflightAdapter);
  const keeperActionsRef = useRef({
    runPreflight: keeper.runPreflight,
    startRecording: keeper.startRecording,
    stopRecording: keeper.stopRecording,
  });
  const activeTakeKeyRef = useRef<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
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

  useEffect(() => {
    void keeperActionsRef.current.runPreflight();
  }, [preflightCameraGranted, snapshot.session_id, snapshot.take_index]);

  const recordingActive = snapshot.state === "recording" && cameraGranted;
  const takeKey = `${snapshot.session_id}:${String(snapshot.take_index)}`;

  useEffect(() => {
    if (recordingActive) {
      if (activeTakeKeyRef.current !== takeKey) {
        activeTakeKeyRef.current = takeKey;
        void keeperActionsRef.current.startRecording();
      }
      return;
    }
    if (activeTakeKeyRef.current !== null) {
      activeTakeKeyRef.current = null;
      void keeperActionsRef.current.stopRecording();
    }
  }, [recordingActive, takeKey]);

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
    void activeAdapter
      .persistStorage()
      .then((granted) => {
        if (!mountedRef.current) return;
        setPersistedOverride(granted);
        return keeperActionsRef.current.runPreflight();
      })
      .catch(() => undefined)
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

  const normalizedLocalId = localParticipantId?.trim() || undefined;
  const participantOverrides =
    normalizedLocalId && cameraGranted
      ? { [normalizedLocalId]: { cameraEnabled: true } }
      : undefined;

  return (
    <RecordLiveVideoPanel
      headingLevel={headingLevel}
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
        pacerSnapshot: keeper.pacerSnapshot,
        audioUploadActive: keeper.audioUploadActive,
        error: keeper.error,
        onRequestPersist: handleRequestPersist,
        persisting,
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
  const effectiveVideoEnabled =
    props.videoEnabled ?? props.bootstrapVideoEnabled ?? modelsVideo;
  const roomCapabilityVideo = roomHasVideoCapability(
    props.bootstrapCapabilities ?? props.snapshot?.capabilities,
    props.snapshot?.video_enabled,
  );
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
