import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type { CameraMonitorState } from "../hooks/useVideoMonitor";
import { withSessionTokenQuery } from "../sessionAuth";
import { useDawStore } from "../state/dawStore";
import type { FitMode } from "../video/compositorLayout";
import { audioClockToVideoTargetSec } from "../video/lipSyncCalibration";
import {
  computeMonitorVideoSyncAction,
  type MonitorSlotMediaSurface,
  resolveMonitorSlotMedia,
} from "../video/monitorSlotMedia";

export type VideoMonitorSlotMediaProps = {
  readonly surface?: MonitorSlotMediaSurface;
  readonly entry?: CameraMonitorState;
  readonly fallbackTargetSec?: number;
  readonly fit: FitMode;
  readonly lipOffsetMs: number;
  readonly fps?: number;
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
  entry: CameraMonitorState | undefined,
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
  entry: CameraMonitorState | undefined,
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

function applyVideoSync(
  video: HTMLVideoElement,
  surface: Extract<MonitorSlotMediaSurface, { readonly kind: "video" }>,
  lipOffsetMs: number,
  fps: number | undefined,
  storeState: { readonly playheadSec: number; readonly isPlaying: boolean },
): void {
  const sync = computeMonitorVideoSyncAction({
    audioSec: storeState.playheadSec,
    lipOffsetMs,
    segmentStartSec: surface.segmentStartSec,
    segmentEndSec: surface.segmentEndSec,
    actualLocalSec: Number.isFinite(video.currentTime) ? video.currentTime : 0,
    isPlaying: storeState.isPlaying,
    fps,
  });

  if (sync.seekToSec !== null) {
    video.currentTime = sync.seekToSec;
  }
  if (video.playbackRate !== sync.playbackRate) {
    video.playbackRate = sync.playbackRate;
  }
  if (sync.shouldPlay) {
    if (video.paused) {
      void Promise.resolve(video.play?.()).catch(() => undefined);
    }
  } else if (!video.paused) {
    video.pause?.();
  }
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
}: VideoMonitorSlotMediaProps) {
  const surface = useResolvedSlotSurface(
    explicitSurface,
    entry,
    fallbackTargetSec,
    lipOffsetMs,
  );
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);

  const hasError = surface.kind !== "none" && failedUrl === surface.url;
  const videoUrl = surface.kind === "video" && !hasError ? surface.url : null;
  const segmentStartSec =
    surface.kind === "video" ? surface.segmentStartSec : 0;
  const segmentEndSec = surface.kind === "video" ? surface.segmentEndSec : 0;
  const videoTier = surface.kind === "video" ? surface.tier : "proxy_540p";
  const videoAssetKey = surface.kind === "video" ? surface.assetKey : "";

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !videoUrl) {
      return;
    }

    const activeSurface: Extract<
      MonitorSlotMediaSurface,
      { readonly kind: "video" }
    > = {
      kind: "video",
      url: videoUrl,
      assetKey: videoAssetKey,
      segmentStartSec,
      segmentEndSec,
      tier: videoTier,
    };

    const initial = useDawStore.getState();
    let lastPlayheadSec = initial.playheadSec;
    let lastIsPlaying = initial.isPlaying;

    const syncNow = (storeState: {
      readonly playheadSec: number;
      readonly isPlaying: boolean;
    }) => {
      applyVideoSync(video, activeSurface, lipOffsetMs, fps, storeState);
    };

    const handleLoadedMetadata = () => {
      syncNow(useDawStore.getState());
    };

    syncNow(initial);
    video.addEventListener("loadedmetadata", handleLoadedMetadata);
    const unsubscribe = useDawStore.subscribe((storeState) => {
      if (
        storeState.playheadSec === lastPlayheadSec &&
        storeState.isPlaying === lastIsPlaying
      ) {
        return;
      }
      lastPlayheadSec = storeState.playheadSec;
      lastIsPlaying = storeState.isPlaying;
      syncNow(storeState);
    });

    return () => {
      unsubscribe();
      video.removeEventListener("loadedmetadata", handleLoadedMetadata);
      if (video.playbackRate !== 1) {
        video.playbackRate = 1;
      }
      if (!video.paused) {
        video.pause?.();
      }
    };
  }, [
    fps,
    lipOffsetMs,
    segmentEndSec,
    segmentStartSec,
    videoAssetKey,
    videoTier,
    videoUrl,
  ]);

  if (surface.kind === "none" || hasError) {
    return null;
  }

  const authenticatedSrc = withSessionTokenQuery(surface.url);

  if (surface.kind === "still") {
    return (
      <img
        className="video-monitor-media"
        src={authenticatedSrc}
        alt=""
        decoding="async"
        data-fit={fit}
        data-media-kind="still"
        onLoad={() => {
          if (failedUrl !== null) setFailedUrl(null);
        }}
        onError={() => setFailedUrl(surface.url)}
      />
    );
  }

  return (
    <video
      ref={videoRef}
      className="video-monitor-media"
      src={authenticatedSrc}
      data-fit={fit}
      data-media-kind="video"
      muted
      playsInline
      preload="metadata"
      aria-hidden="true"
      tabIndex={-1}
      onLoadedData={() => {
        if (failedUrl !== null) setFailedUrl(null);
      }}
      onError={() => setFailedUrl(surface.url)}
    />
  );
}
