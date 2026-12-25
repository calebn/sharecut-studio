import { markerRowHeight, shotLaneHeight } from "../utils/layout";
import { OverlayLane } from "./OverlayLane";
import { ShotLane } from "./ShotLane";
import { useOverlayLines } from "./useShotLaneHeight";

/** What the show has on screen, under the ruler in Edit: its camera shots, then its overlays. */
export function PictureLanes({
  heightPx,
  ...lane
}: {
  /** Of both together; 0 hides them. */
  readonly heightPx: number;
  readonly width: number;
  readonly pxPerSec: number;
  readonly endSec: number;
}) {
  const overlays = (useOverlayLines() ?? 0) * markerRowHeight();
  const shots = shotLaneHeight();
  return (
    <>
      <ShotLane heightPx={(heightPx * shots) / (shots + overlays)} {...lane} />
      {heightPx > 0 ? <OverlayLane {...lane} /> : null}
    </>
  );
}
