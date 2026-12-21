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
import { audioClockToVideoTargetSec } from "../video/lipSyncCalibration";
import {
  type MonitorSlotFraming,
  type MonitorSlotMediaInput,
  type MonitorSlotMediaSurface,
  monitorSlotMediaFramingVars,
  resolveMonitorSlotMedia,
} from "../video/monitorSlotMedia";
import { attachVideoElementClockSync } from "./videoElementSync";

export type VideoMonitorSlotMediaProps = {
  readonly surface?: MonitorSlotMediaSurface;
  readonly entry?: MonitorSlotMediaInput;
  readonly fallbackTargetSec?: number;
  readonly fit: FitMode;
  readonly lipOffsetMs: number;
  readonly fps?: number;
  readonly framing?: MonitorSlotFraming | null;
  readonly sourceUv?: NormalizedUvRect | null;
  readonly reloadEpoch?: number;
};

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

function needsLivePlayheadSurface(
  explicitSurface: MonitorSlotMediaSurface | undefined,
  entry: MonitorSlotMediaInput | undefined,
): boolean {
  if (explicitSurface !== undefined || entry === undefined) {
    return false;
  }
  const tier = entry.tierDecision.tier;
  if (
    tier === "proxy_360p" ||
    tier === "proxy_540p" ||
    tier === "proxy_1080p_local"
  ) {
    return true;
  }
  return (
    tier === "full_res_still" &&
    entry.still === null &&
    (entry.manifest?.stills.length ?? 0) > 0
  );
}

function useResolvedSlotSurface(
  explicitSurface: MonitorSlotMediaSurface | undefined,
  entry: MonitorSlotMediaInput | undefined,
  fallbackTargetSec: number,
  lipOffsetMs: number,
): MonitorSlotMediaSurface {
  const trackLivePlayhead = needsLivePlayheadSurface(explicitSurface, entry);

  const subscribe = useCallback(
    (onStoreChange: () => void) =>
      trackLivePlayhead
        ? useDawStore.subscribe(onStoreChange)
        : noopSubscribe(),
    [trackLivePlayhead],
  );

  const getSnapshot = useCallback((): string => {
    if (explicitSurface) {
      return surfaceKey(explicitSurface);
    }
    const targetSec = trackLivePlayhead
      ? Math.max(
          0,
          audioClockToVideoTargetSec(
            useDawStore.getState().playheadSec,
            lipOffsetMs,
          ),
        )
      : fallbackTargetSec;
    return surfaceKey(resolveMonitorSlotMedia(entry, targetSec));
  }, [
    entry,
    explicitSurface,
    fallbackTargetSec,
    lipOffsetMs,
    trackLivePlayhead,
  ]);

  useSyncExternalStore(subscribe, getSnapshot, getSnapshot);

  if (explicitSurface) {
    return explicitSurface;
  }
  const targetSec = trackLivePlayhead
    ? Math.max(
        0,
        audioClockToVideoTargetSec(
          useDawStore.getState().playheadSec,
          lipOffsetMs,
        ),
      )
    : fallbackTargetSec;
  return resolveMonitorSlotMedia(entry, targetSec);
}

/**
 * Renders the active `<img>` or `<video>` surface behind a `VideoMonitor`
 * compositor slot and mirrors the authoritative audio clock into `<video>`
 * imperatively without subscribing React render state to `playheadSec`.
 */
export function VideoMonitorSlotMedia({
  surface: explicitSurface,
  entry,
  fallbackTargetSec = 0,
  fit,
  lipOffsetMs,
  fps,
  framing,
  sourceUv,
  reloadEpoch = 0,
}: VideoMonitorSlotMediaProps) {
  const surface = useResolvedSlotSurface(
    explicitSurface,
    entry,
    fallbackTargetSec,
    lipOffsetMs,
  );
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [failedSurface, setFailedSurface] = useState<{
    readonly url: string;
    readonly epoch: number;
  } | null>(null);

  const hasError =
    surface.kind !== "none" &&
    failedSurface?.url === surface.url &&
    failedSurface.epoch === reloadEpoch;
  const videoUrl = surface.kind === "video" && !hasError ? surface.url : null;
  const segmentStartSec =
    surface.kind === "video" ? surface.segmentStartSec : 0;
  const segmentEndSec = surface.kind === "video" ? surface.segmentEndSec : 0;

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
    });
  }, [fps, lipOffsetMs, reloadEpoch, segmentEndSec, segmentStartSec, videoUrl]);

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
          if (failedSurface !== null) setFailedSurface(null);
        }}
        onError={() =>
          setFailedSurface({ url: surface.url, epoch: reloadEpoch })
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
        if (failedSurface !== null) setFailedSurface(null);
      }}
      onError={() => setFailedSurface({ url: surface.url, epoch: reloadEpoch })}
    />
  );
}
