import {
  type CSSProperties,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  drawReviewCaption,
  drawReviewOverlay,
  isPictureTrafficSpent,
} from "../api";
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
} from "../types/reviewPicture";
import type { AspectRatio } from "../video/compositorLayout";
import { type BusyHost, createBusyHost } from "../video/drawnPictures";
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
  onPlays,
  onVideoError,
}: {
  readonly clipKey: string;
  readonly look: SlotLook;
  readonly clipAt: ClipAt;
  readonly reloadEpoch: number;
  /** Told which b-roll has a video on screen, or null once it has none. */
  readonly onPlays: (key: string | null) => void;
  readonly onVideoError?: () => void;
}) {
  useEffect(() => () => onPlays(null), [onPlays]);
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
      onArrive={() => {
        setFailed(null);
        onPlays(clipKey);
      }}
      onError={(url) => {
        setFailed({ url, epoch: reloadEpoch });
        onPlays(null);
        onVideoError?.();
      }}
    />
  );
}

/** Black in place of a picture that can't load, so that nothing under it is taken for the show. */
function MissingPicture({
  style,
  onMissing,
}: {
  readonly style: CSSProperties;
  readonly onMissing: (more: 1 | -1) => void;
}) {
  useEffect(() => {
    onMissing(1);
    return () => onMissing(-1);
  }, [onMissing]);
  return (
    <div
      className="video-monitor-overlay-layer review-picture-missing"
      style={style}
    >
      <p className="review-picture-notice" role="status">
        Picture couldn&apos;t load
      </p>
    </div>
  );
}

type GuestPictureOverProps = {
  readonly over: GuestReviewPictureOver;
  readonly aspectRatio: AspectRatio;
  readonly clipAt: ReviewPictureModel["clipAt"];
  readonly clipsHold: ReviewPictureModel["clipsHold"];
  /** Whether a camera shows under it all. */
  readonly hasCamera: boolean;
  /** Counts the pictures that can't load and leave the frame black. */
  readonly onMissing: (more: 1 | -1) => void;
  /** Asks for every picture again when it changes. */
  readonly reloadEpoch: number;
  /** Fixes it to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
  readonly onVideoError?: () => void;
};

type FromHost = {
  readonly projectPath: string;
  /** The host has one count for b-roll, stills, titles and captions. */
  readonly host: BusyHost;
};

function GuestLayers({
  layers,
  aspectRatio,
  clipAt,
  clipsHold,
  hasCamera,
  onMissing,
  reloadEpoch,
  playheadSec,
  onVideoError,
  projectPath,
  host,
}: Omit<GuestPictureOverProps, "over"> &
  FromHost & {
    readonly layers: readonly GuestReviewPictureLayer[];
  }) {
  const bundle = useMemo(
    () => guestOverlays(layers, aspectRatio),
    [aspectRatio, layers],
  );
  const clipLooks = useMemo(
    () => guestClipLooks(bundle, aspectRatio),
    [aspectRatio, bundle],
  );
  const hides = useMemo(
    () =>
      new Set(
        layers
          .filter(({ kind, seeThrough }) => kind === "broll" && !seeThrough)
          .map(({ key }) => key),
      ),
    [layers],
  );
  const [plays, setPlays] = useState<string | null>(null);
  const spent = useRef(onVideoError);
  useEffect(() => {
    spent.current = onVideoError;
  });
  const draw = useCallback<DrawOverlay>(
    async (item, signal) => {
      try {
        return await drawReviewOverlay(projectPath, item, signal);
      } catch (failure) {
        // The link's view says so from then on, and b-roll holds its first frame.
        if (isPictureTrafficSpent(failure)) spent.current?.();
        throw failure;
      }
    },
    [projectPath],
  );
  const drawn = useOverlayPictures({
    draw,
    bundle,
    reloadEpoch,
    playheadSec,
    firstFrames: clipsHold,
    host,
    // Past its traffic a link still gets one picture of each, so only the clip waits.
    onlyIts: isPictureTrafficSpent,
  });
  return (
    <ShownOverlayLayers
      bundle={bundle}
      aspectRatio={aspectRatio}
      drawn={drawn}
      // The cameras go on without what doesn't hide them. What b-roll hides is not in the show.
      standIn={({ kind, overlayId }, style) => {
        const missed = hides.has(overlayId)
          ? overlayId !== plays
          : kind !== "lower_third" && !hasCamera;
        return missed ? (
          <MissingPicture style={style} onMissing={onMissing} />
        ) : null;
      }}
      playing={(key) => {
        const look = clipLooks.get(key);
        return look && clipAt ? (
          <GuestClip
            clipKey={key}
            look={look}
            clipAt={clipAt}
            reloadEpoch={reloadEpoch}
            onPlays={setPlays}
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
  projectPath,
  host,
}: FromHost & {
  readonly captions: readonly GuestReviewPictureCaption[];
  readonly look: string;
  readonly reloadEpoch: number;
  readonly playheadSec?: number;
}) {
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
      host={host}
    />
  );
}

/** What a review link shows over its cameras: b-roll, stills and name titles, then captions. */
export function GuestPictureOver({
  over: { layers, captions, captionLook = "" },
  ...shown
}: GuestPictureOverProps) {
  const projectPath = useDawStore((s) => s.projectPath);
  const from = useMemo<FromHost>(
    () => ({ projectPath, host: createBusyHost() }),
    [projectPath],
  );
  return (
    <>
      {layers ? <GuestLayers {...shown} {...from} layers={layers} /> : null}
      {captions ? (
        <GuestCaptions
          {...from}
          captions={captions}
          look={captionLook}
          reloadEpoch={shown.reloadEpoch}
          playheadSec={shown.playheadSec}
        />
      ) : null}
    </>
  );
}
