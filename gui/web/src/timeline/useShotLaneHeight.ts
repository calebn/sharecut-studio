import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { useDawStore } from "../state/dawStore";
import type { ProgramView } from "../types/project.generated";
import { shotLaneHeight } from "../utils/layout";

const hasPicture = (video: ProgramView | null | undefined): boolean =>
  video != null &&
  (video.shots.length > 0 || video.cameras.some((camera) => camera.synced));

/** Whether the project has camera shots to show in Edit. */
export function useHasShotLane(): boolean {
  const hostPath = useHostVideoProjectPath();
  const shown = useDawStore((s) => hasPicture(s.project?.video));
  return hostPath !== null && shown;
}

/**
 * The height of the row of camera shots; 0 where the project has no picture,
 * and on a phone held sideways.
 */
export function useShotLaneHeight(remPx: number, shortScreen: boolean): number {
  return useHasShotLane() && !shortScreen ? shotLaneHeight(remPx) : 0;
}
