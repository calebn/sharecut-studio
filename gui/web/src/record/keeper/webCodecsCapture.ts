import { VIDEO_RUNG_SPECS } from "./videoCapabilities";
import {
  type BrowserVideoCaptureOptions,
  type BrowserVideoCaptureSession,
  buildEncoderConfig,
  type MediaStreamTrackLike,
  type MediaStreamTrackProcessorLike,
  resolvePrimaryVideoTrack,
  roundSec,
  sanitizeFragmentMs,
  toError,
  type VideoEncoderInitLike,
  type VideoEncoderLike,
  type VideoFrameLike,
} from "./videoCaptureTypes";
import type { ActiveVideoRungId } from "./videoKeeperJournal";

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

/**
 * K2 (`MediaStreamTrackProcessor` + `VideoEncoder`) capture adapter.
 *
 * Forces closed-GOP IDR keyframes every `fragmentDurationSec` (default `2 s`)
 * and immediately after `reconfigure()`, and unconditionally closes every read
 * `VideoFrame` inside a `finally` block so throws or cancels never leak GPU
 * buffers.
 */
export function startK2Capture(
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
    reconfigure: async (rung, between) => {
      const config = buildEncoderConfig(rung);
      await runEncoderOp(async () => {
        if (stopped || fatalError || encoder.state === "closed") return;
        await encoder.flush();
        await emitQueue;
        await between().catch((err) => options.onError?.(toError(err)));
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
