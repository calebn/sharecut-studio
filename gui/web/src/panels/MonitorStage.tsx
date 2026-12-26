import type { ComponentProps, CSSProperties } from "react";
import type { VideoMonitorModel } from "../hooks/useVideoMonitor";
import { Pill } from "../ui";
import { cameraName } from "../video/cameraNames";
import type {
  CompositorSlateState,
  CompositorSlotPlan,
} from "../video/compositorLayout";
import { slotPlaceVars } from "../video/monitorFrame";
import type { MonitorOverlayPreviewBundle } from "../video/monitorOverlays";
import { SLOT_BADGES } from "../video/slotBadges";
import { MonitorCameraSlots } from "./MonitorCameraSlots";
import { ShowLayers } from "./ShowLayers";

const SLATE_LABELS: Record<CompositorSlateState, string> = {
  no_camera: "No camera assigned",
  offline: "Offline",
  preparing_video: "Preparing video",
  hole_hatch: "No picture here",
};

function SlateSlot({
  model,
  slot,
}: {
  readonly model: VideoMonitorModel;
  readonly slot: Extract<CompositorSlotPlan, { kind: "slate" }>;
}) {
  const cameras = model.cameras.map((entry) => entry.camera);
  const camera = cameras.find((cam) => cam.camera_id === slot.cameraId);
  const label =
    camera && slot.slate === "no_camera"
      ? SLOT_BADGES.no_video.label
      : SLATE_LABELS[slot.slate];
  return (
    <div
      className="video-monitor-slot"
      data-slot-kind="slate"
      data-slate={slot.slate}
      style={slotPlaceVars(slot, model.framePlan) as CSSProperties}
    >
      <div className="video-monitor-slot-top">
        {camera ? <span>{cameraName(camera, cameras)}</span> : null}
        <Pill tone="warning">{label}</Pill>
      </div>
    </div>
  );
}

/** The picture itself: every camera on screen, slates where one is missing, and overlays. */
export function MonitorStage({
  label,
  model,
  overlays,
  projectPath,
  captions,
  playheadSec,
  children,
}: {
  /** Its name, where nothing around it is called the picture already. */
  readonly label?: string;
  readonly model: VideoMonitorModel;
  readonly overlays: MonitorOverlayPreviewBundle | null;
  readonly projectPath: string;
  /** Whether to show the show's captions. */
  readonly captions: boolean;
  /** Fixes the overlays and captions to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
  /** What to write over each camera. */
  readonly children: ComponentProps<typeof MonitorCameraSlots>["children"];
}) {
  return (
    <div className="video-monitor-stage-frame">
      <div
        className="video-monitor-stage"
        data-aspect={model.aspectRatio}
        data-layout={model.framePlan.layout}
        role={label && "region"}
        aria-label={label}
      >
        {model.framePlan.slots.map((slot) =>
          slot.kind === "slate" ? (
            <SlateSlot key={slot.slotIndex} model={model} slot={slot} />
          ) : null,
        )}
        <MonitorCameraSlots
          frame={model}
          reloadEpoch={model.reloadEpoch}
          selectedCameraId={model.selectedCameraId}
        >
          {children}
        </MonitorCameraSlots>
        <ShowLayers
          projectPath={projectPath}
          aspect={model.aspectRatio}
          overlays={overlays}
          captions={captions}
          prepare={model.prepare}
          reloadEpoch={model.reloadEpoch}
          playheadSec={playheadSec}
        />
      </div>
    </div>
  );
}
