import { useCallback, useMemo, useState } from "react";
import { drawReviewCaption, drawReviewOverlay } from "../api";
import {
  type DrawOverlay,
  useOverlayPictures,
} from "../hooks/useOverlayPictures";
import type { ReviewPictureModel } from "../hooks/useReviewPicture";
import { useDawStore } from "../state/dawStore";
import type {
  GuestReviewPictureCaption,
  GuestReviewPictureLayer,
  GuestReviewPictureOver,
} from "../types/project";
import type { AspectRatio } from "../video/compositorLayout";
import { pictureSec } from "../video/pictureClock";
import { guestClipLooks, guestOverlays } from "../video/reviewPictureOver";
import type { SlotLook } from "../video/slotBuffers";
import { CaptionPictures } from "./CaptionPictures";
import { GuestTileVideo } from "./GuestTileVideo";
import { ShownOverlayLayers } from "./VideoMonitorOverlayLayers";

type ClipAt = NonNullable<ReviewPictureModel["clipAt"]>;

/** B-roll as it plays. Its picture under it stays where the video can't load. */
function GuestClip({
  clipKey,
  look,
  clipAt,
  reloadEpoch,
  onVideoError,
}: {
  readonly clipKey: string;
  readonly look: SlotLook;
  readonly clipAt: ClipAt;
  readonly reloadEpoch: number;
  readonly onVideoError?: () => void;
}) {
  const [failed, setFailed] = useState<{
    readonly url: string;
    readonly epoch: number;
  } | null>(null);
  const entry = useDawStore(() => clipAt(clipKey, pictureSec()));
  const videoAt = useCallback(
    (key: string, tSec: number) => {
      const next = clipAt(key, tSec);
      return next && { entry: next, look };
    },
    [clipAt, look],
  );
  const missing = failed?.epoch === reloadEpoch && failed.url === entry?.uri;
  return (
    <GuestTileVideo
      tile={clipKey}
      entry={missing ? null : entry}
      look={look}
      videoAt={videoAt}
      reloadEpoch={reloadEpoch}
      onArrive={() => setFailed(null)}
      onError={(url) => {
        setFailed({ url, epoch: reloadEpoch });
        onVideoError?.();
      }}
    />
  );
}

type GuestPictureOverProps = {
  readonly over: GuestReviewPictureOver;
  readonly aspectRatio: AspectRatio;
  readonly clipAt: ReviewPictureModel["clipAt"];
  /** Asks for every picture again when it changes. */
  readonly reloadEpoch: number;
  /** Fixes it to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
  readonly onVideoError?: () => void;
};

function GuestLayers({
  layers,
  aspectRatio,
  clipAt,
  reloadEpoch,
  playheadSec,
  onVideoError,
}: Omit<GuestPictureOverProps, "over"> & {
  readonly layers: readonly GuestReviewPictureLayer[];
}) {
  const projectPath = useDawStore((s) => s.projectPath);
  const bundle = useMemo(
    () => guestOverlays(layers, aspectRatio),
    [aspectRatio, layers],
  );
  const clipLooks = useMemo(
    () => guestClipLooks(bundle, aspectRatio),
    [aspectRatio, bundle],
  );
  const draw = useCallback<DrawOverlay>(
    (item, signal) => drawReviewOverlay(projectPath, item, signal),
    [projectPath],
  );
  const drawn = useOverlayPictures({ draw, bundle, reloadEpoch, playheadSec });
  return (
    <ShownOverlayLayers
      bundle={bundle}
      aspectRatio={aspectRatio}
      drawn={drawn}
      // The show plays on without an overlay that can't be drawn.
      cards={false}
      playing={(key) => {
        const look = clipLooks.get(key);
        return look && clipAt ? (
          <GuestClip
            clipKey={key}
            look={look}
            clipAt={clipAt}
            reloadEpoch={reloadEpoch}
            onVideoError={onVideoError}
          />
        ) : null;
      }}
      explicitPlayheadSec={playheadSec}
    />
  );
}

function GuestCaptions({
  captions,
  look,
  reloadEpoch,
  playheadSec,
}: {
  readonly captions: readonly GuestReviewPictureCaption[];
  readonly look: string;
  readonly reloadEpoch: number;
  readonly playheadSec?: number;
}) {
  const projectPath = useDawStore((s) => s.projectPath);
  const cues = useMemo(
    () =>
      captions.map(({ key, startSec, endSec, lines }) => ({
        key,
        lines: [...lines],
        start_sec: startSec,
        end_sec: endSec,
      })),
    [captions],
  );
  const draw = useCallback(
    (caption: { readonly key: string }, signal: AbortSignal) =>
      drawReviewCaption(projectPath, caption, look, signal),
    [look, projectPath],
  );
  const keyOf = useCallback(
    ({ key }: { readonly key: string }) => `${reloadEpoch} ${look} ${key}`,
    [look, reloadEpoch],
  );
  return (
    <CaptionPictures
      cues={cues}
      draw={draw}
      keyOf={keyOf}
      playheadSec={playheadSec}
    />
  );
}

/** What a review link shows over its cameras: b-roll, stills and name titles, then captions. */
export function GuestPictureOver({
  over: { layers, captions, captionLook = "" },
  ...shown
}: GuestPictureOverProps) {
  return (
    <>
      {layers ? <GuestLayers {...shown} layers={layers} /> : null}
      {captions ? (
        <GuestCaptions
          captions={captions}
          look={captionLook}
          reloadEpoch={shown.reloadEpoch}
          playheadSec={shown.playheadSec}
        />
      ) : null}
    </>
  );
}
