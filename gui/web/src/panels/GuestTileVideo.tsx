import { useMemo } from "react";
import { useUpcomingVideo } from "../hooks/useUpcomingVideo";
import { type GuestManifestEntry, guestVideoOf } from "../video/reviewPicture";
import { createUpcomingReader, type SlotLook } from "../video/slotBuffers";
import { BufferedVideo } from "./BufferedVideo";

/** A camera or b-roll of a review link as it plays, with what comes next loading out of sight. */
export function GuestTileVideo<T extends string | number>({
  tile,
  entry,
  look,
  videoAt,
  reloadEpoch,
  onArrive,
  onError,
}: {
  /** Its number among the cameras on screen, or which b-roll it is. */
  readonly tile: T;
  /** The video on screen, or null while there is none. */
  readonly entry: GuestManifestEntry | null;
  readonly look: SlotLook;
  readonly videoAt:
    | ((
        tile: T,
        tSec: number,
      ) => {
        readonly entry: GuestManifestEntry;
        readonly look: SlotLook;
      } | null)
    | null;
  readonly reloadEpoch: number;
  readonly onArrive: (url: string) => void;
  readonly onError: (url: string) => void;
}) {
  const reader = useMemo(
    () =>
      videoAt &&
      createUpcomingReader((showSec) => {
        const found = videoAt(tile, showSec);
        if (!found) return null;
        const surface = { ...guestVideoOf(found.entry), look: found.look };
        const { showSec: fromSec, fileSec, rate } = surface.place;
        return { surface, sec: fileSec + (showSec - fromSec) * rate };
      }),
    [tile, videoAt],
  );
  const upcoming = useUpcomingVideo(reader);
  const { startSec, endSec, mediaStartSec, mediaRate } = entry ?? {};
  const clock = useMemo(
    () => ({
      segmentStartSec: startSec ?? 0,
      segmentEndSec: endSec,
      mediaStartSec,
      mediaRate,
    }),
    [endSec, mediaRate, mediaStartSec, startSec],
  );

  return (
    <BufferedVideo
      className="video-monitor-media"
      video={entry && { ...guestVideoOf(entry), look }}
      upcoming={upcoming}
      clock={clock}
      reloadEpoch={reloadEpoch}
      onArrive={() => {
        if (entry) onArrive(entry.uri);
      }}
      onFail={(url, ahead) => {
        // It is asked for again when the show gets there, and only then does a failure count.
        if (!ahead) onError(url);
      }}
    />
  );
}
