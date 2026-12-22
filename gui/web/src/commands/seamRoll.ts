import { rollJoinInterval } from "../edit/rollLimits";
import { seamById } from "../edit/seam";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { ProjectView } from "../types/project";
import {
  ROLL_QUEUED_MESSAGE,
  replayIfInspected,
  rollSeam,
  rollSkipMessage,
} from "./seamCommands";

/**
 * How far the seam can roll, from the clips beside it alone; null or undefined
 * when they do not abut. `seamRollLimits` adds who may roll and when.
 */
export function seamRollInterval(project: ProjectView, seamId: string) {
  const seam = seamById(project, seamId);
  return (
    seam &&
    rollJoinInterval(
      project.clips.tracks[seam.trackId] ?? [],
      seam.left.id,
      seam.right.id,
    )
  );
}

export function seamRollLimits(
  seamId: string,
): { minMs: number; maxMs: number } | null {
  const s = useDawStore.getState();
  if (
    !s.project ||
    s.joinMutationInFlight ||
    !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)
  )
    return null;
  const interval = seamRollInterval(s.project, seamId);
  return interval
    ? { minMs: interval.lo * 1000, maxMs: interval.hi * 1000 }
    : null;
}

export async function commitSeamRoll(
  seamId: string,
  deltaMs: number,
  say: (message: string) => void,
): Promise<void> {
  const { project } = useDawStore.getState();
  const seam = project ? seamById(project, seamId) : null;
  if (!seam) return;
  const result = await rollSeam(seam, deltaMs);
  if (result.status === "failed")
    say(`Could not roll the seam. ${result.message}`);
  else if (result.status === "queued") say(ROLL_QUEUED_MESSAGE);
  else if (result.status === "skipped") {
    const reason = rollSkipMessage(seam, deltaMs);
    if (reason) say(reason);
  } else replayIfInspected(seamId);
}
