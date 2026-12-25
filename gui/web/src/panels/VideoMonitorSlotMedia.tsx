import {
  type ComponentProps,
  type CSSProperties,
  useCallback,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { useUpcomingVideo } from "../hooks/useUpcomingVideo";
import { withSessionTokenQuery } from "../sessionAuth";
import { useDawStore } from "../state/dawStore";
import type { FitMode, NormalizedUvRect } from "../video/compositorLayout";
import {
  DURATION_END_EPSILON_SEC,
  type MonitorSlotFraming,
  type MonitorSlotLayers,
  type MonitorSlotMediaInput,
  type MonitorSlotMediaSurface,
  monitorSlotMediaFramingVars,
  resolveSlotLayersAt,
  slotFileTime,
} from "../video/monitorSlotMedia";
import { pictureSec } from "../video/pictureClock";
import { createUpcomingVideoReader } from "../video/slotBuffers";
import { BufferedVideo } from "./BufferedVideo";

export type VideoMonitorSlotMediaProps = {
  readonly surface?: MonitorSlotMediaSurface;
  readonly entry?: MonitorSlotMediaInput;
  readonly fit: FitMode;
  readonly fps?: number;
  readonly framing?: MonitorSlotFraming | null;
  readonly sourceUv?: NormalizedUvRect | null;
  readonly reloadEpoch?: number;
};

type FailedMedia = {
  readonly stills: readonly string[];
  readonly videos: readonly string[];
  readonly epoch: number | null;
};

const NOTHING_FAILED: FailedMedia = { stills: [], videos: [], epoch: null };

function noopSubscribe(): () => void {
  return () => undefined;
}

function layersKey({ video, still }: MonitorSlotLayers): string {
  return JSON.stringify([
    video && [
      video.url,
      video.segmentStartSec,
      video.segmentEndSec,
      video.place,
    ],
    still && [still.url, still.ptsMs],
  ]);
}

function layersOf(surface: MonitorSlotMediaSurface): MonitorSlotLayers {
  return {
    video: surface.kind === "video" ? surface : null,
    still: surface.kind === "still" ? surface : null,
  };
}

function layersNow(
  entry: MonitorSlotMediaInput | undefined,
  failedUrls: readonly string[],
): MonitorSlotLayers {
  return resolveSlotLayersAt(entry, pictureSec(), failedUrls);
}

function useSlotLayers(
  explicitSurface: MonitorSlotMediaSurface | undefined,
  entry: MonitorSlotMediaInput | undefined,
  failedUrls: readonly string[],
): MonitorSlotLayers {
  const trackPlayhead = explicitSurface === undefined && entry !== undefined;

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      trackPlayhead ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [trackPlayhead],
  );

  const resolve = (): MonitorSlotLayers =>
    explicitSurface ? layersOf(explicitSurface) : layersNow(entry, failedUrls);
  const readKey = () => layersKey(resolve());

  useSyncExternalStore(subscribe, readKey, readKey);
  return resolve();
}

/** The playback file under a still stays in sight until the still can take its place. */
function StillImage({
  url,
  overVideo,
  onLoad,
  ...drawn
}: ComponentProps<"img"> & {
  readonly url: string;
  readonly overVideo: boolean;
}) {
  const [loadedUrl, setLoadedUrl] = useState<string | null>(null);
  return (
    <img
      {...drawn}
      src={withSessionTokenQuery(url)}
      alt=""
      // Async decoding could paint an empty box first.
      decoding={overVideo ? "sync" : "async"}
      data-media-kind="still"
      data-pending={(overVideo && loadedUrl !== url) || undefined}
      onLoad={(event) => {
        setLoadedUrl(url);
        onLoad?.(event);
      }}
    />
  );
}

/**
 * Draws a compositor slot's playback `<video>`, and over it the `<img>` of the
 * original's frame while paused. Mirrors the authoritative audio clock into the
 * `<video>` imperatively, without subscribing React render state to `playheadSec`.
 */
export function VideoMonitorSlotMedia({
  surface: explicitSurface,
  entry,
  fit,
  fps,
  framing,
  sourceUv,
  reloadEpoch = 0,
}: VideoMonitorSlotMediaProps) {
  const [failed, setFailed] = useState<FailedMedia>(NOTHING_FAILED);
  const failedNow = failed.epoch === reloadEpoch ? failed : NOTHING_FAILED;
  const { stills, videos } = failedNow;
  const failedUrls = [...stills, ...videos];
  const addFailure = (kind: "stills" | "videos", url: string) =>
    setFailed((last) => {
      const now = last.epoch === reloadEpoch ? last : NOTHING_FAILED;
      return { ...now, [kind]: [...now[kind], url], epoch: reloadEpoch };
    });
  /** Tries what had failed again, but not what fails in the same moment. */
  const clearFailures = (...kinds: readonly ("stills" | "videos")[]) =>
    setFailed((last) =>
      kinds.reduce(
        (now, kind) => ({
          ...now,
          [kind]: now[kind].filter((url) => !failedNow[kind].includes(url)),
        }),
        last,
      ),
    );
  const layers = useSlotLayers(explicitSurface, entry, failedUrls);
  const loads = (layer: { readonly url: string } | null) =>
    layer !== null && !failedUrls.includes(layer.url);
  const video = loads(layers.video) ? layers.video : null;
  const still = loads(layers.still) ? layers.still : null;
  const upcoming = useUpcomingVideo(
    useMemo(
      () =>
        entry && !explicitSurface
          ? createUpcomingVideoReader(entry, [
              ...failedNow.stills,
              ...failedNow.videos,
            ])
          : null,
      [entry, explicitSurface, failedNow],
    ),
  );
  const segmentStartSec = video?.segmentStartSec ?? 0;
  const segmentEndSec = video?.segmentEndSec ?? 0;

  const timeline = entry?.timeline;
  const surfaceFp = video?.quickFp ?? null;
  const fileTimeAt = useCallback(
    (showSec: number) => {
      const file = slotFileTime({ quickFp: surfaceFp, timeline }, showSec);
      // Another file or piece is up next: hold until its own element takes over.
      return file?.quickFp === surfaceFp &&
        file.sec >= segmentStartSec &&
        file.sec <= segmentEndSec + DURATION_END_EPSILON_SEC
        ? file
        : null;
    },
    [segmentEndSec, segmentStartSec, surfaceFp, timeline],
  );
  const clock = useMemo(
    () => ({ segmentStartSec, segmentEndSec, fps, fileTimeAt }),
    [fileTimeAt, fps, segmentEndSec, segmentStartSec],
  );

  const videoArrived = () => {
    if (videos.length === 0) return;
    // A file that this one stands in for stays out, and so does a still.
    const best = layersNow(entry, []).video;
    if (best && videos.includes(best.url)) return;
    clearFailures("videos");
  };

  const framingVars = monitorSlotMediaFramingVars(framing, sourceUv);
  const drawn = {
    className: "video-monitor-media",
    "data-fit": fit,
    "data-framed": framingVars ? "true" : undefined,
    style: framingVars as CSSProperties | undefined,
  };

  return (
    <>
      <BufferedVideo
        {...drawn}
        video={video}
        upcoming={upcoming}
        clock={clock}
        reloadEpoch={reloadEpoch}
        srcOf={withSessionTokenQuery}
        onArrive={videoArrived}
        onFail={(url) => addFailure("videos", url)}
      />
      {still && (
        <StillImage
          key={`still-${reloadEpoch}`}
          {...drawn}
          url={still.url}
          overVideo={video !== null}
          onLoad={() => {
            if (failedUrls.length === 0) return;
            // One that only stands in for a video that failed keeps that video out.
            const best = layersNow(entry, []).still;
            if (entry && best?.url !== still.url) return;
            clearFailures("stills", "videos");
          }}
          onError={() => addFailure("stills", still.url)}
        />
      )}
    </>
  );
}
