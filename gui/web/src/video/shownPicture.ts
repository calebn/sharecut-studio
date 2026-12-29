import type { ShowPictureRow, ShowTimelines } from "../api";
import type { ProgramPick } from "../types/programSwitch";
import type { ProgramView } from "../types/project.generated";
import {
  HOLD_LAST_FRAME_SEC,
  hasPictureAt,
  INSIDE_END_SEC,
  spanIndexAt,
} from "./cameraTimeline";
import { activeShotAt, shownCameraAt } from "./programPayloads";

export type ShownPicture = {
  /** On screen now, the lead camera first; empty where the show has no picture. */
  readonly cameras: readonly string[];
  /** To keep loaded: this stretch's cameras and those of the next one. */
  readonly near: readonly string[];
  readonly shotId: string | null;
};

function camerasOf(row: ShowPictureRow | undefined): readonly string[] {
  const lead = row?.[2] ?? null;
  return row && lead !== null ? [lead, ...row[3]] : [];
}

/**
 * What a live pin shows until its shot is saved, which is what that shot will show: a grid
 * closes up to those of its cameras that have a picture. The host says where each one has.
 */
function livePicture(
  picked: readonly string[],
  { cameras, standIns }: ShowTimelines,
  showSec: number,
): readonly string[] {
  const shown = picked.filter((cameraId) => {
    const timeline = cameras[cameraId];
    return !timeline || hasPictureAt(timeline, showSec);
  });
  if (shown.length > 0) return shown;
  const standIn = standIns[spanIndexAt(standIns, showSec)]?.[2] ?? null;
  return standIn === null ? [] : [standIn];
}

/**
 * What the edited show has on screen at `showSec`. A live pin shows at once, as
 * its shot is saved only when it ends. Without `show` yet, the Program's camera
 * shows alone, and a live pin with all its cameras.
 */
export function shownPictureAt(
  program: Pick<ProgramView, "cameras" | "shots">,
  show: ShowTimelines | null,
  live: ProgramPick | null,
  showSec: number,
): ShownPicture {
  const rows = show?.picture ?? [];
  const index = spanIndexAt(rows, showSec);
  const row = rows[index];
  const end = row?.[1] ?? Number.POSITIVE_INFINITY;
  const ended = showSec > end + HOLD_LAST_FRAME_SEC;
  const here = ended ? [] : camerasOf(row);
  const near = [...here, ...camerasOf(rows[index + 1])];
  // The last picture holds past the end of the show, and so does its crop.
  const shotSec = showSec < end ? showSec : end - INSIDE_END_SEC;
  if (live) {
    const picked = [live.cam, ...live.also];
    const cameras = show ? livePicture(picked, show, shotSec) : picked;
    return {
      cameras: ended ? [] : cameras,
      near: [...near, ...picked],
      shotId: null,
    };
  }
  const shotId = activeShotAt(program.shots, shotSec)?.id ?? null;
  if (show) return { cameras: here, near, shotId };
  const lead = shownCameraAt(program, showSec);
  return { cameras: lead === null ? [] : [lead], near, shotId };
}

/** The most cameras the show ever has on screen at once. */
export function mostCamerasShown(
  picture: readonly ShowPictureRow[] | null,
): number {
  return Math.max(1, ...(picture ?? []).map((row) => camerasOf(row).length));
}
