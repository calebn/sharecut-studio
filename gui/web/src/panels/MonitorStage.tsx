import type { ComponentProps, CSSProperties } from "react";
import type { VideoMonitorModel } from "../hooks/useVideoMonitor";
import { Pill } from "../ui";
import type { CompositorSlotPlan } from "../video/compositorLayout";
import { slotPlaceVars } from "../video/monitorFrame";
import type { MonitorOverlayPreviewBundle } from "../video/monitorOverlays";
import { MonitorCameraSlots } from "./MonitorCameraSlots";
import { MonitorCaptions } from "./MonitorCaptions";
import { ConnectedVideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";

const SLATE_LABELS: Record<string, string> = {
  no_camera: "No camera assigned",
  offline: "Camera offline",
  preparing_video: "Preparing video",
  hole_hatch: "No signal in gap",
};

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
      style={slotPlaceVars(slot, model.framePlan) as CSSProperties}
    >
      <div className="video-monitor-slot-top">
        <span>{camera ? camera.label.trim() || camera.camera_id : label}</span>
        <Pill tone="warning">{label}</Pill>
      </div>
    </div>
  );
}

/** The picture itself: every camera on screen, slates where one is missing, and overlays. */
export function MonitorStage({
  model,
  overlays,
  projectPath,
  captions,
  playheadSec,
  children,
}: {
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
        role="region"
        aria-label="Compositor viewport"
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
        {overlays ? (
          <ConnectedVideoMonitorOverlayLayers
            projectPath={projectPath}
            reloadEpoch={model.reloadEpoch}
            prepare={model.prepare}
            bundle={overlays}
            aspectRatio={model.aspectRatio}
            explicitPlayheadSec={playheadSec}
          />
        ) : null}
        {captions ? (
          <MonitorCaptions
            projectPath={projectPath}
            aspect={model.aspectRatio}
            playheadSec={playheadSec}
          />
        ) : null}
      </div>
    </div>
  );
}
