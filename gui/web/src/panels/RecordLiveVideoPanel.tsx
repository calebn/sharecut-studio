import { useEffect, useId, useRef, useState } from "react";
import {
  type CameraDeviceOption,
  type CameraPermissionStatus,
  type LiveVideoSendCaps,
  type LocalLiveVideoMode,
  liveVideoTileColumns,
  localLiveVideoSendCaps,
  type ParticipantAdmissionReason,
  type RecordLiveVideoModel,
  type UseRecordLiveVideoOptions,
  type UseVideoKeeperCaptureResult,
  useRecordLiveVideo,
  useRemoteLiveVideo,
  useSfuVideoWants,
  type VideoKeeperStatus,
  type VideoKeeperStorageMode,
  type VideoPreflightReport,
  type VideoSegmentUploadStats,
} from "../record";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import type { PillTone } from "../ui/pillClassName";
import { readHandheld } from "../utils/handheldScreen";
import { RecordLiveTileVideo } from "./RecordLiveTileVideo";

export type RecordLiveCameraViewProps = {
  readonly status: CameraPermissionStatus;
  readonly copy: string | null;
  readonly promptSlow?: boolean;
  readonly stream: MediaStream | null;
  readonly devices: readonly CameraDeviceOption[];
  readonly selectedDeviceId: string;
  readonly onRequestCamera: () => void;
  readonly onStopCamera: () => void;
  readonly onSelectDevice?: (deviceId: string) => void;
};

export type RecordLiveKeeperViewProps = {
  readonly preflight: VideoPreflightReport | null;
  readonly preflighting?: boolean;
  readonly tier: "K1" | "K2" | "K3" | "K4" | null;
  readonly badge: "Reduced recovery" | null;
  readonly status: VideoKeeperStatus | null;
  readonly storageMode?: VideoKeeperStorageMode;
  readonly pacerSnapshot: UseVideoKeeperCaptureResult["pacerSnapshot"];
  readonly uploadStats?: VideoSegmentUploadStats;
  readonly audioUploadActive: boolean;
  readonly error: string | null;
  readonly onRequestPersist?: () => void;
  readonly onRetryUploads?: () => void;
  readonly persisting?: boolean;
};

const SECTION_LABEL = "Live room video";

const MODE_OPTIONS: readonly {
  readonly id: LocalLiveVideoMode;
  readonly label: string;
}[] = [
  { id: "camera_on", label: "Camera on" },
  { id: "audio_only", label: "Audio only" },
];

function admissionReasonLabel(
  reason: Exclude<ParticipantAdmissionReason, "ok">,
): string {
  switch (reason) {
    case "participant_cap_reached":
      return "Room video limit";
    case "video_consent_required":
      return "Needs video consent";
    case "camera_disabled":
      return "Camera off";
    case "insufficient_uplink_budget":
      return "Bandwidth saved for audio";
    case "pressure_audio_fallback":
      return "System load";
    case "offline":
      return "Connection lost";
    case "capability_disabled":
      return "Video disabled";
  }
}

function formatByteCount(bytes: number): string {
  if (bytes >= 1_048_576) {
    return `${(bytes / 1_048_576).toFixed(1)} MiB`;
  }
  if (bytes >= 1024) {
    return `${Math.round(bytes / 1024)} KiB`;
  }
  return `${String(bytes)} B`;
}

function roomStatusTone(model: RecordLiveVideoModel): PillTone {
  if (model.roomPlan?.liveVideoEnabled) return "ok";
  return "warning";
}

function roomStatusLabel(model: RecordLiveVideoModel): string {
  if (!model.roomPlan?.liveVideoEnabled) return "Audio only";
  return `${String(model.roomPlan.height)}p${String(model.roomPlan.fps)}`;
}

function keeperTierLabel(
  tier: RecordLiveKeeperViewProps["tier"],
  badge: RecordLiveKeeperViewProps["badge"],
): { readonly tone: PillTone; readonly text: string } | null {
  if (badge === "Reduced recovery" || tier === "K3") {
    return { tone: "warning", text: "Reduced recovery" };
  }
  if (tier === "K2") {
    return { tone: "ok", text: "K2 · Full recovery" };
  }
  if (tier === "K1") {
    return { tone: "ok", text: "K1 · Native capture" };
  }
  if (tier === "K4") {
    return { tone: "warning", text: "Audio only fallback" };
  }
  return null;
}

function isCameraFailureStatus(status: CameraPermissionStatus): boolean {
  return (
    status === "denied" ||
    status === "unavailable" ||
    status === "error" ||
    status === "lost"
  );
}

function resolveEffectiveLocalMode(
  model: RecordLiveVideoModel,
): LocalLiveVideoMode {
  return model.audioOnlyLocked ? "audio_only" : model.localMode;
}

export function RecordLiveVideoBody({
  model,
  headingLevel = 3,
  localCamera = null,
  browserKeeper = null,
  remoteVideo,
  localParticipantId,
  mediaServer = false,
}: {
  readonly model: RecordLiveVideoModel;
  readonly headingLevel?: 2 | 3;
  readonly localCamera?: RecordLiveCameraViewProps | null;
  readonly browserKeeper?: RecordLiveKeeperViewProps | null;
  /** Peers' live cameras by participant id. */
  readonly remoteVideo?: ReadonlyMap<string, MediaStream>;
  readonly localParticipantId?: string;
  /** The room's live media goes through the host's media server. */
  readonly mediaServer?: boolean;
}) {
  const { roomPlan, tilePlan, preflight, preflightWarnings, backlog } = model;
  // A phone, held either way: it decodes and downloads fewer cameras.
  const [phone] = useState(readHandheld);
  const remoteCameraTiles = (tilePlan?.videoTiles ?? [])
    .filter((tile) => tile.id !== localParticipantId)
    .map((tile) => ({ id: tile.id, speaking: tile.staticSpeakingBorder }));
  const { shown: shownCameras, gridRef: cameraGridRef } = useSfuVideoWants({
    enabled: mediaServer,
    phone,
    tiles: remoteCameraTiles,
  });
  // A phone past its camera limit shows the others by name until they speak.
  const shownVideoTiles = (tilePlan?.videoTiles ?? []).filter(
    (tile) =>
      shownCameras === null ||
      tile.id === localParticipantId ||
      shownCameras.has(tile.id),
  );
  const waitingVideoTiles = (tilePlan?.videoTiles ?? []).filter(
    (tile) => !shownVideoTiles.includes(tile),
  );
  const cameraSelectId = useId();
  const previewVideoRef = useRef<HTMLVideoElement | null>(null);
  const effectiveMode = resolveEffectiveLocalMode(model);
  const cameraStream = localCamera?.stream ?? null;
  const showPreview = Boolean(cameraStream) && effectiveMode !== "audio_only";

  useEffect(() => {
    const el = previewVideoRef.current;
    if (!el) return;
    el.srcObject = cameraStream;
    return () => {
      el.srcObject = null;
    };
  }, [cameraStream, showPreview]);

  const reservedKbps = roomPlan
    ? Math.round(roomPlan.reservedAudioAndKeeperBps / 1000)
    : 0;
  const lockedReason = model.audioOnlyLocked
    ? "Host enforced audio-priority mode."
    : undefined;
  const keeperPill = browserKeeper
    ? keeperTierLabel(browserKeeper.tier, browserKeeper.badge)
    : null;
  const selectableCameraDevices = localCamera
    ? localCamera.devices.filter((device) => device.deviceId.length > 0)
    : [];
  const isStoragePersisted = Boolean(
    browserKeeper?.status?.storagePersisted === true ||
      browserKeeper?.preflight?.storage.persisted === true,
  );
  const queuedVideoUploads = browserKeeper?.pacerSnapshot
    ? browserKeeper.pacerSnapshot.queued.video +
      browserKeeper.pacerSnapshot.active.video +
      browserKeeper.pacerSnapshot.waitingRetry.video
    : 0;
  const uploadStats = browserKeeper?.uploadStats;
  const hasUploadActivity = Boolean(
    uploadStats &&
      (uploadStats.uploadedCount > 0 ||
        uploadStats.failedCount > 0 ||
        queuedVideoUploads > 0),
  );
  const memoryHeld = browserKeeper?.storageMode === "memory";
  const savedLabel = memoryHeld ? "not saved to device" : "saved";
  const backlogTitle = memoryHeld
    ? "Held on this page only"
    : "Saved on this device";
  const uploadSummaryParts: string[] = [];
  if (hasUploadActivity && uploadStats) {
    if (uploadStats.uploadedCount > 0 || queuedVideoUploads > 0) {
      uploadSummaryParts.push(`${String(uploadStats.uploadedCount)} uploaded`);
    }
    if (queuedVideoUploads > 0) {
      uploadSummaryParts.push(`${String(queuedVideoUploads)} queued`);
    }
    if (uploadStats.failedCount > 0) {
      uploadSummaryParts.push(`${String(uploadStats.failedCount)} failed`);
    }
  }
  const hasKeeperSection = Boolean(
    browserKeeper &&
      (browserKeeper.preflight ||
        browserKeeper.tier ||
        browserKeeper.status ||
        browserKeeper.error ||
        browserKeeper.preflighting ||
        hasUploadActivity),
  );

  return (
    <section className="record-live-video-panel" aria-label={SECTION_LABEL}>
      <div className="record-live-video-header">
        <div className="record-live-video-row">
          {headingLevel === 2 ? (
            <h2 className="record-live-video-title">{SECTION_LABEL}</h2>
          ) : (
            <h3 className="record-live-video-title">{SECTION_LABEL}</h3>
          )}
          <Pill tone={roomStatusTone(model)}>{roomStatusLabel(model)}</Pill>
          {roomPlan ? (
            <Pill tone="neutral">{`${String(reservedKbps)} kbps audio reserved`}</Pill>
          ) : null}
        </div>
        <SegmentedControl label="Room camera mode" role="radiogroup">
          {MODE_OPTIONS.map((option) => (
            <ToggleButton
              key={option.id}
              quiet
              role="radio"
              aria-checked={model.localMode === option.id}
              pressed={model.localMode === option.id}
              disabledReason={lockedReason}
              onClick={() => model.setLocalMode(option.id)}
            >
              {option.label}
            </ToggleButton>
          ))}
        </SegmentedControl>
      </div>

      {preflightWarnings.length > 0 ? (
        <div role="status" aria-label="Guest video preflight notices">
          <ul className="record-live-video-warnings">
            {preflightWarnings.map((warning) => (
              <li key={warning.code} className="record-live-video-warning">
                {warning.message}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {preflight ? (
        <p className="record-live-video-meta">
          {`Preflight ${preflight.tier} · recommended ${preflight.recommendedRung} · audio reserve protected`}
        </p>
      ) : null}

      {localCamera ? (
        <div
          className="record-live-video-camera"
          role="region"
          aria-label="Local camera"
        >
          <div className="record-live-video-row">
            {localCamera.stream ? (
              <Button onClick={localCamera.onStopCamera}>
                Turn off camera
              </Button>
            ) : (
              <Button
                variant="primary"
                disabledReason={
                  localCamera.status === "prompting"
                    ? "Waiting for browser camera permission."
                    : lockedReason
                }
                onClick={localCamera.onRequestCamera}
              >
                {localCamera.status === "prompting"
                  ? "Requesting camera…"
                  : "Enable camera"}
              </Button>
            )}
            {localCamera.status === "granted" ? (
              effectiveMode === "audio_only" ? (
                <Pill tone="neutral">Camera paused</Pill>
              ) : (
                <Pill tone="ok">Camera ready</Pill>
              )
            ) : null}
            {selectableCameraDevices.length > 1 ? (
              <div className="record-live-video-row">
                <label
                  htmlFor={cameraSelectId}
                  className="record-live-video-label"
                >
                  Camera
                </label>
                <select
                  id={cameraSelectId}
                  className="record-live-video-select"
                  value={localCamera.selectedDeviceId}
                  onChange={(event) =>
                    localCamera.onSelectDevice?.(event.target.value)
                  }
                >
                  {selectableCameraDevices.map((device) => (
                    <option key={device.deviceId} value={device.deviceId}>
                      {device.label}
                    </option>
                  ))}
                </select>
              </div>
            ) : null}
          </div>

          {showPreview ? (
            <video
              ref={previewVideoRef}
              className="record-live-video-preview"
              playsInline
              autoPlay
              muted
              aria-label="Local camera preview"
            />
          ) : effectiveMode === "audio_only" && localCamera.stream ? (
            <p className="record-live-video-meta" role="status">
              Audio-only mode — camera preview paused.
            </p>
          ) : null}

          <InlineError
            message={
              isCameraFailureStatus(localCamera.status)
                ? localCamera.copy
                : null
            }
            origin="state"
          />
          {!isCameraFailureStatus(localCamera.status) && localCamera.copy ? (
            <p className="record-live-video-meta" role="status">
              {localCamera.promptSlow
                ? "Waiting for system camera confirmation…"
                : localCamera.copy}
            </p>
          ) : null}
        </div>
      ) : null}

      {hasKeeperSection && browserKeeper ? (
        <div
          className="record-live-video-keeper"
          role="region"
          aria-label="Browser video keeper"
        >
          <div className="record-live-video-row">
            {keeperPill ? (
              <Pill tone={keeperPill.tone}>{keeperPill.text}</Pill>
            ) : null}
            {browserKeeper.preflight ? (
              <Pill tone="neutral">
                {browserKeeper.preflight.rungSelection.rung.label}
              </Pill>
            ) : null}
            {browserKeeper.status?.wakeLockHeld ? (
              <Pill tone="ok">Screen awake</Pill>
            ) : null}
            {browserKeeper.audioUploadActive ||
            browserKeeper.pacerSnapshot?.videoPausedReason ===
              "high_priority_active" ? (
              <Pill tone="warning">Audio upload priority</Pill>
            ) : null}
            {isStoragePersisted ? <Pill tone="ok">Storage kept</Pill> : null}
            {browserKeeper.storageMode === "opfs" &&
            browserKeeper.tier !== "K4" ? (
              <Pill tone="ok">Durable backup</Pill>
            ) : null}
            {browserKeeper.onRequestPersist &&
            browserKeeper.preflight &&
            !isStoragePersisted &&
            browserKeeper.tier !== "K4" ? (
              <Button
                disabledReason={
                  browserKeeper.persisting
                    ? "Requesting persistent storage."
                    : undefined
                }
                onClick={browserKeeper.onRequestPersist}
              >
                {browserKeeper.persisting ? "Saving…" : "Keep storage"}
              </Button>
            ) : null}
            {uploadStats &&
            uploadStats.failedCount > 0 &&
            browserKeeper.onRetryUploads ? (
              <Button onClick={browserKeeper.onRetryUploads}>
                Retry video uploads
              </Button>
            ) : null}
          </div>

          {uploadSummaryParts.length > 0 ? (
            <p className="record-live-video-meta" role="status">
              {`Video uploads: ${uploadSummaryParts.join(" · ")}`}
            </p>
          ) : null}

          {browserKeeper.status &&
          !browserKeeper.status.videoStopped &&
          browserKeeper.status.rung !== null &&
          browserKeeper.status.rung !== "audio-only" &&
          (browserKeeper.status.phase === "recording" ||
            browserKeeper.status.totalDurableBytes > 0 ||
            browserKeeper.status.segmentIndex > 0) ? (
            <p className="record-live-video-meta">
              {`${browserKeeper.status.phase === "recording" ? "Capturing" : "Captured"} ${browserKeeper.status.rung} · ${formatByteCount(browserKeeper.status.totalDurableBytes)} ${savedLabel} · ${String(browserKeeper.status.segmentIndex)} sealed`}
            </p>
          ) : browserKeeper.status &&
            browserKeeper.status.videoStopped &&
            (browserKeeper.status.totalDurableBytes > 0 ||
              browserKeeper.status.segmentIndex > 0) ? (
            <p className="record-live-video-meta">
              {`Captured ${formatByteCount(browserKeeper.status.totalDurableBytes)} ${savedLabel} · ${String(browserKeeper.status.segmentIndex)} sealed`}
            </p>
          ) : null}

          {browserKeeper.preflight ? (
            <p className="record-live-video-meta">
              {browserKeeper.preflight.storage.freeBytes === null
                ? "Storage estimate unavailable · audio reserve protected"
                : `${formatByteCount(browserKeeper.preflight.storage.estimatedBytesNeeded)} estimated · ${formatByteCount(browserKeeper.preflight.storage.availableVideoBytes)} video headroom`}
            </p>
          ) : browserKeeper.preflighting ? (
            <p className="record-live-video-meta" role="status">
              Checking device video capacity…
            </p>
          ) : null}

          {browserKeeper.preflight &&
          !browserKeeper.preflight.storage.sufficientForExpectedTake &&
          browserKeeper.tier !== "K4" ? (
            <p className="record-live-video-meta" role="status">
              Device storage is tight for a full-length video take; audio
              recording stays protected.
            </p>
          ) : null}

          {browserKeeper.preflight?.capabilities.tier === "K4" &&
          browserKeeper.preflight.capabilities.k4Message &&
          !(
            browserKeeper.preflight.capabilities.k4Reason === "camera_denied" &&
            localCamera !== null
          ) ? (
            <p className="record-live-video-meta">
              {browserKeeper.preflight.capabilities.k4Message}
            </p>
          ) : null}

          {browserKeeper.status && browserKeeper.status.notices.length > 0 ? (
            <ul className="record-live-video-warnings">
              {browserKeeper.status.notices.map((notice, index) => (
                <li
                  key={`${notice.code}-${String(index)}`}
                  className="record-live-video-warning"
                >
                  {notice.message}
                </li>
              ))}
            </ul>
          ) : null}

          <InlineError
            message={
              browserKeeper.error ?? uploadStats?.lastUploadError ?? null
            }
            origin="state"
          />
        </div>
      ) : null}

      {tilePlan ? (
        <div
          ref={cameraGridRef}
          className="record-live-video-grid"
          data-columns={liveVideoTileColumns(shownVideoTiles.length, false)}
          role="region"
          aria-label="Room participant tiles"
        >
          {shownVideoTiles.map((tile) => {
            const peerStream =
              tile.id === localParticipantId
                ? undefined
                : remoteVideo?.get(tile.id);
            return (
              <article
                key={tile.id}
                className={[
                  "record-live-tile",
                  tile.staticSpeakingBorder ? "record-live-tile--speaking" : "",
                  tile.autoplayPulse ? "record-live-tile--pulse" : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
              >
                {peerStream ? (
                  <RecordLiveTileVideo
                    stream={peerStream}
                    name={tile.displayName}
                  />
                ) : null}
                <p className="record-live-tile-name">{tile.displayName}</p>
                <div className="record-live-video-row">
                  <Pill tone="ok">{tile.aspectRatio}</Pill>
                  {tile.staticSpeakingBorder ? (
                    <Pill tone="neutral">Speaking</Pill>
                  ) : null}
                </div>
              </article>
            );
          })}
          {waitingVideoTiles.map((tile) => (
            <article
              key={tile.id}
              className={[
                "record-live-tile",
                "record-live-tile--audio",
                tile.staticSpeakingBorder ? "record-live-tile--speaking" : "",
              ]
                .filter(Boolean)
                .join(" ")}
            >
              <p className="record-live-tile-name">{tile.displayName}</p>
              <Pill tone="neutral">Shown when they speak</Pill>
            </article>
          ))}
          {tilePlan.audioTiles.map((tile) => (
            <article
              key={tile.id}
              className={[
                "record-live-tile",
                "record-live-tile--audio",
                tile.staticSpeakingBorder ? "record-live-tile--speaking" : "",
              ]
                .filter(Boolean)
                .join(" ")}
            >
              <p className="record-live-tile-name">{tile.displayName}</p>
              <Pill tone="warning">{admissionReasonLabel(tile.reason)}</Pill>
            </article>
          ))}
        </div>
      ) : null}

      {backlog ? (
        <div
          className="record-live-video-backlog"
          role="region"
          aria-label={backlogTitle}
        >
          <p className="record-live-video-title">{backlogTitle}</p>
          <p className="record-live-video-meta">
            {`${formatByteCount(backlog.deviceResidentBytes)} ${memoryHeld ? "in memory" : "on device"} · ${formatByteCount(backlog.pendingAckBytes)} pending upload · ${String(model.landedSegmentCount)} landed · ${String(model.reclaimableSegmentCount)} reclaimable`}
          </p>
        </div>
      ) : null}

      <InlineError message={model.error} origin="state" />
    </section>
  );
}

export type RecordLiveVideoPanelProps = UseRecordLiveVideoOptions & {
  /** Heading level inside the host (`h3`) or page-level guest room (`h2`). */
  readonly headingLevel?: 2 | 3;
  readonly localCamera?: RecordLiveCameraViewProps | null;
  readonly browserKeeper?: RecordLiveKeeperViewProps | null;
  readonly onEffectiveModeChange?: (mode: LocalLiveVideoMode) => void;
  /** What the local camera may send to each peer now (`null`: nothing). */
  readonly onLocalSendCaps?: (caps: LiveVideoSendCaps | null) => void;
};

/**
 * `PODCAST_VIDEO`-gated Record Room Live Video panel (`VID-16` Slice 1):
 * renders `null` when video is disabled or the room lacks the `video`
 * capability, keeping audio-only recording rooms completely unchanged.
 */
export function RecordLiveVideoPanel({
  headingLevel = 3,
  localCamera = null,
  browserKeeper = null,
  onEffectiveModeChange,
  onLocalSendCaps,
  ...options
}: RecordLiveVideoPanelProps) {
  const model = useRecordLiveVideo(options);
  const remoteVideo = useRemoteLiveVideo();
  const effectiveMode = resolveEffectiveLocalMode(model);
  useEffect(() => {
    if (model.visible) {
      onEffectiveModeChange?.(effectiveMode);
    }
  }, [effectiveMode, model.visible, onEffectiveModeChange]);
  const sendCaps = localLiveVideoSendCaps(
    model.roomPlan,
    options.localParticipantId,
  );
  const sendBps = sendCaps?.maxBitrateBps ?? 0;
  const sendFps = sendCaps?.maxFramerate ?? 0;
  const sendHeight = sendCaps?.maxHeight ?? 0;
  useEffect(() => {
    onLocalSendCaps?.(
      sendBps > 0
        ? {
            maxBitrateBps: sendBps,
            maxFramerate: sendFps,
            maxHeight: sendHeight,
          }
        : null,
    );
  }, [onLocalSendCaps, sendBps, sendFps, sendHeight]);
  if (!model.visible) {
    return null;
  }
  return (
    <RecordLiveVideoBody
      model={model}
      headingLevel={headingLevel}
      localCamera={localCamera}
      browserKeeper={browserKeeper}
      remoteVideo={remoteVideo}
      localParticipantId={options.localParticipantId}
      mediaServer={options.topology === "sfu"}
    />
  );
}
