import type { ShowPictureRow } from "../api";
import type { ProgramPick } from "../types/programSwitch";
import type { ProgramView } from "../types/project.generated";
import {
  HOLD_LAST_FRAME_SEC,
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
 * What the edited show has on screen at `showSec`. A live pin shows at once, as
 * its shot is saved only when it ends. Without `picture` rows yet, the Program's
 * camera shows alone.
 */
export function shownPictureAt(
  program: Pick<ProgramView, "cameras" | "shots">,
  picture: readonly ShowPictureRow[] | null,
  live: ProgramPick | null,
  showSec: number,
): ShownPicture {
  const rows = picture ?? [];
  const index = spanIndexAt(rows, showSec);
  const row = rows[index];
  const end = row?.[1] ?? Number.POSITIVE_INFINITY;
  const here = showSec <= end + HOLD_LAST_FRAME_SEC ? camerasOf(row) : [];
  const near = [...here, ...camerasOf(rows[index + 1])];
  if (live) return { cameras: [live.cam, ...live.also], near, shotId: null };
  // The last picture holds past the end of the show, and so does its crop.
  const shotSec = showSec < end ? showSec : end - INSIDE_END_SEC;
  const shotId = activeShotAt(program.shots, shotSec)?.id ?? null;
  if (picture) return { cameras: here, near, shotId };
  const lead = shownCameraAt(program, showSec);
  return { cameras: lead === null ? [] : [lead], near, shotId };
}

/** The most cameras the show ever has on screen at once. */
export function mostCamerasShown(
  picture: readonly ShowPictureRow[] | null,
): number {
  return Math.max(1, ...(picture ?? []).map((row) => camerasOf(row).length));
}
