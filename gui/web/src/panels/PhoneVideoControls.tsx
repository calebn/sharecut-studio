import { type ReactNode } from "react";
import {
  type PhoneVideoControlsModel,
  usePhoneVideoControls,
} from "../hooks/usePhoneVideoControls";
import { useModels } from "../models";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import type {
  PhoneMonitorSize,
  PhoneSheetDetent,
} from "../video/compositorLayout";
import type { VideoFrameSourceTier } from "../video/frameSourceTiers";
import type {
  CompactReframeAction,
  CompactReframeButton,
  PanDirection,
} from "../video/phoneEditControls";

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

function tierLabel(tier: VideoFrameSourceTier): string {
  if (tier === "proxy_360p") return "360p mobile";
  if (tier === "full_res_still") return "Full-res still";
  if (tier === "sprite_scrub") return "Sprite scrub";
  if (tier === "offline_slate") return "Offline slate";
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
): string | undefined {
  if (busy) return BUSY_REASON;
  if (!hasSyncedCamera) return "Wait for camera sync to finish.";
  if (btn.disabled) return "Already at framing limit.";
  return undefined;
}

export function PhoneVideoControlsView({
  model,
}: {
  readonly model: PhoneVideoControlsModel;
}) {
  const activeCameraLabel = model.activeCamera
    ? model.activeCamera.label.trim() || model.activeCamera.camera_id
    : "None";
  const hasSyncedActiveCamera =
    model.activeCamera !== null &&
    model.activeCamera.media.some((media) => media.synced);

  return (
    <section
      className="phone-video-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="phone-video-header">
        <div className="phone-video-row">
          <h3 className="phone-video-title">{SECTION_LABEL}</h3>
          <Pill tone="ok">{tierLabel(model.tierDecision.tier)}</Pill>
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
          {`Monitor: ${model.angleSheet.sheet.monitor.effectiveSize} · Script floor: ${model.angleSheet.sheet.visibleScriptLines} lines${model.angleSheet.sheet.clamped ? " (clamped)" : ""}`}
        </p>
      </div>

      <div className="phone-video-section" aria-label="Camera angle sheet">
        <h4 className="phone-video-section-title">Angles and layout</h4>
        <div className="phone-video-angles-grid">
          {model.angleSheet.tiles.map((tile) => {
            if (tile.kind === "camera" && tile.cameraId !== null) {
              const targetCameraId = tile.cameraId;
              return (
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
                  onClick={() => model.selectCamera(targetCameraId)}
                >
                  {tile.label}
                </ToggleButton>
              );
            }
            if (tile.kind === "layout" && tile.layout !== null) {
              const targetLayout = tile.layout;
              return (
                <ToggleButton
                  key={tile.tileId}
                  className="phone-video-angle-tile"
                  aria-label={tile.ariaLabel}
                  pressed={model.activeLayout === targetLayout}
                  disabledReason={model.busy ? BUSY_REASON : undefined}
                  onClick={() => model.selectLayout(targetLayout)}
                >
                  {tile.label}
                </ToggleButton>
              );
            }
            return null;
          })}
        </div>
      </div>

      <div
        className="phone-video-section"
        aria-label="Compact reframe controls"
      >
        <h4 className="phone-video-section-title">Compact reframe</h4>
        <div className="phone-video-row">
          {model.reframeButtons.map((btn) => {
            const disabledReason = buttonDisabledReason(
              btn,
              model.busy,
              hasSyncedActiveCamera,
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
        <p className="phone-video-meta" role="status">
          {`Camera: ${activeCameraLabel} · Layout: ${model.activeLayout} · Aspect: ${model.reframeState.aspectRatio} · Center (${model.reframeState.focalX.toFixed(2)}, ${model.reframeState.focalY.toFixed(2)}) · Zoom ${model.reframeState.zoom.toFixed(2)}x${model.lastReframe ? ` · Saved (${model.lastReframe.target_id})` : ""}`}
        </p>
      </div>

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
  const model = usePhoneVideoControls({
    enabled: true,
    projectPath,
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
          <p className="phone-video-meta">Checking cameras…</p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }
  return <PhoneVideoControlsView model={model} />;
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
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const hasProject = useDaw((s) => s.project !== null);
  const projectPath = useDaw((s) => s.projectPath);
  const cleanPath = projectPath.trim();
  const hostActive =
    video &&
    guestMode === null &&
    hasProject &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:");
  return hostActive ? (
    <PhoneVideoControlsHost
      projectPath={cleanPath}
      emptyFallback={emptyFallback}
    />
  ) : null;
}
