import { useCoarsePointer } from "../hooks/useCoarsePointer";
import { useHostVideoProjectPath } from "../panels/useHostVideoProjectPath";
import { useDawStore } from "../state/dawStore";
import type { ProgramView } from "../types/project.generated";
import { pictureRowHeights } from "../utils/layout";
import { overlayLines } from "./overlayGeometry";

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
  const touch = useCoarsePointer();
  const lines = useOverlayLines();
  if (lines === null || shortScreen) return 0;
  const { shots, overlayLine } = pictureRowHeights(touch, lines, remPx);
  return shots + lines * overlayLine;
}
