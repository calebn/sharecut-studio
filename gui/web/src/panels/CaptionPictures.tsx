import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import type { CaptionCueResponse } from "../api";
import { useDawStore } from "../state/dawStore";
import { joinWords } from "../utils/wordSpacing";
import { type CaptionMoment, captionMoment } from "../video/captionCues";
import { type BusyHost, createDrawnPictures } from "../video/drawnPictures";
import { pictureSec } from "../video/pictureClock";

type Caption = Pick<CaptionCueResponse, "start_sec" | "end_sec" | "lines">;

/** Changes only when another caption is due, so playback does not draw on every tick. */
function useCaptionMoment(
  cues: readonly Caption[],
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

/**
 * Captions over the picture, each drawn as an export burns it in, and before its time. A new
 * *draw* or *keyOf* draws them all again.
 */
export function CaptionPictures<T extends Caption>({
  cues,
  draw,
  keyOf,
  playheadSec,
  host,
}: {
  readonly cues: readonly T[];
  readonly draw: (caption: T, signal: AbortSignal) => Promise<Blob>;
  /** Captions that look the same share it. */
  readonly keyOf: (caption: T) => string;
  /** Fixes the captions to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
  /** Shared with other pictures from the same place. */
  readonly host?: BusyHost;
}) {
  const moment = useCaptionMoment(cues, playheadSec);
  const pictures = useMemo(
    () => createDrawnPictures<T>({ draw, keyOf, host }),
    [draw, host, keyOf],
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
