/**
 * How many seconds of the show a pointer moved over since this call. The lanes can scroll and zoom
 * under a drag (a fixed playhead, a page turn, a trackpad), so each move measures them.
 */
export function laneTravel(
  element: Element,
  originX: number,
  zoom: { readonly current: { zoomPxPerSec: number } },
): (clientX: number) => number {
  const lane = element.closest(".lane-inner");
  const secAt = (clientX: number) =>
    (clientX - (lane?.getBoundingClientRect().left ?? 0)) /
    zoom.current.zoomPxPerSec;
  const from = secAt(originX);
  return (clientX) => secAt(clientX) - from;
}
