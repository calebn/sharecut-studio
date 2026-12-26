import type { CSSProperties } from "react";
import type { VideoCameraResponse } from "../api";
import type {
  CameraMonitorState,
  MonitorFrame,
} from "../hooks/useVideoMonitor";
import { useVideoMonitorOverlays } from "../hooks/useVideoMonitorOverlays";
import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { cameraName } from "../video/cameraNames";
import type { AspectRatio } from "../video/compositorLayout";
import { slotPlaceVars } from "../video/monitorFrame";
import { type SlotBadge, slotBadgeAt } from "../video/monitorSlotMedia";
import { pictureSec } from "../video/pictureClock";
import { MonitorCameraSlots } from "./MonitorCameraSlots";
import { ShowLayers } from "./ShowLayers";

const NO_PICTURE_NOTES: Partial<Record<SlotBadge, string>> = {
  no_camera_slate: "No video yet",
  no_video: "No video yet",
  no_picture: "No picture here",
  offline_slate: "Offline",
};

/** Names a camera on screen while its tile has no picture. */
function TileSlate({
  entry,
  cameras,
  loading,
}: {
  readonly entry: CameraMonitorState;
  readonly cameras: readonly VideoCameraResponse[];
  readonly loading: boolean;
}) {
  const note = useDaw(() => NO_PICTURE_NOTES[slotBadgeAt(entry, pictureSec())]);
  if (note === undefined) return null;
  return (
    <div className="phone-video-tile-slate">
      <span>{cameraName(entry.camera, cameras)}</span>
      <span>{loading ? "Loading…" : note}</span>
    </div>
  );
}

/**
 * The show in the phone's preview: each camera's picture, or its name without one,
 * under what an export puts over them.
 */
export function PhoneShowTiles({
  projectPath,
  frame,
  aspect,
  cameras,
  loadingCameraIds,
  prepare,
  reloadEpoch,
}: {
  readonly projectPath: string;
  readonly frame: MonitorFrame;
  readonly aspect: AspectRatio;
  readonly cameras: readonly VideoCameraResponse[];
  readonly loadingCameraIds: readonly string[];
  readonly prepare: VideoPrepareModel;
  readonly reloadEpoch: number;
}) {
  const project = useDawStore((s) => s.project);
  const overlays = useVideoMonitorOverlays({
    enabled: true,
    projectPath,
    project,
    reloadEpoch,
  });
  const slateOf = (entry: CameraMonitorState) => (
    <TileSlate
      entry={entry}
      cameras={cameras}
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
      <MonitorCameraSlots frame={frame} reloadEpoch={reloadEpoch}>
        {slateOf}
      </MonitorCameraSlots>
      <ShowLayers
        projectPath={projectPath}
        aspect={aspect}
        overlays={overlays}
        captions={project?.video?.captions.enabled ?? false}
        prepare={prepare}
        reloadEpoch={reloadEpoch}
        phone
      />
    </>
  );
}
