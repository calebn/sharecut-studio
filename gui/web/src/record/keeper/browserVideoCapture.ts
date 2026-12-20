/**
 * Browser K2 (`MediaStreamTrackProcessor` + `VideoEncoder`) and K3
 * (`MediaRecorder` MP4) video fragment capture adapters (`#6040` / `#6310`).
 *
 * All browser constructors (`MediaRecorder`, `VideoEncoder`,
 * `MediaStreamTrackProcessor`) are injectable through `factories` so every
 * async ordering, `VideoFrame.close()`, reconfigure, and stop/error path is
 * deterministically unit-testable in Vitest.
 */

import {
  pickSupportedMediaRecorderMp4Mime,
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_RUNG_SPECS,
} from "./videoCapabilities";
import type { ActiveVideoRungId } from "./videoKeeperJournal";

export const DEFAULT_FRAGMENT_DURATION_MS = VIDEO_CAPTURE_FRAGMENT_SEC * 1000;

export type BrowserVideoFragment = {
  readonly data: Uint8Array;
  readonly durationSec: number;
  readonly ptsSec: number;
  readonly hasKeyframe?: boolean;
};

export type MediaStreamTrackLike = {
  readonly id?: string;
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
    },
  ) => MediaRecorderLike;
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
  options: { readonly mimeType: string; readonly videoBitsPerSecond?: number },
): MediaRecorderLike {
  const Ctor = (
    globalThis as unknown as {
      MediaRecorder?: new (
        s: MediaStreamLike,
        opts: { mimeType: string; videoBitsPerSecond?: number },
      ) => MediaRecorderLike;
    }
  ).MediaRecorder;
  if (typeof Ctor !== "function") {
    throw new Error("MediaRecorder is not available in this browser");
  }
  return new Ctor(stream, options);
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
  const fragmentSec = roundSec(fragmentMs / 1000);
  const createRecorder =
    factories.createMediaRecorder ?? defaultCreateMediaRecorder;

  const recorder = createRecorder(options.stream, {
    mimeType,
    videoBitsPerSecond: VIDEO_RUNG_SPECS[currentRung].targetBitrateBps,
  });

  let fifo: Promise<void> = Promise.resolve();
  let lastPtsSec = 0;
  let prevTimecodeMs: number | null = null;
  let stopPromise: Promise<void> | null = null;
  let settleRecorderStop: (() => void) | null = null;
  let rejectRecorderStop: ((err: Error) => void) | null = null;

  const enqueueBlob = (event: MediaRecorderEventLike): void => {
    const blob = event.data;
    if (!blob || blob.size <= 0) return;
    const bufferPromise = blob.arrayBuffer();
    const rawTimecode = event.timecode;
    fifo = fifo.then(async () => {
      const buf = await bufferPromise;
      if (buf.byteLength === 0) return;
      const bytes = new Uint8Array(buf);
      let durationSec = fragmentSec;
      if (typeof rawTimecode === "number" && Number.isFinite(rawTimecode)) {
        if (prevTimecodeMs === null) {
          prevTimecodeMs = rawTimecode;
        } else {
          const deltaSec = roundSec((rawTimecode - prevTimecodeMs) / 1000);
          if (deltaSec > 1e-6) {
            durationSec = deltaSec;
            prevTimecodeMs = rawTimecode;
          }
        }
      }
      const ptsSec = roundSec(lastPtsSec + durationSec);
      lastPtsSec = ptsSec;
      await options.onFragment({
        data: bytes,
        durationSec,
        ptsSec,
      });
    });
    fifo = fifo.catch((err) => {
      options.onError?.(toError(err));
    });
  };

  recorder.ondataavailable = (event) => {
    enqueueBlob(event);
  };
  recorder.onerror = (ev) => {
    const err = toError(ev);
    options.onError?.(err);
    rejectRecorderStop?.(err);
  };
  recorder.onstop = () => {
    settleRecorderStop?.();
  };

  recorder.start(fragmentMs);

  return {
    tier: "K3",
    mimeType: recorder.mimeType ?? mimeType,
    currentRung: () => currentRung,
    reconfigure: async (rung) => {
      buildEncoderConfig(rung);
      currentRung = rung;
    },
    stop: async () => {
      if (stopPromise) return stopPromise;
      stopPromise = (async () => {
        try {
          if (recorder.state !== "inactive") {
            await new Promise<void>((resolve, reject) => {
              settleRecorderStop = resolve;
              rejectRecorderStop = reject;
              try {
                recorder.stop();
              } catch (err) {
                reject(toError(err));
              }
            }).finally(() => {
              settleRecorderStop = null;
              rejectRecorderStop = null;
            });
          }
        } finally {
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
