import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import { type CaptionCueResponse, drawCaptionPicture } from "../api";
import { useCaptionCues } from "../hooks/useCaptionCues";
import { useDawStore } from "../state/dawStore";
import { joinWords } from "../utils/wordSpacing";
import { type CaptionMoment, captionMoment } from "../video/captionCues";
import type { AspectRatio } from "../video/compositorLayout";
import { createDrawnPictures } from "../video/drawnPictures";
import { pictureSec } from "../video/pictureClock";

export type MonitorCaptionsProps = {
  readonly projectPath: string;
  readonly aspect: AspectRatio;
  /** Fixes the captions to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
};

const NO_CUES: readonly CaptionCueResponse[] = [];

/** Changes only when another caption is due, so playback does not draw on every tick. */
function useCaptionMoment(
  cues: readonly CaptionCueResponse[],
  playheadSec: number | undefined,
): CaptionMoment {
  const read = useCallback(() => {
    const { shown, next } = captionMoment(cues, playheadSec ?? pictureSec());
    return `${shown}:${next}`;
  }, [cues, playheadSec]);
  const [shown, next] = useSyncExternalStore(useDawStore.subscribe, read)
    .split(":")
    .map(Number);
  return { shown: shown ?? -1, next: next ?? 0 };
}

/** The show's captions over the picture, drawn by the host exactly as an export burns them in. */
export function MonitorCaptions({
  projectPath,
  aspect,
  playheadSec,
}: MonitorCaptionsProps) {
  const cues = useCaptionCues(projectPath, aspect)?.cues ?? NO_CUES;
  // What changes how they look without changing the cues.
  const look = useDawStore((s) =>
    JSON.stringify([
      s.project?.video?.captions.style_id,
      s.project?.video?.colors,
      s.project?.video?.font,
    ]),
  );
  const moment = useCaptionMoment(cues, playheadSec);
  const pictures = useMemo(
    () =>
      createDrawnPictures<CaptionCueResponse>({
        draw: (caption, signal) =>
          drawCaptionPicture(projectPath, aspect, caption, signal),
        keyOf: ({ lines, margin_v }) =>
          JSON.stringify([look, margin_v, ...lines]),
      }),
    [aspect, look, projectPath],
  );
  useEffect(() => () => pictures.clear(), [pictures]);

  const shown = cues[moment.shown] ?? null;
  const next = cues[moment.next] ?? null;
  useEffect(() => {
    pictures.want([shown, next].filter((caption) => caption !== null));
  }, [next, pictures, shown]);
  const url = useSyncExternalStore(pictures.subscribe, () =>
    shown === null ? null : pictures.urlOf(shown),
  );

  if (shown === null || url === null) return null;
  return (
    <img
      className="video-monitor-captions"
      src={url}
      alt={joinWords(shown.lines)}
    />
  );
}
