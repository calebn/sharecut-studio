import { type CSSProperties, type ReactNode, useMemo, useRef } from "react";
import {
  type PhoneMonitorSize,
  type PhoneVideoControlsModel,
  usePhoneVideoControls,
} from "../hooks/usePhoneVideoControls";
import { useTriggerEffect } from "../hooks/useTriggerEffect";
import { PlayWithoutProgramRow } from "../stage/edit/StudioPlay";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { SheetProps } from "../system/Sheet";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { toastCopy } from "../utils/toastCatalog";
import { cameraName } from "../video/cameraNames";
import { camerasFitting, notInSync } from "../video/cameraSync";
import { ASPECT_RATIOS, type AspectRatio } from "../video/compositorLayout";
import { slotBadgeAt } from "../video/monitorSlotMedia";
import type {
  CompactReframeAction,
  CompactReframeButton,
  PanDirection,
} from "../video/phoneEditControls";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import { openStudioFor } from "../video/programShotActions";
import { SLOT_BADGES } from "../video/slotBadges";
import { programShown } from "../video/videoProgramViewModel";
import {
  deriveSourceAspect,
  framingToNormalizedBox,
  type NormalizedFrameBox,
} from "../video/videoReframeMath";
import { FaceModelNeed } from "./FaceModelNeed";
import {
  PhoneCameraTiles,
  PhoneFramedCamera,
  PhoneProgramTiles,
} from "./PhoneProgramTiles";
import { PhoneShowTiles } from "./PhoneShowTiles";
import { PictureSyncControls } from "./PictureSyncControls";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";
import { VideoPrepareStatus } from "./VideoPrepareStatus";

const SECTION_LABEL = "Phone video controls";
const NO_CAMERA_HERE = "The show has no camera here.";

const MONITOR_SIZE_OPTIONS: readonly {
  readonly id: PhoneMonitorSize;
  readonly label: string;
}[] = [
  { id: "off", label: "Off" },
  { id: "mini", label: "Mini" },
  { id: "full", label: "Full" },
];

function actionForReframeButton(
  btn: CompactReframeButton,
): CompactReframeAction {
  if (btn.id === "zoom_in") return { type: "zoom_in" };
  if (btn.id === "zoom_out") return { type: "zoom_out" };
  if (btn.id === "auto_frame") return { type: "auto_frame_face" };
  if (btn.id === "reset") return { type: "reset" };
  if (btn.id === "whole") return { type: "toggle_whole" };
  const dir = btn.id.replace(/^pan_/, "") as PanDirection;
  return { type: "nudge_pan", direction: dir };
}

function buttonDisabledReason(
  btn: CompactReframeButton,
  busy: boolean,
  outOfSync: string | undefined,
  hasCamera: boolean,
  whole: boolean,
): string | undefined {
  // The shape is only how the show is looked at.
  if (btn.kind === "aspect") return undefined;
  if (busy) return BUSY_REASON;
  if (!hasCamera) return NO_CAMERA_HERE;
  if (outOfSync) return outOfSync;
  if (btn.disabled) {
    if (btn.kind === "reset") return "Nothing to reset.";
    return whole
      ? "All of the picture shows. Turn off Show all of it to crop."
      : "The crop can't go further.";
  }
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
  const activeCameraLabel =
    model.activeCamera && cameraName(model.activeCamera, model.cameras);
  const outOfSync = notInSync(useDaw(camerasFitting), "Workspace");
  const hasSyncedActiveCamera =
    model.activeCamera !== null &&
    model.activeCamera.media.some((media) => media.synced);
  const sourceAspect = deriveSourceAspect(
    model.activeCamera,
    model.activeEntry?.quickFp,
  );
  const cropBox = useMemo(
    () =>
      framingToNormalizedBox(
        {
          cx: model.reframeState.focalX,
          cy: model.reframeState.focalY,
          zoom: model.reframeState.zoom,
          whole: model.reframeState.whole,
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
      model.reframeState.whole,
      sourceAspect,
    ],
  );
  const previewOn = model.monitorSize !== "off";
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
      <div className="phone-video-picture" aria-label="Phone monitor layout">
        {previewOn && (model.showFrame || model.activeCamera) ? (
          <div
            className="phone-video-preview"
            data-size={model.monitorSize}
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
                  cameras={model.cameras}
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
              <Pill tone="neutral">{activeCameraLabel ?? "No camera"}</Pill>
              {model.manifestLoading ? (
                <span className="phone-video-meta">Loading preview…</span>
              ) : model.activeCamera && model.activeManifest === null ? (
                <span className="phone-video-meta">Preview unavailable</span>
              ) : null}
            </div>
          </div>
        ) : null}
        <div className="phone-video-row">
          <PlayWithoutProgramRow />
          <SegmentedControl
            label="Phone monitor size"
            role="radiogroup"
            arrows="focus"
          >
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
        </div>
        <VideoPrepareStatus model={model.prepare} />
      </div>

      <div className="phone-video-section" aria-label="Camera angle sheet">
        <h3 className="phone-video-section-title">Camera angles</h3>
        {switchesProgram ? (
          <PhoneProgramTiles
            projectPath={projectPath}
            cameras={model.cameras}
            onSwitch={model.followShow}
            outOfSync={outOfSync}
          />
        ) : (
          <PhoneCameraTiles
            projectPath={projectPath}
            model={model}
            outOfSync={outOfSync}
          />
        )}
      </div>

      <div className="phone-video-section" aria-label="Reframe controls">
        <h3 className="phone-video-section-title">Reframe</h3>
        {switchesProgram ? (
          <PhoneFramedCamera model={model} outOfSync={outOfSync} />
        ) : null}
        <div className="phone-video-row">
          {model.reframeButtons.map((btn) => {
            const disabledReason = buttonDisabledReason(
              btn,
              model.busy,
              hasSyncedActiveCamera ? undefined : outOfSync,
              model.activeCamera !== null,
              model.reframeState.whole,
            );
            const isToggle =
              btn.kind === "aspect" ||
              btn.kind === "whole" ||
              btn.kind === "auto_frame";
            return isToggle ? (
              <ToggleButton
                key={btn.id}
                className="phone-video-twin-btn"
                aria-label={btn.ariaLabel}
                pressed={btn.active}
                disabledReason={disabledReason}
                onClick={() =>
                  btn.kind === "aspect"
                    ? model.setAspect(btn.label as AspectRatio)
                    : void model.stepReframe(actionForReframeButton(btn))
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
          {/* Changes at every cut, so it is no live region: a press speaks its own result. */}
          <p className="phone-video-meta">
            {activeCameraLabel === null
              ? NO_CAMERA_HERE
              : [
                  activeCameraLabel,
                  model.reframeState.aspectRatio,
                  toastCopy("framing.crop", {
                    cx: model.reframeState.focalX,
                    cy: model.reframeState.focalY,
                    zoom: model.reframeState.zoom,
                    whole: model.reframeState.whole,
                  }),
                  ...(model.lastAutoReframe
                    ? [toastCopy("framing.autoFound", model.lastAutoReframe)]
                    : []),
                ].join(" · ")}
          </p>
        </div>
        <FaceModelNeed ask={model.faceModelAsk} />
        {model.shotWithOwnCrop ? (
          <>
            <p className="phone-video-meta">
              This shot has its own crop. These buttons change the camera's crop
              for other shots.
            </p>
            <Button
              onClick={() =>
                openStudioFor({
                  tab: "reframe",
                  shotId: model.shotWithOwnCrop,
                  cameraId: model.activeCameraId,
                })
              }
            >
              Frame this shot
            </Button>
          </>
        ) : null}
      </div>

      <div className="phone-video-header">
        {previewOn ? (
          <Pill tone={SLOT_BADGES[badge].tone}>{SLOT_BADGES[badge].label}</Pill>
        ) : null}
        <Button
          disabledReason={
            model.busy || model.loading ? "Refreshing cameras." : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh cameras
        </Button>
      </div>

      {/* Phone browsers seldom tell how late their headphones play. */}
      {previewOn ? <PictureSyncControls /> : null}

      <InlineError message={model.error} />
    </section>
  );
}

type PhoneVideoControlsProps = {
  /** How tall the sheet around the controls is. */
  readonly sheetDetent?: SheetProps["detent"];
  readonly emptyFallback?: ReactNode;
};

function PhoneVideoControlsHost({
  projectPath,
  sheetDetent,
  emptyFallback,
}: PhoneVideoControlsProps & { readonly projectPath: string }) {
  const isPlaying = useDaw(pictureRuns);
  const model = usePhoneVideoControls({
    enabled: true,
    projectPath,
    mode: isPlaying ? "playing" : "paused",
  });
  // Full takes most of a lower sheet, so the picture makes room for the buttons under it,
  // and is Full again with the sheet. Full pressed on a lower sheet stays.
  const detentRef = useRef(sheetDetent);
  const madeRoomRef = useRef(false);
  useTriggerEffect(() => {
    const before = detentRef.current;
    detentRef.current = sheetDetent;
    if (before === "full" && sheetDetent !== "full") {
      madeRoomRef.current = model.monitorSize === "full";
      if (madeRoomRef.current) model.setMonitorSize("mini");
    } else if (before !== "full" && sheetDetent === "full") {
      if (madeRoomRef.current && model.monitorSize === "mini")
        model.setMonitorSize("full");
      madeRoomRef.current = false;
    }
  }, [sheetDetent]);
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
  sheetDetent,
  emptyFallback,
}: PhoneVideoControlsProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <PhoneVideoControlsHost
      projectPath={hostPath}
      sheetDetent={sheetDetent}
      emptyFallback={emptyFallback}
    />
  ) : null;
}
