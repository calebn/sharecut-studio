import type { DawState } from "../state/types";
import { isPipelineRunning } from "../utils/pipeline";

/** What the open episode's running job does for cameras that aren't in sync, or null without one. */
export function camerasFitting({
  videoJob,
  projectPath,
}: Pick<DawState, "videoJob" | "projectPath">): string | null {
  if (videoJob?.project_path !== projectPath || !isPipelineRunning(videoJob)) {
    return null;
  }
  switch (videoJob.kind) {
    case "video_sync":
      return "Finding where the cameras fit";
    case "video_import":
      // One job copies them in and then lines them up, and this fits both.
      return "Adding camera files, then finding where they fit";
    default:
      return null;
  }
}

/** *fitting* is `camerasFitting`: nobody has to press Sync while a job does it. */
export const cameraOutOfSync = (name: string, fitting: string | null): string =>
  `${name} isn't in sync yet. ${fitting === null ? "Sync it in Video, Cameras" : fitting}.`;

export const camerasOutOfSync = (count: number): string =>
  `${count === 1 ? "1 camera isn't" : `${String(count)} cameras aren't`} in sync yet. Open Cameras and press Sync.`;

/** Why a camera's button is off. A phone has the Cameras tab in Workspace. */
export const notInSync = (
  fitting: string | null,
  place: "Video" | "Workspace",
): string =>
  fitting === null
    ? `Not in sync yet. Sync it in ${place}, Cameras.`
    : `${fitting}.`;
