import type { PreviewPlace } from "../state/types";

/** Headers count in milliseconds, so a smaller shift is none. */
const NO_SHIFT_SEC = 0.0015;

const toMs = (sec: number) => Math.round(sec * 1000) / 1000;

/**
 * Which second of the show each part of a pending edit's preview is about, from the headers
 * the server sends with the file, or undefined where it sent none. The after side skips what
 * the edit takes out, and stands still for the pause it puts there.
 */
export function previewPlaces(
  headers: Pick<Headers, "get">,
): readonly PreviewPlace[] | undefined {
  const read = (name: string) =>
    Number.parseFloat(headers.get(`X-Preview-${name}-Sec`) ?? "");
  const start = read("Start");
  const end = read("End");
  const editStart = read("Edit-Start");
  const editEnd = read("Edit-End");
  const after = read("Suggested-At");
  const shift = read("Shift");
  if (
    ![start, end, editStart, editEnd, after, shift].every(Number.isFinite) ||
    end <= start
  )
    return undefined;
  const places: PreviewPlace[] = [{ atSec: 0, showSec: start }];
  if (headers.get("X-Preview-Mode") === "current") return places;
  if (after > 0) {
    places.push(
      { atSec: end - start, showSec: end, holds: true },
      { atSec: after, showSec: start },
    );
  }
  if (Math.abs(shift) > NO_SHIFT_SEC) {
    const pauseSec = Math.max(0, toMs(editEnd - editStart + shift));
    const joinSec = toMs(after + Math.max(0, editStart - start));
    if (pauseSec > 0)
      places.push({ atSec: joinSec, showSec: editStart, holds: true });
    places.push({ atSec: toMs(joinSec + pauseSec), showSec: editEnd });
  }
  return places;
}

/** The place that holds at `sec` into the file. */
export function placeAt(
  places: readonly PreviewPlace[],
  sec: number,
): PreviewPlace | undefined {
  return places.findLast((place) => place.atSec <= sec) ?? places[0];
}
