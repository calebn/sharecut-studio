import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import { useDawStore } from "../state/dawStore";
import {
  type BusyHost,
  createDrawnPictures,
  type DrawnPictures,
} from "../video/drawnPictures";
import type { MonitorOverlayPreviewBundle } from "../video/monitorOverlays";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import type { VideoOverlay } from "../video/videoOverlaysModel";

/** One overlay's picture: which, how it looks and, for a clip, the moment in it. */
export type OverlayPictureItem = {
  readonly id: string;
  readonly look: string;
  readonly atSec: number;
};

export type OverlayPictures = {
  readonly pictures: DrawnPictures<OverlayPictureItem>;
  /** The ones on screen now, by overlay. */
  readonly onScreen: ReadonlyMap<string, OverlayPictureItem>;
};

/** Asks for the picture of an overlay, a clip's at a moment in it. */
export type DrawOverlay = (
  item: OverlayPictureItem,
  signal: AbortSignal,
) => Promise<Blob>;

/** The overlays on screen at *sec*, then the first one after it. */
function overlaysAround(
  overlays: readonly VideoOverlay[],
  sec: number,
): {
  readonly now: readonly VideoOverlay[];
  readonly next: VideoOverlay | null;
} {
  let next: VideoOverlay | null = null;
  for (const overlay of overlays) {
    if (
      overlay.startSec > sec &&
      overlay.startSec < (next?.startSec ?? Infinity)
    ) {
      next = overlay;
    }
  }
  return {
    now: overlays.filter(
      ({ startSec, endSec }) => startSec <= sec && sec < endSec,
    ),
    next,
  };
}

/**
 * Asks the host for the overlays on screen as an export draws them, and for the next one
 * before its time. While paused in a clip it follows the playhead; while playing the clip
 * stays on its first frame, and with *firstFrames* always.
 */
export function useOverlayPictures({
  draw,
  bundle,
  reloadEpoch,
  playheadSec,
  firstFrames = false,
  host,
  onlyIts,
}: {
  /** Every picture is asked for again when it changes. */
  readonly draw: DrawOverlay;
  /** Asks for every picture again when it changes. */
  readonly reloadEpoch: number;
  readonly bundle: MonitorOverlayPreviewBundle;
  readonly playheadSec?: number;
  readonly firstFrames?: boolean;
  /** Shared with other pictures from the same place. */
  readonly host?: BusyHost;
  readonly onlyIts?: (failure: unknown) => boolean;
}): OverlayPictures {
  const pictures = useMemo(
    () =>
      createDrawnPictures<OverlayPictureItem>({
        draw,
        keyOf: ({ id, look, atSec }) => JSON.stringify([id, look, atSec]),
        groupOf: ({ id, look }) => JSON.stringify([id, look]),
        host,
        onlyIts,
      }),
    [draw, host, onlyIts],
  );
  useEffect(() => () => pictures.clear(), [pictures]);

  // As text, so that playback only draws again when it changes.
  const read = useCallback(() => {
    const sec = playheadSec ?? pictureSec();
    const transport = useDawStore.getState();
    const { project } = transport;
    const follows = !firstFrames && !pictureRuns(transport);
    const look = JSON.stringify([project?.video?.colors, project?.video?.font]);
    const { now, next } = overlaysAround(bundle.overlays, sec);
    const item = (
      overlay: VideoOverlay,
      atSec: number,
    ): OverlayPictureItem => ({
      id: overlay.overlayId,
      look: [
        reloadEpoch,
        overlay.kind === "lower_third" ? look : "",
        bundle.looks[overlay.overlayId] ?? "",
      ].join(" "),
      atSec:
        overlay.kind === "broll" && follows
          ? Math.round(atSec * 1000) / 1000
          : 0,
    });
    return JSON.stringify({
      now: now.map((overlay) => item(overlay, sec - overlay.startSec)),
      next: next ? [item(next, 0)] : [],
    });
  }, [bundle, firstFrames, playheadSec, reloadEpoch]);
  const around = useSyncExternalStore(useDawStore.subscribe, read);
  const { now, next } = useMemo(
    () =>
      JSON.parse(around) as {
        now: OverlayPictureItem[];
        next: OverlayPictureItem[];
      },
    [around],
  );
  useEffect(() => {
    pictures.want([...now, ...next]);
  }, [next, now, pictures]);
  const onScreen = useMemo(
    () => new Map(now.map((item) => [item.id, item])),
    [now],
  );
  return { pictures, onScreen };
}
