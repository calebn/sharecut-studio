import { subscribeOutputRoute } from "../audio/outputRoute";
import { useDawStore } from "../state/dawStore";
import { computeMonitorVideoSyncAction } from "../video/monitorSlotMedia";
import {
  pictureMomentAt,
  pictureRate,
  pictureRuns,
} from "../video/pictureClock";
import { REVIEW_SEGMENT_DURATION_SEC } from "../video/reviewPicture";

export type VideoClockSyncOptions = {
  readonly segmentStartSec: number;
  readonly segmentEndSec?: number;
  readonly mediaStartSec?: number;
  readonly mediaRate?: number;
  readonly fps?: number;
  /**
   * The moment of this element's own file at a show second, or null where the
   * show has no picture from it. Left out for a file that runs with the show.
   */
  readonly fileTimeAt?: (
    showSec: number,
  ) => { readonly sec: number; readonly rate: number } | null;
};

type TransportClockSnapshot = Parameters<typeof pictureMomentAt>[0];

/** What browsers take as a `<video>` rate; outside it they throw. */
const MIN_ELEMENT_RATE = 0.0625;
const MAX_ELEMENT_RATE = 16;

/**
 * The stretch of the clock this element covers and where its file starts in it.
 * A file can be a frame shorter than planned. A target past its real end would
 * never be reached, so each `seeked` would ask for it again.
 */
function resolveStretch(
  video: HTMLVideoElement,
  segmentStartSec: number,
  options: VideoClockSyncOptions,
): { readonly segmentEndSec: number; readonly mediaStartSec: number } {
  const durationSec =
    Number.isFinite(video.duration) && video.duration > 0
      ? video.duration
      : null;
  const mediaStartSec = Math.min(
    options.mediaStartSec ?? 0,
    durationSec ?? Number.POSITIVE_INFINITY,
  );
  const mediaRate = options.mediaRate ?? 1;
  const fileEndSec =
    durationSec !== null && mediaRate > 0
      ? segmentStartSec + (durationSec - mediaStartSec) / mediaRate
      : null;
  return {
    mediaStartSec,
    segmentEndSec: resolveSegmentEndSec(
      segmentStartSec,
      options.segmentEndSec,
      fileEndSec,
    ),
  };
}

function resolveSegmentEndSec(
  segmentStartSec: number,
  explicitEndSec: number | undefined,
  fileEndSec: number | null,
): number {
  if (
    explicitEndSec !== undefined &&
    Number.isFinite(explicitEndSec) &&
    explicitEndSec >= segmentStartSec
  ) {
    return Math.min(explicitEndSec, fileEndSec ?? explicitEndSec);
  }
  if (fileEndSec !== null) return fileEndSec;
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
  const { sec: showSec, waits } = pictureMomentAt(storeState);
  const file = options.fileTimeAt
    ? options.fileTimeAt(showSec)
    : { sec: showSec, rate: 1 };
  if (!file) {
    if (!video.paused) video.pause?.();
    return;
  }
  // At rate 0 the show holds one frame of the file while the audio plays. A
  // `<video>` can't run backward, so in reverse it steps from seek to seek.
  const rate = file.rate * pictureRate(storeState);
  const runs = pictureRuns(storeState) && rate > 0 && !waits;
  const sync = computeMonitorVideoSyncAction({
    audioSec: file.sec,
    segmentStartSec,
    ...resolveStretch(video, segmentStartSec, options),
    mediaRate: options.mediaRate,
    actualLocalSec: Number.isFinite(video.currentTime) ? video.currentTime : 0,
    isPlaying: runs,
    fps: options.fps,
  });

  // A jump that is still loading ends before the next one starts, so a drag
  // shows the frames on its way. `seeked` then goes on to the latest moment.
  if (sync.seekToSec !== null && !video.seeking) {
    video.currentTime = sync.seekToSec;
  }
  const playbackRate = runs
    ? Math.min(
        MAX_ELEMENT_RATE,
        Math.max(MIN_ELEMENT_RATE, sync.playbackRate * rate),
      )
    : sync.playbackRate;
  if (video.playbackRate !== playbackRate) {
    video.playbackRate = playbackRate;
  }
  if (sync.shouldPlay) {
    // Playing an ended file again starts it over, so it stays on its last frame
    // until a seek moves it.
    const ranOut = video.ended && sync.seekToSec === null;
    if (video.paused && !ranOut) {
      void Promise.resolve(video.play?.()).catch(() => undefined);
    }
  } else if (!video.paused) {
    video.pause?.();
  }
}

/**
 * Lets go of the file of a `<video>` that left the page. A browser holds on to a player
 * until its memory is collected, and allows only so many at once, while a show has
 * thousands of cuts. One that is still there, as when React mounts it twice, keeps playing.
 */
export function releaseVideoOnceGone(video: HTMLVideoElement): void {
  // React takes an element out of the page right after it takes back its ref.
  queueMicrotask(() => {
    if (video.isConnected) return;
    if (!video.paused) video.pause();
    video.removeAttribute("src");
    // Without a file this ends the download, and it is no error.
    video.load();
  });
}

/**
 * Binds imperative audio-clock synchronization to `video` across initial state,
 * `loadedmetadata`, `seeked`, and `useDawStore` transport transitions, resetting
 * `playbackRate` and pausing on cleanup.
 */
export function attachVideoElementClockSync(
  video: HTMLVideoElement,
  options: VideoClockSyncOptions,
): () => void {
  const initial = useDawStore.getState();
  let lastPlayheadSec = initial.playheadSec;
  let lastRuns = pictureRuns(initial);
  let lastPreviewSec = initial.sourcePreviewPositionSec;

  const syncNow = (storeState: TransportClockSnapshot) => {
    syncVideoElementToAudioClock(video, options, storeState);
  };

  const syncToStore = () => {
    syncNow(useDawStore.getState());
  };

  // The nudge belongs to the output in use, so that has to be known.
  const leaveRoute = subscribeOutputRoute(syncToStore);
  syncNow(initial);
  video.addEventListener("loadedmetadata", syncToStore);
  video.addEventListener("seeked", syncToStore);
  const unsubscribe = useDawStore.subscribe((storeState) => {
    if (
      storeState.playheadSec === lastPlayheadSec &&
      storeState.sourcePreviewPositionSec === lastPreviewSec &&
      pictureRuns(storeState) === lastRuns
    ) {
      return;
    }
    lastPlayheadSec = storeState.playheadSec;
    lastPreviewSec = storeState.sourcePreviewPositionSec;
    lastRuns = pictureRuns(storeState);
    syncNow(storeState);
  });

  return () => {
    unsubscribe();
    leaveRoute();
    video.removeEventListener("loadedmetadata", syncToStore);
    video.removeEventListener("seeked", syncToStore);
    if (video.playbackRate !== 1) {
      video.playbackRate = 1;
    }
    if (!video.paused) {
      video.pause?.();
    }
  };
}
