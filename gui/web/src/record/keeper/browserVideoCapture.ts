/**
 * Browser K2 (`MediaStreamTrackProcessor` + `VideoEncoder`) and K3
 * (`MediaRecorder` MP4) video fragment capture adapters (`#6040` / `#6310`).
 *
 * All browser constructors (`MediaRecorder`, `VideoEncoder`,
 * `MediaStreamTrackProcessor`) are injectable through `factories` so every
 * async ordering, `VideoFrame.close()`, reconfigure, and stop/error path is
 * deterministically unit-testable in Vitest.
 */

import { raceTimeout } from "../../utils/raceTimeout";
import { createFmp4Splitter } from "./fmp4";
import { openSmallerPicture } from "./smallerPicture";
import type { SyncSound } from "./syncSound";
import {
  mp4MimesWithSound,
  pickSupportedMediaRecorderMp4Mime,
  pickSupportedMime,
  VIDEO_RUNG_SPECS,
} from "./videoCapabilities";
import {
  type BrowserVideoCaptureFactories,
  type BrowserVideoCaptureOptions,
  type BrowserVideoCaptureSession,
  buildEncoderConfig,
  type MediaRecorderEventLike,
  type MediaRecorderLike,
  type MediaStreamLike,
  type MediaStreamTrackLike,
  resolvePrimaryVideoTrack,
  roundSec,
  sanitizeFragmentMs,
  toError,
} from "./videoCaptureTypes";
import type { ActiveVideoRungId } from "./videoKeeperJournal";
import { startK2Capture } from "./webCodecsCapture";

/** Half a megabyte a minute. The sound is only there to line the picture up. */
const SYNC_SOUND_BPS = 64_000;
/**
 * How often the sync sound is looked after. What it may miss is counted in looks, so that a
 * computer that slept isn't taken for a sound that stalled.
 */
const SOUND_LOOK_MS = 500;
/**
 * A browser says that its audio stopped because of a call or another output, not because the
 * computer is busy. This bridges a short change of output.
 */
const SOUND_GONE_LOOKS = 4000 / SOUND_LOOK_MS;
/**
 * How many fragments a recorder may owe before its sound counts as stalled. Chromium writes at a
 * keyframe only, holds what it wrote until its slice is over, and sends the header alone first: with
 * nothing wrong, it is quiet for up to three. This is far more, for a computer that is too busy:
 * without the sound the picture can't be lined up from there on, and its file is cut in two. Waiting
 * costs little, as Chromium keeps the pictures of a sound that stopped and writes them at the end.
 * Only of one that never came they are lost.
 */
const STALLED_FRAGMENTS_LATE = 8;
/** What a recorder may take to stop once its sound or its camera stalled. */
const STALLED_STOP_MS = 3000;
/** What any other may take, which only has its last fragment to write. */
const STOP_MS = 10_000;
export const VIDEO_NOT_SAVED =
  "This device couldn't save your video. Your audio is recorded separately. To try again, turn the camera off and on.";
/** No camera that runs needs longer for its first picture; more is a wrong reading. */
export const MAX_START_DELAY_SEC = 1;

/**
 * How long the camera took for its first picture, when a recorder gave its first fragments
 * *lateSec* after what is in them was recorded. Chromium keeps a fragment of *heldSec* until its
 * next keyframe, so what it gives is late by about one or two of those more.
 */
function firstPictureSec(lateSec: number, heldSec: number): number {
  const sec = heldSec > 0 ? Math.max(0, lateSec) % heldSec : lateSec;
  // Its fragments aren't of one length, so a little less than one more is nothing too.
  return sec > 0.9 * heldSec ? 0 : Math.min(sec, MAX_START_DELAY_SEC);
}

function defaultIsMediaRecorderSupported(mime: string): boolean {
  const ctor = (
    globalThis as {
      MediaRecorder?: { isTypeSupported?: (type: string) => boolean };
    }
  ).MediaRecorder;
  return Boolean(ctor?.isTypeSupported?.(mime));
}

function defaultCreateMediaRecorder(
  stream: MediaStreamLike,
  options: Parameters<
    NonNullable<BrowserVideoCaptureFactories["createMediaRecorder"]>
  >[1],
): MediaRecorderLike {
  const Ctor = (
    globalThis as unknown as {
      MediaRecorder?: new (
        s: MediaStreamLike,
        opts: typeof options,
      ) => MediaRecorderLike;
    }
  ).MediaRecorder;
  if (typeof Ctor !== "function") {
    throw new Error("MediaRecorder is not available in this browser");
  }
  return new Ctor(stream, options);
}

function defaultJoinTracks(
  tracks: readonly MediaStreamTrackLike[],
): MediaStreamLike {
  return new MediaStream([...tracks] as MediaStreamTrack[]);
}

type RecorderInput = {
  readonly stream: MediaStreamLike;
  readonly mimeType: string;
  readonly audioBitsPerSecond?: number;
};

/** The camera with the sync sound beside it; null where that can't be recorded. */
function inputWithSound(
  options: BrowserVideoCaptureOptions,
  camera: MediaStreamTrackLike,
  videoMimeType: string,
  isSupported: (mime: string) => boolean,
): RecorderInput | null {
  const { sound, factories } = options;
  if (!sound) return null;
  const mimeType = pickSupportedMime(
    mp4MimesWithSound(videoMimeType),
    isSupported,
  );
  if (!mimeType) return null;
  try {
    const join = factories?.joinTracks ?? defaultJoinTracks;
    return {
      stream: join([camera, sound.track]),
      mimeType,
      audioBitsPerSecond: SYNC_SOUND_BPS,
    };
  } catch {
    return null;
  }
}

/** The cameras that a recording had pictures of. One that is turned on again is another one. */
const runningCameras = new WeakSet<MediaStreamTrackLike>();

/** One recorder of a capture. Another size of picture needs another recorder. */
type Recording = {
  readonly camera: MediaStreamTrackLike;
  /** The camera gave pictures before, so its first one here comes at once. */
  readonly cameraRuns: boolean;
  startedMs: number;
  recorder: MediaRecorderLike | null;
  /** Something of it came. */
  heard: boolean;
  /** Nothing more of it comes. One whose camera ended stops by itself, and tells so later. */
  isOver: boolean;
  /** Its pieces go out one after the other, the first after the last of the recorder before it. */
  fifo: Promise<void>;
  waitedSec: number;
  firstStartSec: number | null;
  quietLooks: number;
  dropped: boolean;
  settleStop: (() => void) | null;
};

/**
 * K3 (`MediaRecorder` MP4) capture adapter.
 *
 * Initiates `blob.arrayBuffer()` eagerly when `ondataavailable` fires, then
 * serializes emission onto a FIFO promise tail so out-of-order async blob
 * resolutions never reorder fragments downstream.
 */
function startK3Capture(
  options: BrowserVideoCaptureOptions,
): BrowserVideoCaptureSession {
  const factories = options.factories ?? {};
  const isSupported =
    factories.isMediaRecorderTypeSupported ?? defaultIsMediaRecorderSupported;
  const mimeType =
    options.mimeType?.trim() || pickSupportedMediaRecorderMp4Mime(isSupported);
  if (!mimeType) {
    throw new Error("No supported MP4 MediaRecorder mimeType found");
  }

  let currentRung: ActiveVideoRungId = options.initialRung ?? "1080p30";
  const fragmentMs = sanitizeFragmentMs(options.fragmentDurationMs);
  const createRecorder =
    factories.createMediaRecorder ?? defaultCreateMediaRecorder;

  const wholeCamera = resolvePrimaryVideoTrack(options.stream);
  let sound = options.sound ?? null;
  let soundWatch: ReturnType<typeof setInterval> | undefined;
  let stalled = false;
  let stopPromise: Promise<void> | null = null;
  const startedMs = performance.now();
  /** Where the pieces given so far end: on the recording, and how much later on the capture's clock. */
  let endSec = 0;
  let shiftSec = 0;

  const listen = (
    recording: Recording,
  ): ((event: MediaRecorderEventLike) => void) => {
    const split = createFmp4Splitter();
    let beganAtSec = 0;
    return (event) => {
      const blob = event.data;
      if (!blob || blob.size <= 0 || recording.dropped) return;
      const nowMs = performance.now();
      // The page can be late to hear of a blob; its own time isn't.
      const madeMs = event.timeStamp ?? nowMs;
      const arrivedMs =
        madeMs > recording.startedMs && madeMs < nowMs ? madeMs : nowMs;
      recording.heard = true;
      // Counted here, not once it is on a disk that may be slow.
      recording.quietLooks = 0;
      const bufferPromise = blob.arrayBuffer();
      recording.fifo = recording.fifo.then(async () => {
        const buf = await bufferPromise;
        const fragments = split(new Uint8Array(buf));
        const last = fragments.at(-1);
        let startDelaySec: number | undefined;
        if (recording.firstStartSec === null && last) {
          recording.firstStartSec = fragments[0]?.startSec ?? 0;
          const { waitedSec, firstStartSec } = recording;
          const recordedSec = last.startSec + last.durationSec - firstStartSec;
          const lateSec =
            (arrivedMs - recording.startedMs) / 1000 - recordedSec - waitedSec;
          // Where the camera already runs, what is late is the encoder of a busy computer.
          const pictureSec = recording.cameraRuns
            ? waitedSec
            : waitedSec + firstPictureSec(lateSec, last.durationSec);
          runningCameras.add(wholeCamera);
          beganAtSec = endSec;
          // After another recorder only what lies between the two is new.
          const nextShiftSec = Math.max(
            shiftSec,
            (recording.startedMs - startedMs) / 1000 + pictureSec - endSec,
          );
          startDelaySec = roundSec(nextShiftSec - shiftSec);
          shiftSec = nextShiftSec;
        }
        for (const fragment of fragments) {
          endSec = roundSec(
            beganAtSec +
              fragment.startSec -
              (recording.firstStartSec ?? 0) +
              fragment.durationSec,
          );
          await options.onFragment({
            data: fragment.data,
            initData: fragment.init,
            durationSec: roundSec(fragment.durationSec),
            ptsSec: endSec,
            ...(startDelaySec === undefined ? {} : { startDelaySec }),
          });
          startDelaySec = undefined;
        }
      });
      recording.fifo = recording.fifo.catch((err) => {
        options.onError?.(toError(err));
      });
    };
  };

  const begin = (
    recording: Recording,
    rung: ActiveVideoRungId,
    input: RecorderInput,
    /** Goes on in another way, and says whether it did. */
    goOn: () => boolean = () => false,
  ): void => {
    // Chromium starts an MP4 fragment at each keyframe, by default every 100
    // frames; only whole fragments survive a crash or a removal cut.
    const made = createRecorder(input.stream, {
      mimeType: input.mimeType,
      videoBitsPerSecond: VIDEO_RUNG_SPECS[rung].targetBitrateBps,
      videoKeyFrameIntervalDuration: fragmentMs,
      ...(input.audioBitsPerSecond === undefined
        ? {}
        : { audioBitsPerSecond: input.audioBitsPerSecond }),
    });
    recording.recorder = made;
    const enqueueBlob = listen(recording);
    made.ondataavailable = (event) => {
      if (recording.recorder === made) enqueueBlob(event);
    };
    let failure: { readonly cause: unknown } | null = null;
    let limit: ReturnType<typeof setTimeout> | undefined;
    const over = () => {
      clearTimeout(limit);
      if (recording.recorder !== made || recording.isOver) return;
      recording.isOver = true;
      const isEnding = stopPromise !== null || recording.settleStop !== null;
      const isReplaced = current !== recording;
      if (failure && !isReplaced && (isEnding || !goOn())) {
        options.onError?.(new Error(VIDEO_NOT_SAVED, failure));
      }
      recording.settleStop?.();
    };
    made.onerror = (cause) => {
      // Its last piece and its stop come after the error.
      failure = { cause };
      clearTimeout(limit);
      limit = setTimeout(over, STALLED_STOP_MS);
    };
    made.onstop = over;
    recording.isOver = false;
    recording.startedMs = performance.now();
    recording.waitedSec = 0;
    made.start(fragmentMs);
  };

  const watchSound = (recording: Recording, watched: SyncSound): void => {
    let looksGone = 0;
    soundWatch = setInterval(() => {
      if (recording.recorder?.state !== "recording") return;
      // No fragment comes without a picture, and one alone would have none either.
      if (recording.camera.muted) {
        looksGone = 0;
        recording.quietLooks = 0;
        return;
      }
      looksGone = watched.isRunning() ? 0 : looksGone + 1;
      recording.quietLooks += 1;
      const owesTooMany =
        recording.quietLooks * SOUND_LOOK_MS >=
        STALLED_FRAGMENTS_LATE * fragmentMs;
      if (looksGone < SOUND_GONE_LOOKS && !owesTooMany) return;
      clearInterval(soundWatch);
      stalled = true;
      // The sound never came: only the last pictures are left, and nothing says where they go.
      recording.dropped = owesTooMany && recording.firstStartSec === null;
      options.onSoundStalled?.();
    }, SOUND_LOOK_MS);
  };

  const record = (
    camera: MediaStreamTrackLike,
    rung: ActiveVideoRungId,
  ): Recording => {
    const recording: Recording = {
      camera,
      cameraRuns: runningCameras.has(wholeCamera),
      startedMs: performance.now(),
      recorder: null,
      heard: false,
      isOver: false,
      fifo: Promise.resolve(),
      waitedSec: 0,
      firstStartSec: null,
      quietLooks: 0,
      dropped: false,
      settleStop: null,
    };
    if (camera.muted) {
      const unmuted = ({ timeStamp }: { readonly timeStamp: number }) => {
        recording.waitedSec =
          Math.max(0, timeStamp - recording.startedMs) / 1000;
      };
      camera.addEventListener?.("unmute", unmuted, { once: true });
    }
    const plain = (): RecorderInput => ({
      stream:
        camera === wholeCamera
          ? options.stream
          : (factories.joinTracks ?? defaultJoinTracks)([camera]),
      mimeType,
    });
    // The sound was recorded beside a larger picture, so it isn't what fails.
    const smallerFailed =
      camera !== wholeCamera && options.onSmallerFailed
        ? () => {
            options.onSmallerFailed?.();
            return true;
          }
        : undefined;
    const withSound = sound
      ? inputWithSound(options, camera, mimeType, isSupported)
      : null;
    if (!withSound || !sound) {
      begin(recording, rung, plain(), smallerFailed);
      return recording;
    }
    const withoutSound = () => {
      if (recording.heard) return false;
      clearInterval(soundWatch);
      sound = null;
      try {
        begin(recording, rung, plain());
      } catch (err) {
        options.onError?.(toError(err));
      }
      return true;
    };
    try {
      begin(recording, rung, withSound, smallerFailed ?? withoutSound);
    } catch {
      begin(recording, rung, plain(), smallerFailed);
      // Not before that worked: when it throws, the recorder before goes on with its sound.
      sound = null;
      return recording;
    }
    clearInterval(soundWatch);
    watchSound(recording, sound);
    return recording;
  };

  /** Stops the recorder now, and resolves once all that it had has gone out. */
  const end = async (recording: Recording): Promise<void> => {
    const { recorder, camera } = recording;
    try {
      if (recorder && !recording.isOver) {
        const endedItself = recorder.state === "inactive";
        const stopped = new Promise<void>((resolve, reject) => {
          recording.settleStop = resolve;
          try {
            // Nothing happens to one that ended itself.
            recorder.stop();
          } catch (err) {
            reject(toError(err));
          }
        }).finally(() => {
          recording.settleStop = null;
        });
        const mayHang =
          endedItself ||
          stalled ||
          camera.muted ||
          options.sound?.isRunning() === false;
        await raceTimeout(
          stopped,
          mayHang ? STALLED_STOP_MS : STOP_MS,
          () => undefined,
        );
      }
    } finally {
      // What comes too late would go in among the pieces of the next one.
      recording.recorder = null;
      if (camera !== wholeCamera) camera.stop?.();
      await recording.fifo;
    }
  };

  let current = record(options.smaller ?? wholeCamera, currentRung);

  return {
    tier: "K3",
    mimeType: current.recorder?.mimeType ?? mimeType,
    currentRung: () => currentRung,
    reconfigure: async (rung, between) => {
      const { height } = buildEncoderConfig(rung);
      const smaller = await openSmallerPicture(wholeCamera, height);
      if (stopPromise) {
        smaller.stop?.();
        return;
      }
      const before = current;
      try {
        current = record(smaller, rung);
      } catch (err) {
        smaller.stop?.();
        throw err;
      }
      currentRung = rung;
      // Both in one go, so that the new one's first picture follows the last one's.
      const ended = end(before).catch(() => undefined);
      current.fifo = ended.then(between).catch((err) => {
        options.onError?.(toError(err));
      });
      await current.fifo;
    },
    stop: async () => {
      if (stopPromise) return stopPromise;
      clearInterval(soundWatch);
      stopPromise = end(current).finally(() => options.sound?.close());
      return stopPromise;
    },
  };
}

export function startBrowserVideoCapture(
  options: BrowserVideoCaptureOptions,
): BrowserVideoCaptureSession {
  if (options.tier === "K2") {
    return startK2Capture(options);
  }
  return startK3Capture(options);
}
