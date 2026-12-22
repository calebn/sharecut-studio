import type { CSSProperties, ReactNode } from "react";
import type {
  CameraMonitorState,
  MonitorFrame,
} from "../hooks/useVideoMonitor";
import type { CompositorSlotPlan } from "../video/compositorLayout";
import { slotPlaceVars } from "../video/monitorFrame";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";

type CameraSlotPlan = Extract<CompositorSlotPlan, { kind: "camera" }>;

/**
 * The cameras of a frame, on screen or loaded out of sight for the next cut. In
 * camera order, so that a cut keeps and never moves a playing video.
 */
export function MonitorCameraSlots({
  frame: { cameras, framePlan, hiddenCameraIds, cropOf },
  lipOffsetMs,
  reloadEpoch,
  selectedCameraId = null,
  children,
}: {
  readonly frame: MonitorFrame;
  readonly lipOffsetMs: number;
  readonly reloadEpoch: number;
  readonly selectedCameraId?: string | null;
  /** What to draw over a camera on screen. */
  readonly children?: (
    entry: CameraMonitorState,
    slot: CameraSlotPlan,
  ) => ReactNode;
}) {
  return cameras.map((entry) => {
    const cameraId = entry.camera.camera_id;
    const slot = framePlan.slots.find(
      (item): item is CameraSlotPlan =>
        item.kind === "camera" && item.cameraId === cameraId,
    );
    if (!slot && !hiddenCameraIds.includes(cameraId)) return null;
    return (
      <div
        key={cameraId}
        className="video-monitor-slot"
        data-slot-kind={slot ? "camera" : "hidden"}
        data-selected={(slot && cameraId === selectedCameraId) || undefined}
        aria-hidden={!slot || undefined}
        style={slot && (slotPlaceVars(slot, framePlan) as CSSProperties)}
      >
        <VideoMonitorSlotMedia
          entry={entry}
          fit={slot?.fit ?? "cover"}
          lipOffsetMs={lipOffsetMs}
          framing={cropOf(cameraId, slot?.slotIndex === 0)}
          sourceUv={slot?.sourceUv}
          reloadEpoch={reloadEpoch}
        />
        {slot && children?.(entry, slot)}
      </div>
    );
  });
}
