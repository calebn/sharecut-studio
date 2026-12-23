import { type ReactNode, useCallback, useMemo, useState } from "react";
import { seekTransport } from "../commands/seek";
import {
  type CameraMonitorState,
  useVideoMonitor,
  type VideoMonitorModel,
} from "../hooks/useVideoMonitor";
import { useVideoMonitorOverlays } from "../hooks/useVideoMonitorOverlays";
import { withSessionTokenQuery } from "../sessionAuth";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  type PillTone,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import type { AspectRatio, FitMode } from "../video/compositorLayout";
import { useFullHdPreviews } from "../video/fullHdPreviewPref";
import type { MonitorLayout } from "../video/monitorHelpers";
import {
  EMPTY_MONITOR_OVERLAY_BUNDLE,
  type MonitorOverlayPreviewBundle,
} from "../video/monitorOverlays";
import {
  buildMonitorAssetUrl,
  resolveSlotSurfaceAt,
  type SlotBadge,
  slotBadgeAt,
  slotFileTime,
} from "../video/monitorSlotMedia";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import { gridLabel, gridsFor } from "../video/programGrids";
import { MonitorStage } from "./MonitorStage";
import { PictureSyncControls } from "./PictureSyncControls";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { ConnectedVideoFilmstripBar } from "./VideoFilmstripBar";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

const SECTION_LABEL = "Video monitor";
const REFRESH_BUSY_REASON = "Refreshing cameras.";
const ASPECT_OPTIONS: readonly AspectRatio[] = ["16:9", "9:16", "1:1", "4:5"];

function layoutOptions({
  cameras,
  offersProgram,
}: VideoMonitorModel): readonly {
  readonly id: MonitorLayout;
  readonly label: string;
}[] {
  return [
    ...(offersProgram ? [{ id: "program", label: "Program" } as const] : []),
    { id: "single", label: "Single" },
    ...(cameras.length > 1
      ? [
          ...gridsFor(cameras.length).map((id) => ({
            id,
            label: id === "split_2up" ? "Split" : gridLabel(id),
          })),
          { id: "pip", label: "PiP" } as const,
        ]
      : []),
  ];
}

const BADGE_META: Record<
  SlotBadge,
  { readonly label: string; readonly tone: PillTone }
> = {
  full_res_still: { label: "Still frame", tone: "ok" },
  sprite_scrub: { label: "Scrub sprites", tone: "neutral" },
  proxy_360p: { label: "360p proxy", tone: "neutral" },
  proxy_540p: { label: "540p proxy", tone: "ok" },
  proxy_1080p_local: { label: "1080p local", tone: "ok" },
  no_camera_slate: { label: "No camera", tone: "warning" },
  offline_slate: { label: "Offline", tone: "warning" },
  no_video: { label: "No video yet", tone: "neutral" },
  no_picture: { label: "No picture here", tone: "neutral" },
};

function createSpriteUrlResolver(
  quickFp: string | null,
): (safeAssetKey: string) => string | null {
  return (safeAssetKey: string): string | null => {
    const assetUrl = buildMonitorAssetUrl(quickFp, safeAssetKey);
    return assetUrl ? withSessionTokenQuery(assetUrl) : null;
  };
}

function slotAsset(entry: CameraMonitorState, showSec: number): string | null {
  const surface = resolveSlotSurfaceAt(entry, showSec);
  if (surface.kind === "none") return null;
  return surface.kind === "still"
    ? `${surface.assetKey} (${Math.round(surface.ptsMs)} ms)`
    : surface.assetKey;
}

type LiveSlotProps = {
  readonly entry: CameraMonitorState;
  readonly readTargetSec: () => number;
};

function SlotBadgePill({ entry, readTargetSec }: LiveSlotProps) {
  const { tone, label } =
    BADGE_META[useDaw(() => slotBadgeAt(entry, readTargetSec()))];
  return <Pill tone={tone}>{label}</Pill>;
}

function SlotAsset({ entry, readTargetSec }: LiveSlotProps) {
  const asset = useDaw(() => slotAsset(entry, readTargetSec()));
  return asset ? (
    <span className="video-monitor-asset-key">{asset}</span>
  ) : null;
}

function CaptureFrameButton({
  model,
  entry,
}: {
  readonly model: VideoMonitorModel;
  readonly entry: CameraMonitorState | undefined;
}) {
  const hasPicture = useDaw(
    () => slotFileTime(entry, model.readTargetSec()) !== null,
  );
  const noPicture =
    entry?.timeline === null
      ? model.error
        ? "Refresh the cameras first."
        : "Still reading where the show uses this camera."
      : "The show has no picture from this camera here.";
  return (
    <Button
      disabledReason={
        model.busy
          ? BUSY_REASON
          : !entry?.quickFp
            ? "Select a camera with video media first."
            : hasPicture
              ? undefined
              : noPicture
      }
      aria-busy={model.busy || undefined}
      onClick={() => void model.captureStill()}
    >
      {model.busy ? "Capturing frame…" : "Capture frame"}
    </Button>
  );
}

/** The name and badges over one camera on screen. */
function CameraSlotLabels({
  model,
  entry,
  fit,
}: {
  readonly model: VideoMonitorModel;
  readonly entry: CameraMonitorState;
  readonly fit: FitMode;
}) {
  const { camera_id: cameraId, label } = entry.camera;
  const name = label.trim() || cameraId;
  return (
    <>
      <div className="video-monitor-slot-top">
        {model.layout === "program" ? (
          // A button here would drop the keyboard focus at the next cut.
          <span>{name}</span>
        ) : (
          <ToggleButton
            className="video-monitor-cam-select"
            quiet
            pressed={cameraId === model.selectedCameraId}
            onClick={() => model.setSelectedCameraId(cameraId)}
          >
            {name}
          </ToggleButton>
        )}
        <SlotBadgePill entry={entry} readTargetSec={model.readTargetSec} />
      </div>
      <div className="video-monitor-slot-meta">
        <span>{fit}</span>
        <SlotAsset entry={entry} readTargetSec={model.readTargetSec} />
      </div>
    </>
  );
}

export function VideoMonitorPanel({
  model,
  emptyFallback,
  onSeek,
  getPlayheadSec,
  onOpenReframe,
  overlayBundle = EMPTY_MONITOR_OVERLAY_BUNDLE,
  projectPath,
  captions = false,
  playheadSec,
}: {
  readonly model: VideoMonitorModel;
  readonly emptyFallback?: ReactNode;
  readonly onSeek?: (sec: number) => void;
  readonly getPlayheadSec?: () => number;
  readonly onOpenReframe?: (cameraId: string, shotId?: string) => void;
  readonly overlayBundle?: MonitorOverlayPreviewBundle;
  readonly projectPath: string;
  /** The show's captions are on. */
  readonly captions?: boolean;
  readonly playheadSec?: number;
}) {
  const [showOverlays, setShowOverlays] = useState(true);
  const hasOverlays = overlayBundle.overlays.length > 0;
  const selectedEntry =
    (model.selectedCameraId
      ? model.cameras.find(
          (entry) => entry.camera.camera_id === model.selectedCameraId,
        )
      : undefined) ?? model.cameras[0];
  const selectedQuickFp = selectedEntry?.quickFp ?? null;
  const resolveSpriteUrl = useMemo(
    () => createSpriteUrlResolver(selectedQuickFp),
    [selectedQuickFp],
  );
  if (!model.visible) {
    if (model.error) {
      return (
        <section
          className="video-monitor"
          aria-label={SECTION_LABEL}
          aria-busy={model.busy || model.loading || undefined}
        >
          <InlineError message={model.error} />
          <div className="video-monitor-actions">
            <Button
              disabledReason={model.loading ? REFRESH_BUSY_REASON : undefined}
              aria-busy={model.loading || undefined}
              onClick={() => void model.refresh()}
            >
              Retry
            </Button>
          </div>
        </section>
      );
    }
    if (model.loading && emptyFallback) {
      return (
        <section
          className="video-monitor"
          aria-label={SECTION_LABEL}
          aria-busy={model.busy || model.loading || undefined}
        >
          <p className="video-monitor-meta" role="status">
            Checking cameras…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }

  const layouts = layoutOptions(model);

  return (
    <section
      className="video-monitor"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="video-monitor-header">
        <h3 className="video-monitor-title">{SECTION_LABEL}</h3>
        <div className="video-monitor-toolbar">
          <SegmentedControl label="Monitor aspect ratio">
            {ASPECT_OPTIONS.map((ratio) => (
              <ToggleButton
                key={ratio}
                quiet
                pressed={model.aspectRatio === ratio}
                onClick={() => model.setAspectRatio(ratio)}
              >
                {ratio}
              </ToggleButton>
            ))}
          </SegmentedControl>
          {model.cameras.length > 1 ? (
            <SegmentedControl label="Camera angle">
              {model.cameras.map((entry) => (
                <ToggleButton
                  key={entry.camera.camera_id}
                  quiet
                  pressed={model.selectedCameraId === entry.camera.camera_id}
                  onClick={() =>
                    model.setSelectedCameraId(entry.camera.camera_id)
                  }
                >
                  {entry.camera.label.trim() || entry.camera.camera_id}
                </ToggleButton>
              ))}
            </SegmentedControl>
          ) : null}
          {layouts.length > 1 ? (
            <SegmentedControl label="Monitor layout">
              {layouts.map((option) => (
                <ToggleButton
                  key={option.id}
                  quiet
                  pressed={model.layout === option.id}
                  onClick={() => model.setLayout(option.id)}
                >
                  {option.label}
                </ToggleButton>
              ))}
            </SegmentedControl>
          ) : null}
          {hasOverlays || captions ? (
            <ToggleButton
              quiet
              pressed={showOverlays}
              onClick={() => setShowOverlays((prev) => !prev)}
            >
              Overlays
            </ToggleButton>
          ) : null}
          <Button
            disabledReason={
              model.busy
                ? BUSY_REASON
                : model.loading
                  ? REFRESH_BUSY_REASON
                  : undefined
            }
            aria-busy={model.loading || undefined}
            onClick={() => void model.refresh()}
          >
            Refresh
          </Button>
          {onOpenReframe ? (
            <Button
              disabledReason={
                !selectedEntry ? "Select a camera first." : undefined
              }
              onClick={() => {
                if (selectedEntry) {
                  onOpenReframe(
                    selectedEntry.camera.camera_id,
                    model.leadCropShotId ?? undefined,
                  );
                }
              }}
            >
              Reframe
            </Button>
          ) : null}
        </div>
      </div>

      <MonitorStage
        model={model}
        overlays={hasOverlays && showOverlays ? overlayBundle : null}
        projectPath={projectPath}
        captions={captions && showOverlays}
        playheadSec={playheadSec}
      >
        {(entry, slot) => (
          <CameraSlotLabels model={model} entry={entry} fit={slot.fit} />
        )}
      </MonitorStage>

      {selectedEntry && selectedEntry.timeline !== null ? (
        <ConnectedVideoFilmstripBar
          cameraId={selectedEntry.camera.camera_id}
          cameraLabel={
            selectedEntry.camera.label.trim() || selectedEntry.camera.camera_id
          }
          manifest={selectedEntry.manifest}
          explicitPlayheadSec={playheadSec}
          getInitialSec={getPlayheadSec}
          resolveSpriteUrl={resolveSpriteUrl}
          timeline={selectedEntry.timeline}
          onSeek={
            onSeek ??
            ((sec: number) => {
              void seekTransport(sec, null);
            })
          }
        />
      ) : null}

      <VideoPrepareStatus model={model.prepare} />

      <div className="video-monitor-footer">
        <PictureSyncControls />

        <div className="video-monitor-actions">
          <CaptureFrameButton model={model} entry={selectedEntry} />
        </div>
      </div>

      <InlineError message={model.error} />
    </section>
  );
}

export type VideoMonitorProps = {
  readonly emptyFallback?: ReactNode;
  readonly initialCameraId?: string | null;
  /** Open on that camera alone where the monitor would play the show. */
  readonly startOnCamera?: boolean;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onOpenReframe?: (cameraId: string, shotId?: string) => void;
};

function VideoMonitorHost({
  projectPath,
  emptyFallback,
  initialCameraId,
  startOnCamera,
  onSelectCamera,
  onOpenReframe,
}: VideoMonitorProps & { readonly projectPath: string }) {
  const isPlaying = useDaw(pictureRuns);
  const project = useDaw((s) => s.project);
  const readPlayheadSec = useCallback(
    () => useDawStore.getState().playheadSec,
    [],
  );
  const model = useVideoMonitor({
    enabled: true,
    projectPath,
    getPlayheadSec: pictureSec,
    mode: isPlaying ? "playing" : "paused",
    hostLocal1080pOptIn: useFullHdPreviews(),
    initialCameraId,
    startOnCamera,
    onSelectCamera,
  });
  const overlayBundle = useVideoMonitorOverlays({
    enabled: model.visible,
    projectPath,
    project,
    reloadEpoch: model.reloadEpoch,
  });
  const handleSeek = useCallback((sec: number) => {
    void seekTransport(sec, null);
  }, []);
  return (
    <VideoMonitorPanel
      model={model}
      emptyFallback={emptyFallback}
      onSeek={handleSeek}
      getPlayheadSec={readPlayheadSec}
      onOpenReframe={onOpenReframe}
      overlayBundle={overlayBundle}
      projectPath={projectPath}
      captions={project?.video?.captions.enabled}
    />
  );
}

/**
 * Host-only desktop video monitor: renders nothing when video is disabled,
 * for guests, on Home, or on audio-only episodes.
 */
export function VideoMonitor(props: VideoMonitorProps) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoMonitorHost projectPath={hostPath} {...props} />
  ) : null;
}
