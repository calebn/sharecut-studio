import { useDawStore } from "../state/dawStore";
import { computeMonitorVideoSyncAction } from "../video/monitorSlotMedia";
import { REVIEW_SEGMENT_DURATION_SEC } from "../video/reviewPicture";

export type VideoClockSyncOptions = {
  readonly segmentStartSec: number;
  readonly segmentEndSec?: number;
  readonly mediaStartSec?: number;
  readonly mediaRate?: number;
  readonly lipOffsetMs?: number;
  readonly fps?: number;
};

type TransportClockSnapshot = {
  readonly playheadSec: number;
  readonly isPlaying: boolean;
};

function resolveSegmentEndSec(
  video: HTMLVideoElement,
  segmentStartSec: number,
  explicitEndSec: number | undefined,
): number {
  if (
    explicitEndSec !== undefined &&
    Number.isFinite(explicitEndSec) &&
    explicitEndSec >= segmentStartSec
  ) {
    return explicitEndSec;
  }
  if (Number.isFinite(video.duration) && video.duration > 0) {
    return segmentStartSec + video.duration;
  }
  return segmentStartSec + REVIEW_SEGMENT_DURATION_SEC;
}

/**
 * Mirrors the authoritative audio playback clock (`playheadSec` + `isPlaying`)
 * onto a `<video>` element without mutating audio playback or subscribing React
 * render state to hot frames.
 */
export function syncVideoElementToAudioClock(
  video: HTMLVideoElement,
  options: VideoClockSyncOptions,
  storeState: TransportClockSnapshot,
): void {
  const segmentStartSec =
    Number.isFinite(options.segmentStartSec) && options.segmentStartSec >= 0
      ? options.segmentStartSec
      : 0;
  const sync = computeMonitorVideoSyncAction({
    audioSec: storeState.playheadSec,
    lipOffsetMs: options.lipOffsetMs ?? 0,
    segmentStartSec,
    segmentEndSec: resolveSegmentEndSec(
      video,
      segmentStartSec,
      options.segmentEndSec,
    ),
    mediaStartSec: options.mediaStartSec,
    mediaRate: options.mediaRate,
    actualLocalSec: Number.isFinite(video.currentTime) ? video.currentTime : 0,
    isPlaying: storeState.isPlaying,
    fps: options.fps,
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
 * Binds imperative audio-clock synchronization to `video` across initial state,
 * `loadedmetadata`, and `useDawStore` transport transitions, resetting
 * `playbackRate` and pausing on cleanup.
 */
export function attachVideoElementClockSync(
  video: HTMLVideoElement,
  options: VideoClockSyncOptions,
): () => void {
  const initial = useDawStore.getState();
  let lastPlayheadSec = initial.playheadSec;
  let lastIsPlaying = initial.isPlaying;

  const syncNow = (storeState: TransportClockSnapshot) => {
    syncVideoElementToAudioClock(video, options, storeState);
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
}
