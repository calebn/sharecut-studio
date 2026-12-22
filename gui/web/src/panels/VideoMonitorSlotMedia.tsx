import {
  type ComponentProps,
  type CSSProperties,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { withSessionTokenQuery } from "../sessionAuth";
import { useDawStore } from "../state/dawStore";
import type { FitMode, NormalizedUvRect } from "../video/compositorLayout";
import { liveTargetVideoSec } from "../video/monitorHelpers";
import {
  type MonitorSlotFraming,
  type MonitorSlotLayers,
  type MonitorSlotMediaInput,
  type MonitorSlotMediaSurface,
  monitorSlotMediaFramingVars,
  resolveSlotLayersAt,
  slotFileTime,
} from "../video/monitorSlotMedia";
import { attachVideoElementClockSync } from "./videoElementSync";

export type VideoMonitorSlotMediaProps = {
  readonly surface?: MonitorSlotMediaSurface;
  readonly entry?: MonitorSlotMediaInput;
  readonly fit: FitMode;
  readonly lipOffsetMs: number;
  readonly fps?: number;
  readonly framing?: MonitorSlotFraming | null;
  readonly sourceUv?: NormalizedUvRect | null;
  readonly reloadEpoch?: number;
};

const readPlayheadSec = () => useDawStore.getState().playheadSec;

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
  lipOffsetMs: number,
  failedUrls: readonly string[],
): MonitorSlotLayers {
  return resolveSlotLayersAt(
    entry,
    liveTargetVideoSec(readPlayheadSec, 0, lipOffsetMs),
    failedUrls,
  );
}

function useSlotLayers(
  explicitSurface: MonitorSlotMediaSurface | undefined,
  entry: MonitorSlotMediaInput | undefined,
  lipOffsetMs: number,
  failedUrls: readonly string[],
): MonitorSlotLayers {
  const trackPlayhead = explicitSurface === undefined && entry !== undefined;

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      trackPlayhead ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [trackPlayhead],
  );

  const resolve = (): MonitorSlotLayers =>
    explicitSurface
      ? layersOf(explicitSurface)
      : layersNow(entry, lipOffsetMs, failedUrls);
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
  lipOffsetMs,
  fps,
  framing,
  sourceUv,
  reloadEpoch = 0,
}: VideoMonitorSlotMediaProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [failed, setFailed] = useState<FailedMedia>(NOTHING_FAILED);
  const { stills, videos } =
    failed.epoch === reloadEpoch ? failed : NOTHING_FAILED;
  const failedUrls = [...stills, ...videos];
  const addFailure = (kind: "stills" | "videos", url: string) =>
    setFailed((last) => {
      const now = last.epoch === reloadEpoch ? last : NOTHING_FAILED;
      return { ...now, [kind]: [...now[kind], url], epoch: reloadEpoch };
    });
  const layers = useSlotLayers(explicitSurface, entry, lipOffsetMs, failedUrls);
  const loads = (layer: { readonly url: string } | null) =>
    layer !== null && !failedUrls.includes(layer.url);
  const video = loads(layers.video) ? layers.video : null;
  const still = loads(layers.still) ? layers.still : null;
  const videoUrl = video?.url ?? null;
  const segmentStartSec = video?.segmentStartSec ?? 0;
  const segmentEndSec = video?.segmentEndSec ?? 0;

  const timeline = entry?.timeline;
  const surfaceFp = video?.quickFp ?? null;
  const fileTimeAt = useCallback(
    (showSec: number) => {
      const file = slotFileTime({ quickFp: surfaceFp, timeline }, showSec);
      // Another file is up next: hold until its own element takes over.
      return file?.quickFp === surfaceFp ? file : null;
    },
    [surfaceFp, timeline],
  );

  useEffect(() => {
    const element = videoRef.current;
    if (!element || !videoUrl) {
      return undefined;
    }
    return attachVideoElementClockSync(element, {
      segmentStartSec,
      segmentEndSec,
      lipOffsetMs,
      fps,
      fileTimeAt,
    });
  }, [
    fileTimeAt,
    fps,
    lipOffsetMs,
    reloadEpoch,
    segmentEndSec,
    segmentStartSec,
    videoUrl,
  ]);

  const framingVars = monitorSlotMediaFramingVars(framing, sourceUv);
  const drawn = {
    className: "video-monitor-media",
    "data-fit": fit,
    "data-framed": framingVars ? "true" : undefined,
    style: framingVars as CSSProperties | undefined,
  };

  return (
    <>
      {video && (
        <video
          key={reloadEpoch}
          ref={videoRef}
          {...drawn}
          src={withSessionTokenQuery(video.url)}
          data-media-kind="video"
          muted
          playsInline
          preload="metadata"
          aria-hidden="true"
          tabIndex={-1}
          onLoadedData={() => {
            if (videos.length === 0) return;
            // A file that this one stands in for stays out, and so does a still.
            const best = layersNow(entry, lipOffsetMs, []).video;
            if (best && videos.includes(best.url)) return;
            setFailed({ stills, videos: [], epoch: reloadEpoch });
          }}
          onError={() => addFailure("videos", video.url)}
        />
      )}
      {still && (
        <StillImage
          key={`still-${reloadEpoch}`}
          {...drawn}
          url={still.url}
          overVideo={video !== null}
          onLoad={() => {
            if (failedUrls.length === 0) return;
            // One that only stands in for a video that failed keeps that video out.
            const best = layersNow(entry, lipOffsetMs, []).still;
            if (entry && best?.url !== still.url) return;
            setFailed(NOTHING_FAILED);
          }}
          onError={() => addFailure("stills", still.url)}
        />
      )}
    </>
  );
}
