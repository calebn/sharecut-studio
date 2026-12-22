import {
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
  type MonitorSlotMediaInput,
  type MonitorSlotMediaSurface,
  monitorSlotMediaFramingVars,
  resolveSlotSurfaceAt,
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

function surfaceKey(surface: MonitorSlotMediaSurface): string {
  if (surface.kind === "none") return "none";
  if (surface.kind === "still") {
    return `still:${surface.url}:${surface.ptsMs}`;
  }
  return `video:${surface.url}:${surface.segmentStartSec}:${surface.segmentEndSec}`;
}

function useResolvedSlotSurface(
  explicitSurface: MonitorSlotMediaSurface | undefined,
  entry: MonitorSlotMediaInput | undefined,
  lipOffsetMs: number,
  failedUrls: readonly string[],
): MonitorSlotMediaSurface {
  const trackPlayhead = explicitSurface === undefined && entry !== undefined;

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      trackPlayhead ? useDawStore.subscribe(onStoreChange) : noopSubscribe(),
    [trackPlayhead],
  );

  const resolve = (): MonitorSlotMediaSurface =>
    explicitSurface ??
    resolveSlotSurfaceAt(
      entry,
      liveTargetVideoSec(readPlayheadSec, 0, lipOffsetMs),
      failedUrls,
    );
  const readKey = () => surfaceKey(resolve());

  useSyncExternalStore(subscribe, readKey, readKey);
  return resolve();
}

/**
 * Renders the active `<img>` or `<video>` surface behind a `VideoMonitor`
 * compositor slot and mirrors the authoritative audio clock into `<video>`
 * imperatively without subscribing React render state to `playheadSec`.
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
  const surface = useResolvedSlotSurface(
    explicitSurface,
    entry,
    lipOffsetMs,
    failedUrls,
  );
  const hasError = surface.kind !== "none" && failedUrls.includes(surface.url);
  const videoUrl = surface.kind === "video" && !hasError ? surface.url : null;
  const segmentStartSec =
    surface.kind === "video" ? surface.segmentStartSec : 0;
  const segmentEndSec = surface.kind === "video" ? surface.segmentEndSec : 0;

  const timeline = entry?.timeline;
  const surfaceFp = surface.kind === "video" ? (surface.quickFp ?? null) : null;
  const fileTimeAt = useCallback(
    (showSec: number) => {
      const file = slotFileTime({ quickFp: surfaceFp, timeline }, showSec);
      // Another file is up next: hold until its own element takes over.
      return file?.quickFp === surfaceFp ? file : null;
    },
    [surfaceFp, timeline],
  );

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !videoUrl) {
      return undefined;
    }
    return attachVideoElementClockSync(video, {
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

  if (surface.kind === "none" || hasError) {
    return null;
  }

  const authenticatedSrc = withSessionTokenQuery(surface.url);
  const framingVars = monitorSlotMediaFramingVars(framing, sourceUv);
  const framingAttr = framingVars ? "true" : undefined;
  const framingStyle = framingVars as CSSProperties | undefined;

  if (surface.kind === "still") {
    return (
      <img
        key={reloadEpoch}
        className="video-monitor-media"
        src={authenticatedSrc}
        alt=""
        decoding="async"
        data-fit={fit}
        data-media-kind="still"
        data-framed={framingAttr}
        style={framingStyle}
        onLoad={() => {
          if (failedUrls.length > 0) setFailed(NOTHING_FAILED);
        }}
        onError={() =>
          setFailed({
            stills: [...stills, surface.url],
            videos,
            epoch: reloadEpoch,
          })
        }
      />
    );
  }

  return (
    <video
      key={reloadEpoch}
      ref={videoRef}
      className="video-monitor-media"
      src={authenticatedSrc}
      data-fit={fit}
      data-media-kind="video"
      data-framed={framingAttr}
      style={framingStyle}
      muted
      playsInline
      preload="metadata"
      aria-hidden="true"
      tabIndex={-1}
      onLoadedData={() => {
        // It may stand in for a still that failed, so that one stays out.
        if (videos.length > 0) {
          setFailed({ stills, videos: [], epoch: reloadEpoch });
        }
      }}
      onError={() =>
        setFailed({
          stills,
          videos: [...videos, surface.url],
          epoch: reloadEpoch,
        })
      }
    />
  );
}
