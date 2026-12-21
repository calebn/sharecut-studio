import {
  type CSSProperties,
  type ReactNode,
  useCallback,
  useMemo,
  useState,
} from "react";
import type { VideoProxyBuildResponse } from "../api";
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
  CompositorLayoutKind,
  CompositorSlotPlan,
} from "../video/compositorLayout";
import type { VideoFrameSourceTier } from "../video/frameSourceTiers";
import {
  EMPTY_MONITOR_OVERLAY_BUNDLE,
  type MonitorOverlayPreviewBundle,
} from "../video/monitorOverlays";
import {
  buildMonitorAssetUrl,
  manifestTierSegments,
} from "../video/monitorSlotMedia";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { ConnectedVideoFilmstripBar } from "./VideoFilmstripBar";
import { ConnectedVideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";

const SECTION_LABEL = "Video monitor";
const PROXY_BUSY_REASON = "Building video proxies…";
const REFRESH_BUSY_REASON = "Refreshing cameras.";
const ASPECT_OPTIONS: readonly AspectRatio[] = ["16:9", "9:16", "1:1", "4:5"];
const LAYOUT_OPTIONS: readonly {
  readonly id: CompositorLayoutKind;
  readonly label: string;
}[] = [
  { id: "single", label: "Single" },
  { id: "split_2up", label: "Split" },
  { id: "grid_3up", label: "3-up" },
  { id: "grid_4up", label: "4-up" },
  { id: "pip", label: "PiP" },
];

const TIER_META: Record<
  VideoFrameSourceTier,
  { readonly label: string; readonly tone: PillTone }
> = {
  full_res_still: { label: "Still frame", tone: "ok" },
  sprite_scrub: { label: "Scrub sprites", tone: "neutral" },
  proxy_360p: { label: "360p proxy", tone: "neutral" },
  proxy_540p: { label: "540p proxy", tone: "ok" },
  proxy_1080p_local: { label: "1080p local", tone: "ok" },
  no_camera_slate: { label: "No camera", tone: "warning" },
  offline_slate: { label: "Offline", tone: "warning" },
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

function pluralWord(count: number, singular: string, plural: string): string {
  return count === 1 ? singular : plural;
}

function proxyBuildSummary(result: VideoProxyBuildResponse): string {
  let segments = 0;
  let sprites = 0;
  for (const outcome of result.outcomes) {
    if (outcome.status !== "built" && outcome.status !== "cached") continue;
    if (outcome.kind === "sprite_sheet") {
      sprites += 1;
    } else {
      segments += 1;
    }
  }
  const hasReady = segments > 0 || sprites > 0;
  const counts = `${segments} ${pluralWord(segments, "segment", "segments")}, ${sprites} ${pluralWord(sprites, "sprite", "sprites")}`;
  let lead: string;
  if (result.cancelled) {
    lead = `Proxy build cancelled: ${result.built} built, ${result.cached} cached (${counts})`;
  } else if (
    !hasReady &&
    result.built === 0 &&
    result.cached === 0 &&
    result.failed > 0
  ) {
    lead = `Couldn't build proxies (${result.failed} ${pluralWord(result.failed, "item", "items")} failed)`;
  } else if (result.failed > 0) {
    lead = `Proxies updated: ${result.built} built, ${result.cached} cached (${counts}), ${result.failed} failed`;
  } else if (result.built === 0 && result.cached === 0 && !hasReady) {
    lead = "Proxies up to date (0 segments, 0 sprites)";
  } else {
    lead = `Proxies ready: ${result.built} built, ${result.cached} cached (${counts})`;
  }
  const tail = result.redirected_for_cloud_sync
    ? ". Stored in local cache away from cloud sync."
    : ".";
  return `${lead}${tail}`;
}

function activeAssetSummary(
  entry: CameraMonitorState,
  targetVideoSec: number,
): string | null {
  if (entry.still) {
    return `${entry.still.asset_key} (${Math.round(entry.still.pts_ms)} ms)`;
  }
  const tier = entry.tierDecision.tier;
  const manifest = entry.manifest;
  if (!manifest) return null;
  if (
    tier === "proxy_540p" ||
    tier === "proxy_360p" ||
    tier === "proxy_1080p_local"
  ) {
    const segs = manifestTierSegments(manifest, tier);
    const match =
      segs.find(
        (s) => s.start_sec <= targetVideoSec && targetVideoSec <= s.end_sec,
      ) ?? segs[0];
    return match ? match.asset_key : null;
  }
  if (tier === "sprite_scrub") {
    return manifest.sprites[0]?.asset_key ?? null;
  }
  return manifest.stills[0]?.asset_key ?? null;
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
  readonly onOpenReframe?: (cameraId: string) => void;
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

  const cameraMap = new Map<string, CameraMonitorState>(
    model.cameras.map((entry) => [entry.camera.camera_id, entry]),
  );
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
          {model.cameras.length > 1 ? (
            <SegmentedControl label="Monitor layout">
              {LAYOUT_OPTIONS.map((option) => (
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
                : model.buildingProxies
                  ? PROXY_BUSY_REASON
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
                  onOpenReframe(selectedEntry.camera.camera_id);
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
          data-layout={model.layout}
          role="region"
          aria-label="Compositor viewport"
        >
          {model.framePlan.slots.map((slot) => {
            const entry = slot.cameraId
              ? cameraMap.get(slot.cameraId)
              : undefined;
            const isSelected =
              slot.cameraId !== null &&
              slot.cameraId === model.selectedCameraId;

            if (slot.kind === "slate") {
              const slateLabel = SLATE_LABELS[slot.slate] ?? "No camera";
              return (
                <div
                  key={`slate-${slot.slotIndex}`}
                  className="video-monitor-slot"
                  data-slot-kind="slate"
                  data-slate={slot.slate}
                  style={slotStyle(slot, model.framePlan)}
                >
                  <div className="video-monitor-slot-top">
                    <span>
                      {entry
                        ? entry.camera.label.trim() || entry.camera.camera_id
                        : slateLabel}
                    </span>
                    <Pill tone="warning">{slateLabel}</Pill>
                  </div>
                </div>
              );
            }

            const tier = entry?.tierDecision.tier ?? "no_camera_slate";
            const tierMeta = TIER_META[tier];
            const asset = entry
              ? activeAssetSummary(entry, model.targetVideoSec)
              : null;

            return (
              <div
                key={`slot-${slot.slotIndex}`}
                className="video-monitor-slot"
                data-slot-kind="camera"
                data-tier={tier}
                data-selected={isSelected ? "true" : undefined}
                style={slotStyle(slot, model.framePlan)}
              >
                <VideoMonitorSlotMedia
                  entry={entry}
                  fallbackTargetSec={model.targetVideoSec}
                  fit={slot.fit}
                  lipOffsetMs={model.lipOffsetMs}
                  framing={entry?.camera.framing_default ?? null}
                  sourceUv={slot.sourceUv}
                  reloadEpoch={model.reloadEpoch}
                />
                <div className="video-monitor-slot-top">
                  <ToggleButton
                    className="video-monitor-cam-select"
                    quiet
                    pressed={isSelected}
                    onClick={() => model.setSelectedCameraId(slot.cameraId)}
                  >
                    {entry
                      ? entry.camera.label.trim() || slot.cameraId
                      : slot.cameraId}
                  </ToggleButton>
                  <Pill tone={tierMeta.tone}>{tierMeta.label}</Pill>
                </div>
                <div className="video-monitor-slot-meta">
                  <span>{slot.fit}</span>
                  {asset ? (
                    <span className="video-monitor-asset-key">{asset}</span>
                  ) : null}
                </div>
              </div>
            );
          })}
          {hasOverlays && showOverlays ? (
            <ConnectedVideoMonitorOverlayLayers
              bundle={overlayBundle}
              aspectRatio={model.aspectRatio}
              explicitPlayheadSec={playheadSec}
            />
          ) : null}
        </div>
      </div>

      {selectedEntry ? (
        <ConnectedVideoFilmstripBar
          key={selectedEntry.camera.camera_id}
          cameraId={selectedEntry.camera.camera_id}
          cameraLabel={
            selectedEntry.camera.label.trim() || selectedEntry.camera.camera_id
          }
          manifest={selectedEntry.manifest}
          explicitPlayheadSec={playheadSec}
          getInitialSec={getPlayheadSec}
          resolveSpriteUrl={resolveSpriteUrl}
          onSeek={
            onSeek ??
            ((sec: number) => {
              void seekTransport(sec, null);
            })
          }
        />
      ) : null}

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
          <Button
            disabledReason={
              model.buildingProxies
                ? PROXY_BUSY_REASON
                : model.busy
                  ? BUSY_REASON
                  : !selectedEntry?.quickFp
                    ? "Select a camera with video media first."
                    : undefined
            }
            aria-busy={model.buildingProxies || undefined}
            onClick={() => void model.buildProxies()}
          >
            {model.buildingProxies ? "Building proxies…" : "Build proxies"}
          </Button>
          <Button
            disabledReason={
              model.busy
                ? BUSY_REASON
                : model.buildingProxies
                  ? PROXY_BUSY_REASON
                  : !selectedEntry?.quickFp
                    ? "Select a camera with video media first."
                    : undefined
            }
            aria-busy={model.busy || undefined}
            onClick={() =>
              void model.captureStill(selectedEntry?.quickFp ?? undefined)
            }
          >
            {model.busy ? "Capturing frame…" : "Capture frame"}
          </Button>
        </div>
      </div>

      {model.lastProxyBuild && !model.buildingProxies && (
        <p className="video-monitor-proxy-status" role="status">
          {proxyBuildSummary(model.lastProxyBuild)}
        </p>
      )}
      <InlineError message={model.proxyBuildError} />
      <InlineError message={model.error} />
    </section>
  );
}

function VideoMonitorHost({
  projectPath,
  emptyFallback,
  initialCameraId,
  onSelectCamera,
  onOpenReframe,
}: {
  readonly projectPath: string;
  readonly emptyFallback?: ReactNode;
  readonly initialCameraId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onOpenReframe?: (cameraId: string) => void;
}) {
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
export function VideoMonitor({
  emptyFallback,
  initialCameraId,
  onSelectCamera,
  onOpenReframe,
}: {
  readonly emptyFallback?: ReactNode;
  readonly initialCameraId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onOpenReframe?: (cameraId: string) => void;
} = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoMonitorHost
      projectPath={hostPath}
      emptyFallback={emptyFallback}
      initialCameraId={initialCameraId}
      onSelectCamera={onSelectCamera}
      onOpenReframe={onOpenReframe}
    />
  ) : null;
}
