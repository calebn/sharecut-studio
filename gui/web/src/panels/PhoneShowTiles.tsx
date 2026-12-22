import type { CSSProperties } from "react";
import type {
  CameraMonitorState,
  MonitorFrame,
} from "../hooks/useVideoMonitor";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { slotPlaceVars } from "../video/monitorFrame";
import { type SlotBadge, slotBadgeAt } from "../video/monitorSlotMedia";
import { MonitorCameraSlots } from "./MonitorCameraSlots";

const NO_PICTURE_NOTES: Partial<Record<SlotBadge, string>> = {
  no_camera_slate: "No video yet",
  no_video: "No video yet",
  no_picture: "No picture here",
  offline_slate: "Offline",
};

const readPlayheadSec = () => useDawStore.getState().playheadSec;

/** Names a camera on screen while its tile has no picture. */
function TileSlate({
  entry,
  loading,
}: {
  readonly entry: CameraMonitorState;
  readonly loading: boolean;
}) {
  const note = useDaw(
    () => NO_PICTURE_NOTES[slotBadgeAt(entry, readPlayheadSec())],
  );
  if (note === undefined) return null;
  const { camera_id: cameraId, label } = entry.camera;
  return (
    <div className="phone-video-tile-slate">
      <span>{label.trim() || cameraId}</span>
      <span>{loading ? "Loading…" : note}</span>
    </div>
  );
}

/** The show in the phone's preview: each camera's picture, or its name without one. */
export function PhoneShowTiles({
  frame,
  loadingCameraIds,
  reloadEpoch,
}: {
  readonly frame: MonitorFrame;
  readonly loadingCameraIds: readonly string[];
  readonly reloadEpoch: number;
}) {
  const slateOf = (entry: CameraMonitorState) => (
    <TileSlate
      entry={entry}
      loading={loadingCameraIds.includes(entry.camera.camera_id)}
    />
  );
  return (
    <>
      {frame.framePlan.slots.map((slot) => {
        const entry = frame.cameras.find(
          ({ camera }) => camera.camera_id === slot.cameraId,
        );
        return slot.kind === "slate" && entry ? (
          <div
            key={slot.slotIndex}
            className="video-monitor-slot"
            data-slot-kind="slate"
            style={slotPlaceVars(slot, frame.framePlan) as CSSProperties}
          >
            {slateOf(entry)}
          </div>
        ) : null;
      })}
      <MonitorCameraSlots
        frame={frame}
        lipOffsetMs={0}
        reloadEpoch={reloadEpoch}
      >
        {slateOf}
      </MonitorCameraSlots>
    </>
  );
}
