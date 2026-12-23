import { useEffect, useMemo, useSyncExternalStore } from "react";
import {
  type CaptionPicture,
  drawCaptionPicture,
  type TriedCaptions,
} from "../api";
import { useCaptionCues } from "../hooks/useCaptionCues";
import { useDawStore } from "../state/dawStore";
import { type CaptionsDraft, captionToShow } from "../video/captionPreview";
import type { AspectRatio } from "../video/compositorLayout";
import { createDrawnPictures } from "../video/drawnPictures";

/** A caption, and the saved colors that it is drawn in. */
type ColoredCaption = {
  readonly caption: CaptionPicture;
  readonly colors: string;
};

export type ReframeCaptionPictureProps = {
  readonly projectPath: string;
  readonly aspect: AspectRatio;
  /** Shows the first caption from here on. */
  readonly fromSec: number;
  readonly captions: CaptionsDraft;
  /** Whether it could not be drawn as it is now. */
  readonly onMissed: (missed: boolean) => void;
};

/** A caption of the show in the crop, drawn as an export would with the settings in the panel. */
export function ReframeCaptionPicture({
  projectPath,
  aspect,
  fromSec,
  captions: { styleId, maxLines },
  onMissed,
}: ReframeCaptionPictureProps) {
  const tried = useMemo<TriedCaptions>(
    () => ({ style_id: styleId, max_lines: maxLines }),
    [maxLines, styleId],
  );
  const read = useCaptionCues(projectPath, aspect, tried);
  const colors = useDawStore((s) => JSON.stringify(s.project?.video?.colors));
  const pictures = useMemo(
    () =>
      createDrawnPictures<ColoredCaption>({
        draw: ({ caption }, signal) =>
          drawCaptionPicture(projectPath, aspect, caption, signal),
        keyOf: (colored) => JSON.stringify(colored),
        // The last picture stays until the next one is drawn.
        groupOf: () => "caption",
      }),
    [aspect, projectPath],
  );
  useEffect(() => () => pictures.clear(), [pictures]);

  const shown = useMemo<ColoredCaption | null>(() => {
    if (!read?.cues || read.tried === null) return null;
    const { style_id, max_lines } = read.tried;
    const { lines, margin_v } = captionToShow(read.cues, fromSec, max_lines);
    return { caption: { lines, margin_v, style_id }, colors };
  }, [colors, fromSec, read]);
  useEffect(() => {
    if (shown !== null) pictures.want([shown]);
  }, [pictures, shown]);
  const url = useSyncExternalStore(pictures.subscribe, () =>
    shown === null ? null : pictures.urlOf(shown),
  );
  const missedDraw = useSyncExternalStore(
    pictures.subscribe,
    () => shown !== null && pictures.missed(shown),
  );
  const missed = missedDraw || read?.cues === null;
  useEffect(() => {
    onMissed(missed);
    return () => onMissed(false);
  }, [missed, onMissed]);

  if (missed || shown === null || url === null) return null;
  return (
    <img
      className="video-reframe-caption-picture"
      src={url}
      alt={shown.caption.lines.join(" ")}
    />
  );
}
