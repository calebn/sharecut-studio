import { useDawStore } from "../state/dawStore";
import { INSIDE_END_SEC } from "../video/cameraTimeline";
import { activeShotAt } from "../video/programPayloads";
import { seekTransport } from "./seek";

const shotOf = (shotId: string) =>
  useDawStore
    .getState()
    .project?.video?.shots.find((entry) => entry.id === shotId);

/** The playhead, or just inside the show at its end, where the last picture holds. */
export function playheadInShow(): number {
  const { playheadSec, project } = useDawStore.getState();
  const end = project?.timeline_duration_sec ?? 0;
  return end > 0 && playheadSec >= end ? end - INSIDE_END_SEC : playheadSec;
}

export function isShotAtPlayhead(shotId: string): boolean {
  const shot = shotOf(shotId);
  return shot !== undefined && activeShotAt([shot], playheadInShow()) !== null;
}

/** Goes to the shot's start, so its own picture shows, unless the playhead is in the shot. */
export function showShot(shotId: string): void {
  const shot = shotOf(shotId);
  if (shot && !isShotAtPlayhead(shotId)) void seekTransport(shot.start, null);
}
