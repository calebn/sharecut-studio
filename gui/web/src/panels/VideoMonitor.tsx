import {
  type CSSProperties,
  type ReactNode,
  useCallback,
  useMemo,
  useState,
} from "react";
import { seekTransport } from "../commands/seek";
import {
  type CameraMonitorState,
  MAX_MONITOR_LIP_OFFSET_MS,
  MIN_MONITOR_LIP_OFFSET_MS,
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
import type {
  AspectRatio,
  CompositorFramePlan,
  CompositorSlotPlan,
} from "../video/compositorLayout";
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
import { gridLabel, gridsFor } from "../video/programGrids";
import { savedCameraFraming } from "../video/videoReframeMath";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { ConnectedVideoFilmstripBar } from "./VideoFilmstripBar";
import { ConnectedVideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";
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

const SLATE_LABELS: Record<string, string> = {
  no_camera: "No camera assigned",
  offline: "Camera offline",
  preparing_video: "Preparing video",
  hole_hatch: "No signal in gap",
};

function createSpriteUrlResolver(
  quickFp: string | null,
): (safeAssetKey: string) => string | null {
  return (safeAssetKey: string): string | null => {
    const assetUrl = buildMonitorAssetUrl(quickFp, safeAssetKey);
    return assetUrl ? withSessionTokenQuery(assetUrl) : null;
  };
}

function slotStyle(
  slot: CompositorSlotPlan,
  plan: CompositorFramePlan,
): CSSProperties {
  const w = Math.max(1, plan.canvasWidth);
  const h = Math.max(1, plan.canvasHeight);
  return {
    "--slot-left": `${((slot.slotRect.x / w) * 100).toFixed(4)}%`,
    "--slot-top": `${((slot.slotRect.y / h) * 100).toFixed(4)}%`,
    "--slot-width": `${((slot.slotRect.width / w) * 100).toFixed(4)}%`,
    "--slot-height": `${((slot.slotRect.height / h) * 100).toFixed(4)}%`,
    "--slot-z": String(slot.zIndex),
  } as CSSProperties;
}

function formatLipOffsetMs(offsetMs: number): string {
  if (offsetMs === 0) return "0 ms";
  return offsetMs > 0 ? `+${offsetMs} ms` : `${offsetMs} ms`;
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

function SlateSlot({
  model,
  slot,
}: {
  readonly model: VideoMonitorModel;
  readonly slot: Extract<CompositorSlotPlan, { kind: "slate" }>;
}) {
  const label = SLATE_LABELS[slot.slate] ?? "No camera";
  const camera = model.cameras.find(
    (entry) => entry.camera.camera_id === slot.cameraId,
  )?.camera;
  return (
    <div
      className="video-monitor-slot"
      data-slot-kind="slate"
      data-slate={slot.slate}
      style={slotStyle(slot, model.framePlan)}
    >
      <div className="video-monitor-slot-top">
        <span>{camera ? camera.label.trim() || camera.camera_id : label}</span>
        <Pill tone="warning">{label}</Pill>
      </div>
    </div>
  );
}

/** One camera on screen, or loaded out of sight for the next cut. */
function CameraSlot({
  model,
  entry,
}: {
  readonly model: VideoMonitorModel;
  readonly entry: CameraMonitorState;
}) {
  const { camera_id: cameraId, label } = entry.camera;
  const saved = useDaw((s) => savedCameraFraming(s.project?.video, cameraId));
  const slot = model.framePlan.slots.find(
    (item) => item.kind === "camera" && item.cameraId === cameraId,
  );
  if (!slot && !model.hiddenCameraIds.includes(cameraId)) return null;
  const isSelected = cameraId === model.selectedCameraId;
  const name = label.trim() || cameraId;
  return (
    <div
      className="video-monitor-slot"
      data-slot-kind={slot ? "camera" : "hidden"}
      data-selected={(slot && isSelected) || undefined}
      aria-hidden={!slot || undefined}
      style={slot && slotStyle(slot, model.framePlan)}
    >
      <VideoMonitorSlotMedia
        entry={entry}
        fit={slot?.fit ?? "cover"}
        lipOffsetMs={model.lipOffsetMs}
        framing={(slot?.slotIndex === 0 ? model.leadCrop : null) ?? saved}
        sourceUv={slot?.sourceUv}
        reloadEpoch={model.reloadEpoch}
      />
      {slot ? (
        <>
          <div className="video-monitor-slot-top">
            {model.layout === "program" ? (
              // A button here would drop the keyboard focus at the next cut.
              <span>{name}</span>
            ) : (
              <ToggleButton
                className="video-monitor-cam-select"
                quiet
                pressed={isSelected}
                onClick={() => model.setSelectedCameraId(cameraId)}
              >
                {name}
              </ToggleButton>
            )}
            <SlotBadgePill entry={entry} readTargetSec={model.readTargetSec} />
          </div>
          <div className="video-monitor-slot-meta">
            <span>{slot.fit}</span>
            <SlotAsset entry={entry} readTargetSec={model.readTargetSec} />
          </div>
        </>
      ) : null}
    </div>
  );
}

export function VideoMonitorPanel({
  model,
  emptyFallback,
  onSeek,
  getPlayheadSec,
  onOpenReframe,
  overlayBundle = EMPTY_MONITOR_OVERLAY_BUNDLE,
  playheadSec,
}: {
  readonly model: VideoMonitorModel;
  readonly emptyFallback?: ReactNode;
  readonly onSeek?: (sec: number) => void;
  readonly getPlayheadSec?: () => number;
  readonly onOpenReframe?: (cameraId: string, shotId?: string) => void;
  readonly overlayBundle?: MonitorOverlayPreviewBundle;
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
  const slates = model.framePlan.slots.filter((slot) => slot.kind === "slate");
  const atMinLip = model.lipOffsetMs <= MIN_MONITOR_LIP_OFFSET_MS;
  const atMaxLip = model.lipOffsetMs >= MAX_MONITOR_LIP_OFFSET_MS;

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
          {hasOverlays ? (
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

      <div className="video-monitor-stage-frame">
        <div
          className="video-monitor-stage"
          data-aspect={model.aspectRatio}
          data-layout={model.framePlan.layout}
          role="region"
          aria-label="Compositor viewport"
        >
          {slates.map((slot) => (
            <SlateSlot key={slot.slotIndex} model={model} slot={slot} />
          ))}
          {/* In camera order, so that a cut keeps and never moves a playing video. */}
          {model.cameras.map((entry) => (
            <CameraSlot
              key={entry.camera.camera_id}
              model={model}
              entry={entry}
            />
          ))}
          {hasOverlays && showOverlays ? (
            <ConnectedVideoMonitorOverlayLayers
              bundle={overlayBundle}
              aspectRatio={model.aspectRatio}
              explicitPlayheadSec={playheadSec}
            />
          ) : null}
        </div>
      </div>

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
          offsetSec={model.lipOffsetMs / 1000}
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
        <div
          className="video-monitor-sync-group"
          role="group"
          aria-label="Lip-sync calibration"
        >
          <span className="video-monitor-sync-label">Lip-sync offset</span>
          <Button
            disabledReason={
              atMinLip ? "Reached minimum -150 ms offset." : undefined
            }
            onClick={() => model.nudgeLipOffset(-10)}
          >
            -10 ms
          </Button>
          <Button
            disabledReason={
              atMinLip ? "Reached minimum -150 ms offset." : undefined
            }
            onClick={() => model.nudgeLipOffset(-5)}
          >
            -5 ms
          </Button>
          <output className="video-monitor-sync-readout" aria-live="polite">
            {formatLipOffsetMs(model.lipOffsetMs)}
          </output>
          <Button
            disabledReason={
              atMaxLip ? "Reached maximum +150 ms offset." : undefined
            }
            onClick={() => model.nudgeLipOffset(5)}
          >
            +5 ms
          </Button>
          <Button
            disabledReason={
              atMaxLip ? "Reached maximum +150 ms offset." : undefined
            }
            onClick={() => model.nudgeLipOffset(10)}
          >
            +10 ms
          </Button>
          <Button
            disabledReason={
              model.lipOffsetMs === 0
                ? "Offset is already centered."
                : undefined
            }
            onClick={() => model.resetLipOffset()}
          >
            Reset
          </Button>
        </div>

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
  const isPlaying = useDaw((s) => s.isPlaying);
  const project = useDaw((s) => s.project);
  const readPlayheadSec = useCallback(
    () => useDawStore.getState().playheadSec,
    [],
  );
  const model = useVideoMonitor({
    enabled: true,
    projectPath,
    getPlayheadSec: readPlayheadSec,
    mode: isPlaying ? "playing" : "paused",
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
