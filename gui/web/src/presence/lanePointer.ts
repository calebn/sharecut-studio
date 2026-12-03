/** Where another person's pointer over the audio lanes sits on this viewer's screen. */

import type { PresenceCursor } from "../types/session";

/** A pointer over the audio lanes: a time, a lane and how far down it. */
export function isLaneCursor(
  cursor: PresenceCursor | null | undefined,
): cursor is PresenceCursor & { t_sec: number; track_id: string } {
  return (
    !cursor?.anchor &&
    typeof cursor?.track_id === "string" &&
    typeof cursor.t_sec === "number" &&
    Number.isFinite(cursor.t_sec)
  );
}

export function hasPointer(cursor: PresenceCursor | null | undefined): boolean {
  return Boolean(cursor?.anchor) || isLaneCursor(cursor);
}

/**
 * Where a lane pointer sits on this viewer's screen, or null when it is not in
 * view. The time is placed with this viewer's zoom on the lanes element (whose
 * box already carries the horizontal scroll), and the height is the same share
 * of the sender's lane in this viewer's row for that track, so it lands on the
 * same lane and time whatever each person's zoom, scroll or lane height. A
 * point under the ruler, a track header, a sheet or anything else on top of the
 * lanes is not in view. The sender counts `lane_pos` in its hovered lane's
 * height from the top of its lanes element, so only the fractional part is a
 * share of that lane; this holds while every lane row has the same height and
 * the rows start at the top of the lanes element, as `TrackLane` draws them.
 */
export function lanePointerPoint(
  cursor: PresenceCursor & { t_sec: number; track_id: string },
  lanesEl: HTMLElement | null,
  zoomPxPerSec: number,
): { left: number; top: number } | null {
  if (!lanesEl || !(zoomPxPerSec > 0)) return null;
  const row = [
    ...lanesEl.querySelectorAll<HTMLElement>(".lane-row[data-track-id]"),
  ].find((el) => el.dataset.trackId === cursor.track_id);
  const rowRect = row?.getBoundingClientRect();
  if (!rowRect || rowRect.height < 1) return null;
  const lanePos = cursor.lane_pos ?? 0.5;
  const within = Number.isFinite(lanePos) ? lanePos - Math.floor(lanePos) : 0.5;
  const point = {
    left: lanesEl.getBoundingClientRect().left + cursor.t_sec * zoomPxPerSec,
    top: rowRect.top + rowRect.height * within,
  };
  const hit =
    typeof document.elementFromPoint === "function"
      ? document.elementFromPoint(point.left, point.top)
      : row;
  return hit && lanesEl.contains(hit) ? point : null;
}
