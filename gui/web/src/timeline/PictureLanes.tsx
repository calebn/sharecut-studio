import { useCoarsePointer } from "../hooks/useCoarsePointer";
import { pictureRowHeights } from "../utils/layout";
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
  const lines = useOverlayLines() ?? 0;
  const { shots, overlayLine } = pictureRowHeights(useCoarsePointer(), lines);
  const overlays = lines * overlayLine;
  return (
    <>
      <ShotLane heightPx={(heightPx * shots) / (shots + overlays)} {...lane} />
      {heightPx > 0 ? <OverlayLane {...lane} /> : null}
    </>
  );
}
