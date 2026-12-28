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
import type { SyncSound } from "./syncSound";
import {
  mp4MimesWithSound,
  pickSupportedMediaRecorderMp4Mime,
  pickSupportedMime,
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_RUNG_SPECS,
} from "./videoCapabilities";
import type { ActiveVideoRungId } from "./videoKeeperJournal";

export const DEFAULT_FRAGMENT_DURATION_MS = VIDEO_CAPTURE_FRAGMENT_SEC * 1000;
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

export type BrowserVideoFragment = {
  readonly data: Uint8Array;
  readonly initData?: Uint8Array;
  readonly durationSec: number;
  readonly ptsSec: number;
  readonly hasKeyframe?: boolean;
  /** With the first fragment: how long after the capture's start its first picture came. */
  readonly startDelaySec?: number;
};

export type MediaStreamTrackLike = {
  readonly id?: string;
  /** The camera gives no pictures for now, as in a phone call. */
  readonly muted?: boolean;
  readonly addEventListener?: (
    type: "unmute",
    listener: (event: { readonly timeStamp: number }) => void,
    options: { once: true },
  ) => void;
  readonly stop?: () => void;
};

export type MediaStreamLike = {
  getVideoTracks(): readonly MediaStreamTrackLike[];
};

export type BlobLike = {
  readonly size: number;
  arrayBuffer(): Promise<ArrayBuffer>;
};

export type MediaRecorderEventLike = {
  readonly data?: BlobLike | null;
  readonly timecode?: number;
  readonly timeStamp?: number;
};

export type MediaRecorderLike = {
  readonly state: string;
  readonly mimeType?: string;
  ondataavailable: ((event: MediaRecorderEventLike) => void) | null;
  onerror: ((event: unknown) => void) | null;
  onstop: (() => void) | null;
  start(timeslice?: number): void;
  stop(): void;
};

export type VideoFrameLike = {
  readonly timestamp?: number | null;
  readonly duration?: number | null;
  close(): void;
};

export type VideoEncoderChunkLike = {
  readonly byteLength: number;
  readonly type?: "key" | "delta";
  readonly timestamp?: number | null;
  readonly duration?: number | null;
  copyTo(destination: Uint8Array): void;
};

export type VideoEncoderConfigLike = {
  readonly codec: string;
  readonly width: number;
  readonly height: number;
  readonly bitrate: number;
  readonly framerate: number;
  readonly hardwareAcceleration?: string;
  readonly latencyMode?: string;
};

export type VideoEncoderLike = {
  readonly state?: string;
  readonly encodeQueueSize?: number;
  configure(config: VideoEncoderConfigLike): void;
  encode(
    frame: VideoFrameLike,
    options?: { readonly keyFrame?: boolean },
  ): void;
  flush(): Promise<void>;
  close(): void;
};

export type ReadableStreamReaderLike<T> = {
  read(): Promise<{ readonly done: boolean; readonly value?: T }>;
  cancel(reason?: unknown): Promise<void>;
};

export type MediaStreamTrackProcessorLike = {
  readonly readable: {
    getReader(): ReadableStreamReaderLike<VideoFrameLike>;
  };
};

export type VideoEncoderInitLike = {
  readonly output: (chunk: VideoEncoderChunkLike) => void;
  readonly error: (err: unknown) => void;
};

export type BrowserVideoCaptureFactories = {
  readonly isMediaRecorderTypeSupported?: (mime: string) => boolean;
  readonly createMediaRecorder?: (
    stream: MediaStreamLike,
    options: {
      readonly mimeType: string;
      readonly videoBitsPerSecond?: number;
      readonly audioBitsPerSecond?: number;
      readonly videoKeyFrameIntervalDuration?: number;
    },
  ) => MediaRecorderLike;
  readonly joinTracks?: (
    tracks: readonly MediaStreamTrackLike[],
  ) => MediaStreamLike;
  readonly createTrackProcessor?: (
    track: MediaStreamTrackLike,
  ) => MediaStreamTrackProcessorLike;
  readonly createVideoEncoder?: (
    init: VideoEncoderInitLike,
  ) => VideoEncoderLike;
};

export type BrowserVideoCaptureOptions = {
  readonly tier: "K2" | "K3";
  readonly stream: MediaStreamLike;
  /** Goes into the file beside the picture, and is closed with the capture. K3 only. */
  readonly sound?: SyncSound | null;
  /**
   * The sound has stopped coming, or the recorder waits for it: both can cost picture, so the
   * caller stops this capture and records on without sound. Told once.
   */
  readonly onSoundStalled?: () => void;
  readonly initialRung?: ActiveVideoRungId;
  readonly mimeType?: string | null;
  readonly fragmentDurationMs?: number;
  readonly onFragment: (fragment: BrowserVideoFragment) => Promise<void> | void;
  readonly onError?: (error: Error) => void;
  readonly factories?: BrowserVideoCaptureFactories;
};

export type BrowserVideoCaptureSession = {
  readonly tier: "K2" | "K3";
  readonly mimeType: string | null;
  readonly currentRung: () => ActiveVideoRungId;
  readonly reconfigure: (rung: ActiveVideoRungId) => Promise<void>;
  readonly stop: () => Promise<void>;
};

const roundSec = (sec: number): number =>
  Math.round(sec * 1_000_000) / 1_000_000 || 0;

function toError(err: unknown): Error {
  return err instanceof Error ? err : new Error(String(err));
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

function defaultCreateTrackProcessor(
  track: MediaStreamTrackLike,
): MediaStreamTrackProcessorLike {
  const Ctor = (
    globalThis as unknown as {
      MediaStreamTrackProcessor?: new (init: {
        track: MediaStreamTrackLike;
      }) => MediaStreamTrackProcessorLike;
    }
  ).MediaStreamTrackProcessor;
  if (typeof Ctor !== "function") {
    throw new Error(
      "MediaStreamTrackProcessor is not available in this context",
    );
  }
  return new Ctor({ track });
}

function defaultCreateVideoEncoder(
  init: VideoEncoderInitLike,
): VideoEncoderLike {
  const Ctor = (
    globalThis as unknown as {
      VideoEncoder?: new (init: VideoEncoderInitLike) => VideoEncoderLike;
    }
  ).VideoEncoder;
  if (typeof Ctor !== "function") {
    throw new Error("VideoEncoder is not available in this browser");
  }
  return new Ctor(init);
}

function buildEncoderConfig(rung: ActiveVideoRungId): VideoEncoderConfigLike {
  const spec = VIDEO_RUNG_SPECS[rung];
  if (!spec || !spec.codecString || spec.width <= 0 || spec.height <= 0) {
    throw new RangeError(`Unsupported active video rung: ${String(rung)}`);
  }
  return {
    codec: spec.codecString,
    width: spec.width,
    height: spec.height,
    bitrate: spec.targetBitrateBps,
    framerate: spec.fps,
    latencyMode: "realtime",
  };
}

function sanitizeFragmentMs(fragmentDurationMs: number | undefined): number {
  const ms = fragmentDurationMs ?? DEFAULT_FRAGMENT_DURATION_MS;
  if (!Number.isFinite(ms) || ms <= 0) {
    throw new RangeError("fragmentDurationMs must be a positive finite number");
  }
  return ms;
}

function resolvePrimaryVideoTrack(
  stream: MediaStreamLike,
): MediaStreamTrackLike {
  const track = stream.getVideoTracks()[0];
  if (!track) {
    throw new Error("MediaStream has no active video track");
  }
  return track;
}

type RecorderInput = {
  readonly stream: MediaStreamLike;
  readonly mimeType: string;
  readonly audioBitsPerSecond?: number;
};

/** The camera with the sync sound beside it; null where that can't be recorded. */
function inputWithSound(
  options: BrowserVideoCaptureOptions,
  videoMimeType: string,
  isSupported: (mime: string) => boolean,
): RecorderInput | null {
  const { sound, stream, factories } = options;
  if (!sound) return null;
  const mimeType = pickSupportedMime(
    mp4MimesWithSound(videoMimeType),
    isSupported,
  );
  if (!mimeType) return null;
  try {
    const join = factories?.joinTracks ?? defaultJoinTracks;
    return {
      stream: join([resolvePrimaryVideoTrack(stream), sound.track]),
      mimeType,
      audioBitsPerSecond: SYNC_SOUND_BPS,
    };
  } catch {
    return null;
  }
}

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

  let recorder = null as MediaRecorderLike | null;
  let recording = false;
  let fifo: Promise<void> = Promise.resolve();
  const split = createFmp4Splitter();
  const startedMs = performance.now();
  let firstStartSec: number | null = null;
  let soundWatch: ReturnType<typeof setInterval> | undefined;
  let quietLooks = 0;
  const camera = resolvePrimaryVideoTrack(options.stream);
  let waitedSec = 0;
  if (camera.muted) {
    const unmuted = ({ timeStamp }: { readonly timeStamp: number }) => {
      waitedSec = Math.max(0, timeStamp - startedMs) / 1000;
    };
    camera.addEventListener?.("unmute", unmuted, { once: true });
  }
  let stalled = false;
  let dropped = false;
  let stopPromise: Promise<void> | null = null;
  let settleRecorderStop: (() => void) | null = null;
  let rejectRecorderStop: ((err: Error) => void) | null = null;

  const enqueueBlob = (event: MediaRecorderEventLike): void => {
    const blob = event.data;
    if (!blob || blob.size <= 0 || dropped) return;
    const nowMs = performance.now();
    // The page can be late to hear of a blob; its own time isn't.
    const madeMs = event.timeStamp ?? nowMs;
    const arrivedMs = madeMs > startedMs && madeMs < nowMs ? madeMs : nowMs;
    recording = true;
    // Counted here, not once it is on a disk that may be slow.
    quietLooks = 0;
    const bufferPromise = blob.arrayBuffer();
    fifo = fifo.then(async () => {
      const buf = await bufferPromise;
      const fragments = split(new Uint8Array(buf));
      const last = fragments.at(-1);
      let startDelaySec: number | undefined;
      if (firstStartSec === null && last) {
        firstStartSec = fragments[0]?.startSec ?? 0;
        const recordedSec = last.startSec + last.durationSec - firstStartSec;
        startDelaySec = roundSec(
          waitedSec +
            firstPictureSec(
              (arrivedMs - startedMs) / 1000 - recordedSec - waitedSec,
              last.durationSec,
            ),
        );
      }
      for (const fragment of fragments) {
        await options.onFragment({
          data: fragment.data,
          initData: fragment.init,
          durationSec: roundSec(fragment.durationSec),
          ptsSec: roundSec(
            fragment.startSec - (firstStartSec ?? 0) + fragment.durationSec,
          ),
          ...(startDelaySec === undefined ? {} : { startDelaySec }),
        });
        startDelaySec = undefined;
      }
    });
    fifo = fifo.catch((err) => {
      options.onError?.(toError(err));
    });
  };

  const begin = (input: RecorderInput, onFailedStart?: () => void): void => {
    // Chromium starts an MP4 fragment at each keyframe, by default every 100
    // frames; only whole fragments survive a crash or a removal cut.
    const made = createRecorder(input.stream, {
      mimeType: input.mimeType,
      videoBitsPerSecond: VIDEO_RUNG_SPECS[currentRung].targetBitrateBps,
      videoKeyFrameIntervalDuration: fragmentMs,
      ...(input.audioBitsPerSecond === undefined
        ? {}
        : { audioBitsPerSecond: input.audioBitsPerSecond }),
    });
    recorder = made;
    made.ondataavailable = (event) => {
      if (recorder === made) enqueueBlob(event);
    };
    made.onerror = (ev) => {
      if (recorder !== made) return;
      if (onFailedStart && !recording && !stopPromise) {
        onFailedStart();
        return;
      }
      const err = toError(ev);
      options.onError?.(err);
      rejectRecorderStop?.(err);
    };
    made.onstop = () => {
      if (recorder === made) settleRecorderStop?.();
    };
    made.start(fragmentMs);
  };

  const watchSound = (sound: SyncSound): void => {
    let looksGone = 0;
    soundWatch = setInterval(() => {
      if (recorder?.state !== "recording") return;
      // No fragment comes without a picture, and one alone would have none either.
      if (camera.muted) {
        looksGone = 0;
        quietLooks = 0;
        return;
      }
      looksGone = sound.isRunning() ? 0 : looksGone + 1;
      quietLooks += 1;
      const owesTooMany =
        quietLooks * SOUND_LOOK_MS >= STALLED_FRAGMENTS_LATE * fragmentMs;
      if (looksGone < SOUND_GONE_LOOKS && !owesTooMany) return;
      clearInterval(soundWatch);
      stalled = true;
      // The sound never came: only the last pictures are left, and nothing says where they go.
      dropped = owesTooMany && firstStartSec === null;
      options.onSoundStalled?.();
    }, SOUND_LOOK_MS);
  };

  const plain: RecorderInput = { stream: options.stream, mimeType };
  const withSound = inputWithSound(options, mimeType, isSupported);
  if (withSound && options.sound) {
    const withoutSound = () => {
      clearInterval(soundWatch);
      try {
        begin(plain);
      } catch (err) {
        options.onError?.(toError(err));
      }
    };
    try {
      begin(withSound, withoutSound);
      watchSound(options.sound);
    } catch {
      begin(plain);
    }
  } else {
    begin(plain);
  }

  return {
    tier: "K3",
    mimeType: recorder?.mimeType ?? mimeType,
    currentRung: () => currentRung,
    reconfigure: async (rung) => {
      buildEncoderConfig(rung);
      currentRung = rung;
    },
    stop: async () => {
      if (stopPromise) return stopPromise;
      clearInterval(soundWatch);
      stopPromise = (async () => {
        try {
          if (recorder && recorder.state !== "inactive") {
            const stopped = new Promise<void>((resolve, reject) => {
              settleRecorderStop = resolve;
              rejectRecorderStop = reject;
              try {
                recorder?.stop();
              } catch (err) {
                reject(toError(err));
              }
            }).finally(() => {
              settleRecorderStop = null;
              rejectRecorderStop = null;
            });
            const mayHang =
              stalled || camera.muted || options.sound?.isRunning() === false;
            await raceTimeout(
              stopped,
              mayHang ? STALLED_STOP_MS : STOP_MS,
              () => undefined,
            );
          }
        } finally {
          options.sound?.close();
          await fifo;
        }
      })();
      return stopPromise;
    },
  };
}

/**
 * K2 (`MediaStreamTrackProcessor` + `VideoEncoder`) capture adapter.
 *
 * Forces closed-GOP IDR keyframes every `fragmentDurationSec` (default `2 s`)
 * and immediately after `reconfigure()`, and unconditionally closes every read
 * `VideoFrame` inside a `finally` block so throws or cancels never leak GPU
 * buffers.
 */
function startK2Capture(
  options: BrowserVideoCaptureOptions,
): BrowserVideoCaptureSession {
  const factories = options.factories ?? {};
  const track = resolvePrimaryVideoTrack(options.stream);
  let currentRung: ActiveVideoRungId = options.initialRung ?? "1080p30";
  const fragmentMs = sanitizeFragmentMs(options.fragmentDurationMs);
  const fragmentSec = roundSec(fragmentMs / 1000);

  const createProcessor =
    factories.createTrackProcessor ?? defaultCreateTrackProcessor;
  const createEncoder =
    factories.createVideoEncoder ?? defaultCreateVideoEncoder;

  const processor = createProcessor(track);
  const reader = processor.readable.getReader();

  let emitQueue: Promise<void> = Promise.resolve();
  let encoderQueue: Promise<void> = Promise.resolve();
  let stopped = false;
  let stopPromise: Promise<void> | null = null;
  let fatalError: Error | null = null;
  let forceNextKeyframe = true;
  let lastKeyframePtsSec: number | null = null;
  let baseInputTsUs: number | null = null;
  let lastInputPtsSec = 0;
  let baseChunkTsUs: number | null = null;
  let lastOutputPtsSec = 0;

  const encoder = createEncoder({
    output: (chunk) => {
      if (chunk.byteLength <= 0) return;
      const copy = new Uint8Array(chunk.byteLength);
      chunk.copyTo(copy);
      const hasKeyframe = chunk.type === "key";
      const rawTs = chunk.timestamp;
      const rawDur = chunk.duration;
      const rungAtOutput = currentRung;
      emitQueue = emitQueue
        .then(async () => {
          const fallbackDur = roundSec(1 / VIDEO_RUNG_SPECS[rungAtOutput].fps);
          let durationSec =
            typeof rawDur === "number" && Number.isFinite(rawDur) && rawDur > 0
              ? roundSec(rawDur / 1_000_000)
              : fallbackDur;
          let ptsSec = roundSec(lastOutputPtsSec + durationSec);
          if (typeof rawTs === "number" && Number.isFinite(rawTs)) {
            if (baseChunkTsUs === null) {
              baseChunkTsUs = rawTs;
            }
            const candidate = roundSec(
              (rawTs - baseChunkTsUs) / 1_000_000 + durationSec,
            );
            if (candidate > lastOutputPtsSec + 1e-6) {
              durationSec = roundSec(candidate - lastOutputPtsSec);
              ptsSec = candidate;
            }
          }
          lastOutputPtsSec = ptsSec;
          await options.onFragment({
            data: copy,
            durationSec,
            ptsSec,
            hasKeyframe,
          });
        })
        .catch((err) => {
          const e = toError(err);
          fatalError ??= e;
          options.onError?.(e);
        });
    },
    error: (err) => {
      const e = toError(err);
      fatalError = e;
      options.onError?.(e);
      void reader.cancel(e).catch(() => undefined);
    },
  });

  encoder.configure(buildEncoderConfig(currentRung));

  function runEncoderOp<T>(fn: () => Promise<T> | T): Promise<T> {
    const next = encoderQueue.then(fn);
    encoderQueue = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  }

  const nextInputPtsSec = (frame: VideoFrameLike): number => {
    const fallbackStep = roundSec(1 / VIDEO_RUNG_SPECS[currentRung].fps);
    const ts = frame.timestamp;
    if (typeof ts === "number" && Number.isFinite(ts)) {
      if (baseInputTsUs === null) {
        baseInputTsUs = ts;
      }
      const candidate = roundSec((ts - baseInputTsUs) / 1_000_000);
      if (candidate > lastInputPtsSec + 1e-9 || lastInputPtsSec === 0) {
        lastInputPtsSec = candidate;
        return candidate;
      }
    }
    lastInputPtsSec = roundSec(lastInputPtsSec + fallbackStep);
    return lastInputPtsSec;
  };

  const pumpPromise = (async () => {
    try {
      while (!stopped && !fatalError) {
        const result = await reader.read();
        if (result.done) break;
        const frame = result.value;
        if (!frame) continue;
        try {
          if (stopped || fatalError) continue;
          const ptsSec = nextInputPtsSec(frame);
          await runEncoderOp(() => {
            if (stopped || fatalError || encoder.state === "closed") return;
            const keyFrame =
              forceNextKeyframe ||
              lastKeyframePtsSec === null ||
              ptsSec - lastKeyframePtsSec >= fragmentSec - 1e-9;
            encoder.encode(frame, { keyFrame });
            if (keyFrame) {
              lastKeyframePtsSec = ptsSec;
              forceNextKeyframe = false;
            }
          });
        } finally {
          frame.close();
        }
      }
    } catch (err) {
      if (!stopped) {
        const e = toError(err);
        fatalError ??= e;
        options.onError?.(e);
      }
    }
  })();

  return {
    tier: "K2",
    mimeType: null,
    currentRung: () => currentRung,
    reconfigure: async (rung) => {
      const config = buildEncoderConfig(rung);
      await runEncoderOp(async () => {
        if (stopped || fatalError || encoder.state === "closed") return;
        await encoder.flush();
        await emitQueue;
        encoder.configure(config);
        currentRung = rung;
        forceNextKeyframe = true;
      });
    },
    stop: async () => {
      if (stopPromise) return stopPromise;
      stopped = true;
      stopPromise = (async () => {
        await reader.cancel().catch(() => undefined);
        await pumpPromise;
        await runEncoderOp(async () => {
          if (encoder.state !== "closed" && !fatalError) {
            await encoder.flush().catch((err) => {
              options.onError?.(toError(err));
            });
          }
          if (encoder.state !== "closed") {
            try {
              encoder.close();
            } catch {
              // Encoder may already be closed after an async fatal error.
            }
          }
        });
        await emitQueue;
      })();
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
