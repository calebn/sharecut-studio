import { type CSSProperties, type ReactNode, useMemo } from "react";
import type { AutoReframeResponse } from "../api";
import {
  type PhoneVideoControlsModel,
  usePhoneVideoControls,
} from "../hooks/usePhoneVideoControls";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import {
  ASPECT_RATIOS,
  type PhoneMonitorSize,
  type PhoneSheetDetent,
} from "../video/compositorLayout";
import { type SlotBadge, slotBadgeAt } from "../video/monitorSlotMedia";
import type {
  CompactReframeAction,
  CompactReframeButton,
  PanDirection,
} from "../video/phoneEditControls";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import { programShown } from "../video/videoProgramViewModel";
import {
  deriveSourceAspect,
  framingToNormalizedBox,
  type NormalizedFrameBox,
} from "../video/videoReframeMath";
import { PhoneFramedCamera, PhoneProgramTiles } from "./PhoneProgramTiles";
import { PhoneShowTiles } from "./PhoneShowTiles";
import { PictureSyncControls } from "./PictureSyncControls";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

const SECTION_LABEL = "Phone video controls";

const MONITOR_SIZE_OPTIONS: readonly {
  readonly id: PhoneMonitorSize;
  readonly label: string;
}[] = [
  { id: "off", label: "Off" },
  { id: "mini", label: "Mini" },
  { id: "full", label: "Full" },
];

const DETENT_OPTIONS: readonly {
  readonly id: PhoneSheetDetent;
  readonly label: string;
}[] = [
  { id: "collapsed", label: "Collapsed" },
  { id: "half", label: "Half" },
  { id: "expanded", label: "Expanded" },
];

function tierLabel(tier: SlotBadge): string {
  if (tier === "proxy_360p") return "360p mobile";
  if (tier === "full_res_still") return "Full-res still";
  if (tier === "sprite_scrub") return "Sprite scrub";
  if (tier === "offline_slate") return "Offline slate";
  if (tier === "no_picture") return "No picture here";
  if (tier === "no_video") return "No video yet";
  return "No camera slate";
}

function actionForReframeButton(
  btn: CompactReframeButton,
): CompactReframeAction {
  if (btn.kind === "aspect") {
    return {
      type: "set_aspect",
      aspectRatio: btn.label as "16:9" | "9:16" | "1:1",
    };
  }
  if (btn.id === "zoom_in") return { type: "zoom_in" };
  if (btn.id === "zoom_out") return { type: "zoom_out" };
  if (btn.id === "auto_frame") return { type: "auto_frame_face" };
  if (btn.id === "reset") return { type: "reset" };
  const dir = btn.id.replace(/^pan_/, "") as PanDirection;
  return { type: "nudge_pan", direction: dir };
}

function buttonDisabledReason(
  btn: CompactReframeButton,
  busy: boolean,
  hasSyncedCamera: boolean,
  hasCamera: boolean,
): string | undefined {
  if (busy) return BUSY_REASON;
  if (!hasCamera) return "The show has no camera here.";
  if (!hasSyncedCamera) return "Wait for camera sync to finish.";
  if (btn.disabled) return "Already at framing limit.";
  return undefined;
}

function phoneCropBoxStyle(box: NormalizedFrameBox): CSSProperties {
  return {
    "--phone-crop-left": `${(box.x * 100).toFixed(2)}%`,
    "--phone-crop-top": `${(box.y * 100).toFixed(2)}%`,
    "--phone-crop-width": `${(box.w * 100).toFixed(2)}%`,
    "--phone-crop-height": `${(box.h * 100).toFixed(2)}%`,
  } as CSSProperties;
}

function autoReframeSummary(result: AutoReframeResponse): string {
  if (result.source === "fallback") {
    return "Auto-framed (center fallback)";
  }
  return `Auto-framed (face detection · ${String(result.face_frames)}/${String(result.sampled_frames)} frames)`;
}

function PhoneVideoControlsView({
  projectPath,
  model,
}: {
  readonly projectPath: string;
  readonly model: PhoneVideoControlsModel;
}) {
  const switchesProgram = useDawStore(
    (s) => s.programSession !== null && programShown(s.project?.video),
  );
  const activeCameraLabel = model.activeCamera
    ? model.activeCamera.label.trim() || model.activeCamera.camera_id
    : "None";
  const hasSyncedActiveCamera =
    model.activeCamera !== null &&
    model.activeCamera.media.some((media) => media.synced);
  const effectiveMonitorSize = model.angleSheet.sheet.monitor.effectiveSize;
  const sourceAspect = deriveSourceAspect(model.activeCamera);
  const cropBox = useMemo(
    () =>
      framingToNormalizedBox(
        {
          cx: model.reframeState.focalX,
          cy: model.reframeState.focalY,
          zoom: model.reframeState.zoom,
        },
        {
          targetAspect: model.reframeState.aspectRatio,
          sourceAspect,
        },
      ),
    [
      model.reframeState.aspectRatio,
      model.reframeState.focalX,
      model.reframeState.focalY,
      model.reframeState.zoom,
      sourceAspect,
    ],
  );
  const previewOn = effectiveMonitorSize !== "off";
  const previewEntry = previewOn ? model.activeEntry : null;
  const emptyBadge =
    previewOn && model.followsShow ? "no_picture" : model.tierDecision.tier;
  // Renders again only when the badge changes, not on each tick.
  const badge = useDaw(() =>
    previewEntry ? slotBadgeAt(previewEntry, pictureSec()) : emptyBadge,
  );

  return (
    <section
      className="phone-video-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="phone-video-header">
        <div className="phone-video-row">
          <h3 className="phone-video-title">{SECTION_LABEL}</h3>
          <Pill tone="ok">{tierLabel(badge)}</Pill>
        </div>
        <Button
          disabledReason={
            model.busy || model.loading ? "Refreshing cameras." : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh cameras
        </Button>
      </div>

      <div className="phone-video-section" aria-label="Phone monitor layout">
        <div className="phone-video-row">
          <SegmentedControl label="Phone monitor size" role="radiogroup">
            {MONITOR_SIZE_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={model.monitorSize === option.id}
                pressed={model.monitorSize === option.id}
                onClick={() => model.setMonitorSize(option.id)}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <SegmentedControl label="Angle sheet height" role="radiogroup">
            {DETENT_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                quiet
                role="radio"
                aria-checked={model.sheetDetent === option.id}
                pressed={model.sheetDetent === option.id}
                onClick={() => model.setSheetDetent(option.id)}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
        </div>
        <p className="phone-video-meta">
          {`Monitor: ${effectiveMonitorSize} · Script floor: ${model.angleSheet.sheet.visibleScriptLines} lines${model.angleSheet.sheet.clamped ? " (clamped)" : ""}`}
        </p>
        {previewOn && (model.showFrame || model.activeCamera) ? (
          <div
            className="phone-video-preview"
            data-size={effectiveMonitorSize}
            data-aspect={model.reframeState.aspectRatio}
            role="region"
            aria-label="Phone video preview"
          >
            <div
              className="phone-video-preview-stage"
              style={
                {
                  "--phone-source-aspect": String(
                    model.showFrame
                      ? ASPECT_RATIOS[model.reframeState.aspectRatio].aspect
                      : sourceAspect,
                  ),
                } as CSSProperties
              }
            >
              {model.showFrame ? (
                <PhoneShowTiles
                  projectPath={projectPath}
                  frame={model.showFrame}
                  aspect={model.reframeState.aspectRatio}
                  loadingCameraIds={model.loadingCameraIds}
                  prepare={model.prepare}
                  reloadEpoch={model.reloadEpoch}
                />
              ) : (
                <>
                  <VideoMonitorSlotMedia
                    entry={previewEntry ?? undefined}
                    fit="contain"
                    reloadEpoch={model.reloadEpoch}
                  />
                  <div
                    className="phone-video-crop-box"
                    data-auto-framed={
                      model.reframeState.autoFramed ? "true" : undefined
                    }
                    aria-hidden="true"
                    style={phoneCropBoxStyle(cropBox)}
                  />
                </>
              )}
            </div>
            <div className="phone-video-preview-overlay">
              <Pill tone="neutral">
                {model.activeCamera ? activeCameraLabel : "No camera"}
              </Pill>
              {model.manifestLoading ? (
                <span className="phone-video-meta">Loading preview…</span>
              ) : model.activeCamera && model.activeManifest === null ? (
                <span className="phone-video-meta">Preview unavailable</span>
              ) : null}
            </div>
          </div>
        ) : null}
        <VideoPrepareStatus model={model.prepare} />
      </div>

      <div className="phone-video-section" aria-label="Camera angle sheet">
        <h4 className="phone-video-section-title">Camera angles</h4>
        {switchesProgram ? (
          <PhoneProgramTiles onSwitch={model.followShow} />
        ) : (
          <div className="phone-video-angles-grid">
            {model.angleSheet.tiles.map((tile) => (
              <ToggleButton
                key={tile.tileId}
                className="phone-video-angle-tile"
                aria-label={tile.ariaLabel}
                pressed={tile.active}
                disabledReason={
                  model.busy
                    ? BUSY_REASON
                    : tile.disabled
                      ? "Camera media is still syncing."
                      : undefined
                }
                onClick={() => model.selectCamera(tile.cameraId)}
              >
                {tile.label}
              </ToggleButton>
            ))}
          </div>
        )}
      </div>

      <div
        className="phone-video-section"
        aria-label="Compact reframe controls"
      >
        <h4 className="phone-video-section-title">Compact reframe</h4>
        {switchesProgram ? <PhoneFramedCamera model={model} /> : null}
        <div className="phone-video-row">
          {model.reframeButtons.map((btn) => {
            const disabledReason = buttonDisabledReason(
              btn,
              model.busy,
              hasSyncedActiveCamera,
              model.activeCamera !== null,
            );
            const isToggle = btn.kind === "aspect" || btn.kind === "auto_frame";
            return isToggle ? (
              <ToggleButton
                key={btn.id}
                className="phone-video-twin-btn"
                aria-label={btn.ariaLabel}
                pressed={btn.active}
                disabledReason={disabledReason}
                onClick={() =>
                  void model.stepReframe(actionForReframeButton(btn))
                }
              >
                {btn.label}
              </ToggleButton>
            ) : (
              <Button
                key={btn.id}
                className="phone-video-twin-btn"
                aria-label={btn.ariaLabel}
                disabledReason={disabledReason}
                onClick={() =>
                  void model.stepReframe(actionForReframeButton(btn))
                }
              >
                {btn.label}
              </Button>
            );
          })}
        </div>
        <div className="phone-video-row">
          <p className="phone-video-meta" role="status">
            {`Camera: ${activeCameraLabel} · Aspect: ${model.reframeState.aspectRatio} · Center (${model.reframeState.focalX.toFixed(2)}, ${model.reframeState.focalY.toFixed(2)}) · Zoom ${model.reframeState.zoom.toFixed(2)}x${model.lastAutoReframe ? ` · ${autoReframeSummary(model.lastAutoReframe)}` : ""}`}
          </p>
          {model.lastAutoReframe?.split_recommended ? (
            <Pill tone="warning">Split recommended</Pill>
          ) : null}
        </div>
        {model.shotHasOwnCrop ? (
          <p className="phone-video-meta">
            This shot has its own crop. These buttons change the camera's crop
            for other shots.
          </p>
        ) : null}
      </div>

      {/* Phone browsers seldom tell how late their headphones play. */}
      {previewOn ? <PictureSyncControls /> : null}

      <InlineError message={model.error} />
    </section>
  );
}

function PhoneVideoControlsHost({
  projectPath,
  emptyFallback,
}: {
  readonly projectPath: string;
  readonly emptyFallback?: ReactNode;
}) {
  const isPlaying = useDaw(pictureRuns);
  const model = usePhoneVideoControls({
    enabled: true,
    projectPath,
    mode: isPlaying ? "playing" : "paused",
  });
  if (!model.visible) {
    if (model.error) {
      return (
        <section className="phone-video-panel" aria-label={SECTION_LABEL}>
          <InlineError message={model.error} />
          <div className="phone-video-row">
            <Button
              disabledReason={model.loading ? "Refreshing cameras." : undefined}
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
        <section className="phone-video-panel" aria-label={SECTION_LABEL}>
          <p className="phone-video-meta" role="status">
            Checking cameras…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }
  return <PhoneVideoControlsView projectPath={projectPath} model={model} />;
}

/**
 * Host-only Phone Edit Video Controls: renders nothing when video is disabled,
 * for guests, on Home, or when `visible === false`.
 */
export function PhoneVideoControls({
  emptyFallback,
}: {
  readonly emptyFallback?: ReactNode;
} = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <PhoneVideoControlsHost
      projectPath={hostPath}
      emptyFallback={emptyFallback}
    />
  ) : null;
}
