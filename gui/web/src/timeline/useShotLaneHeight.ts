import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { useDawStore } from "../state/dawStore";
import type { ProgramView } from "../types/project.generated";
import { markerRowHeight, shotLaneHeight } from "../utils/layout";
import { overlayLines } from "../video/overlayLane";

const hasPicture = (video: ProgramView | null | undefined): boolean =>
  video != null &&
  (video.shots.length > 0 || video.cameras.some((camera) => camera.synced));

/**
 * How many lines of overlays Edit has under the row of camera shots; null without that row,
 * where the project has no picture.
 */
export function useOverlayLines(): number | null {
  const hostPath = useHostVideoProjectPath();
  const lines = useDawStore((s) =>
    hasPicture(s.project?.video)
      ? overlayLines(s.project?.video?.overlays)
      : null,
  );
  return hostPath === null ? null : lines;
}

/**
 * The height of the rows of camera shots and overlays; 0 where the project has no picture,
 * and on a phone held sideways.
 */
export function useShotLaneHeight(remPx: number, shortScreen: boolean): number {
  const lines = useOverlayLines();
  return lines === null || shortScreen
    ? 0
    : shotLaneHeight(remPx) + lines * markerRowHeight(remPx);
}
