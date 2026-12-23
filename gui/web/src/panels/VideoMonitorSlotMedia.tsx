import {
  type ComponentProps,
  type CSSProperties,
  type SyntheticEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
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
import { pictureRate, pictureRuns, pictureSec } from "../video/pictureClock";
import {
  createUpcomingVideoReader,
  emptySlotBuffers,
  markSlotBufferArrived,
  planSlotBuffers,
  shownSlotBuffer,
  type UpcomingVideo,
} from "../video/slotBuffers";
import { attachVideoElementClockSync } from "./videoElementSync";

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
    video && [video.url, video.segmentStartSec, video.segmentEndSec],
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

/** What plays next, while the show runs. */
function useUpcomingVideo(
  entry: MonitorSlotMediaInput | undefined,
  failed: FailedMedia,
): UpcomingVideo | null {
  const read = useMemo(
    () =>
      createUpcomingVideoReader(entry, [...failed.stills, ...failed.videos]),
    [entry, failed],
  );
  const get = () => {
    const transport = useDawStore.getState();
    return pictureRuns(transport)
      ? read(pictureSec(), pictureRate(transport))
      : null;
  };
  return useSyncExternalStore(
    entry ? useDawStore.subscribe : noopSubscribe,
    get,
    get,
  );
}

/** `HTMLMediaElement.readyState` */
const HAS_LENGTH = 1;
const HAS_FRAME = 2;
const SAME_FRAME_SEC = 0.01;

/** How long the last frame may stand in for one that does not come. */
const HOLD_MS = 1000;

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
  const videoRefs = useRef<[HTMLVideoElement | null, HTMLVideoElement | null]>([
    null,
    null,
  ]);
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
    explicitSurface ? undefined : entry,
    failedNow,
  );
  const [lastBuffers, setBuffers] = useState(() =>
    emptySlotBuffers(reloadEpoch),
  );
  const buffers = planSlotBuffers(lastBuffers, {
    epoch: reloadEpoch,
    video,
    upcoming: upcoming?.surface ?? null,
    failedUrls,
  });
  if (buffers !== lastBuffers) setBuffers(buffers);
  const { playing } = buffers;
  const shown = shownSlotBuffer(buffers);
  const videoUrl = video?.url ?? null;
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

  /** The one that plays has its frame. */
  const arrive = (url: string) => {
    if (buffers.arrived) return;
    setBuffers((last) => markSlotBufferArrived(last, url));
    if (videos.length === 0) return;
    // A file that this one stands in for stays out, and so does a still.
    const best = layersNow(entry, []).video;
    if (best && videos.includes(best.url)) return;
    clearFailures("videos");
  };
  const latestArrive = useRef(arrive);
  useEffect(() => {
    latestArrive.current = arrive;
  });

  useEffect(() => {
    const element = videoRefs.current[playing];
    if (!element || !videoUrl) {
      return undefined;
    }
    const leave = attachVideoElementClockSync(element, {
      segmentStartSec,
      segmentEndSec,
      fps,
      fileTimeAt,
    });
    // One that was ready is where it should be, or the clock has just sent it there.
    if (element.readyState >= HAS_FRAME && !element.seeking) {
      latestArrive.current(videoUrl);
    }
    return leave;
  }, [
    fileTimeAt,
    fps,
    playing,
    reloadEpoch,
    segmentEndSec,
    segmentStartSec,
    videoUrl,
  ]);

  // The next piece stands at the frame it comes in with, also where it was used before.
  const upcomingUrl = upcoming?.surface.url;
  const upcomingSec = upcoming?.startSec ?? 0;
  // Not the one whose last frame is still on screen.
  const upcomingIndex = buffers.items.findIndex(
    (item, index) =>
      index !== playing && index !== shown && item?.surface.url === upcomingUrl,
  );
  const sendUpcoming = useCallback(() => {
    const element = videoRefs.current[upcomingIndex];
    if (
      element &&
      element.readyState >= HAS_LENGTH &&
      Math.abs(element.currentTime - upcomingSec) > SAME_FRAME_SEC
    ) {
      element.currentTime = upcomingSec;
    }
  }, [upcomingIndex, upcomingSec]);
  useEffect(() => {
    if (upcomingUrl !== undefined) sendUpcoming();
  }, [sendUpcoming, upcomingUrl]);

  // Some browsers say nothing of a first frame before they play.
  const waitingUrl = shown === playing ? null : videoUrl;
  useEffect(() => {
    if (waitingUrl === null) return undefined;
    const timer = window.setTimeout(
      () => setBuffers((last) => markSlotBufferArrived(last, waitingUrl)),
      HOLD_MS,
    );
    return () => window.clearTimeout(timer);
  }, [waitingUrl]);

  const framingVars = monitorSlotMediaFramingVars(framing, sourceUv);
  const drawn = {
    className: "video-monitor-media",
    "data-fit": fit,
    "data-framed": framingVars ? "true" : undefined,
    style: framingVars as CSSProperties | undefined,
  };

  return (
    <>
      {buffers.items.map((item, index) => {
        if (!item) return null;
        const { url } = item.surface;
        const isPlaying = index === playing;
        const hasFrame = ({
          currentTarget,
        }: SyntheticEvent<HTMLVideoElement>) => {
          if (isPlaying && !currentTarget.seeking) arrive(url);
        };
        return (
          <video
            // Each keeps its place, because a video that moves starts over.
            key={[reloadEpoch, index, item.element].join("-")}
            ref={(element) => {
              videoRefs.current[index === 0 ? 0 : 1] = element;
            }}
            {...drawn}
            src={withSessionTokenQuery(url)}
            data-media-kind="video"
            data-pending={index !== shown || undefined}
            muted
            playsInline
            preload={index === upcomingIndex ? "auto" : "metadata"}
            aria-hidden="true"
            tabIndex={-1}
            onLoadedMetadata={
              index === upcomingIndex ? sendUpcoming : undefined
            }
            onSeeked={hasFrame}
            onLoadedData={hasFrame}
            onError={() => addFailure("videos", url)}
          />
        );
      })}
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
