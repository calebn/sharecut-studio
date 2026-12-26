import type { ProjectView } from "../types/project";
import { minLogicalScrollLeft } from "../utils/timelineViewport";
import {
  clampZoomPxPerSec,
  fitZoomPxPerSec,
  sessionSecOf,
} from "../utils/zoom";
import { timelineViewportRegistry } from "./timelineViewportRegistry";
import type { DawState, DawStore } from "./types";

/**
 * The fit that belongs with `project`; null when this write must not refit.
 * Merge it into the same `set` as a project whose length changed, so the lanes
 * are laid out once. Uses the stored width: a DOM read inside `set` could force
 * a layout.
 */
export function fitZoomPatch(
  s: Pick<
    DawStore,
    "project" | "userZoomed" | "followingClientId" | "timelineViewportWidth"
  >,
  project: ProjectView | null,
): Pick<DawState, "zoomPxPerSec" | "scrollLeft"> | null {
  const sec = project?.timeline_duration_sec ?? 0;
  const width = s.timelineViewportWidth;
  if (
    !timelineViewportRegistry.getTimelineElement() ||
    s.userZoomed ||
    s.followingClientId ||
    width <= 0 ||
    sec <= 0 ||
    sec === sessionSecOf(s)
  ) {
    return null;
  }
  return { zoomPxPerSec: fitZoomPxPerSec(width, sec), scrollLeft: 0 };
}

/**
 * The zoom/scroll patch that re-clamps zoom to `sessionSec`'s ceiling, keeping
 * the time at the viewport centre; empty when the zoom already fits. Merge it
 * into the same `set` as the project so no frame shows an over-ceiling zoom.
 */
export function zoomReclampPatch(
  s: Pick<DawStore, "zoomPxPerSec" | "scrollLeft" | "measureTimelineViewport">,
  sessionSec: number,
): Partial<Pick<DawState, "zoomPxPerSec" | "scrollLeft">> {
  const zoom = clampZoomPxPerSec(s.zoomPxPerSec, sessionSec);
  if (zoom === s.zoomPxPerSec) {
    return {};
  }
  const width = s.measureTimelineViewport();
  const centerSec = (s.scrollLeft + width / 2) / s.zoomPxPerSec;
  return {
    zoomPxPerSec: zoom,
    scrollLeft: Math.max(
      minLogicalScrollLeft(timelineViewportRegistry.getLeadPx()),
      centerSec * zoom - width / 2,
    ),
  };
}
