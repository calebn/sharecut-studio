import { useDawStore } from "../state/dawStore";
import { activeShotAt } from "../video/programPayloads";
import { seekTransport } from "./seek";

const shotOf = (shotId: string) =>
  useDawStore
    .getState()
    .project?.video?.shots.find((entry) => entry.id === shotId);

export function isShotAtPlayhead(shotId: string): boolean {
  const shot = shotOf(shotId);
  return (
    shot !== undefined &&
    activeShotAt([shot], useDawStore.getState().playheadSec) !== null
  );
}

/** Goes to the shot's start, so its own picture shows, unless the playhead is in the shot. */
export function showShot(shotId: string): void {
  const shot = shotOf(shotId);
  if (shot && !isShotAtPlayhead(shotId)) void seekTransport(shot.start, null);
}
