import { describe, expect, it, vi } from "vitest";
import {
  type BrowserVideoFragment,
  DEFAULT_FRAGMENT_DURATION_MS,
  type MediaRecorderEventLike,
  type MediaRecorderLike,
  type MediaStreamLike,
  type ReadableStreamReaderLike,
  startBrowserVideoCapture,
  type VideoEncoderChunkLike,
  type VideoEncoderConfigLike,
  type VideoEncoderInitLike,
  type VideoEncoderLike,
  type VideoFrameLike,
} from "./browserVideoCapture";
import { VIDEO_RUNG_SPECS } from "./videoCapabilities";

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeStream(hasVideo = true): MediaStreamLike {
  return {
    getVideoTracks: () => (hasVideo ? [{ id: "cam-video-1" }] : []),
  };
}

function makeBlob(bytes: Uint8Array, resolver?: Promise<ArrayBuffer>) {
  return {
    size: bytes.byteLength,
    arrayBuffer: async () => {
      if (resolver) return resolver;
      const copy = new ArrayBuffer(bytes.byteLength);
      new Uint8Array(copy).set(bytes);
      return copy;
    },
  };
}

describe("startBrowserVideoCapture (K3 MediaRecorder)", () => {
  it("negotiates MP4 mime, starts with 2000ms timeslice, and preserves FIFO order even when Blob.arrayBuffer resolves out of order", async () => {
    let recorder!: MediaRecorderLike & {
      timeslices: number[];
      stoppedCount: number;
    };
    const seenMimes: string[] = [];

    const b0 = deferred<ArrayBuffer>();
    const b1 = deferred<ArrayBuffer>();
    const fragments: BrowserVideoFragment[] = [];

    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: makeStream(),
      initialRung: "1080p30",
      onFragment: (frag) => {
        fragments.push(frag);
      },
      factories: {
        isMediaRecorderTypeSupported: (mime) => {
          seenMimes.push(mime);
          return mime === "video/mp4;codecs=avc1.640028";
        },
        createMediaRecorder: (_stream, opts) => {
          const rec = {
            state: "inactive",
            mimeType: opts.mimeType,
            timeslices: [] as number[],
            stoppedCount: 0,
            ondataavailable: null as
              | ((ev: MediaRecorderEventLike) => void)
              | null,
            onerror: null as ((ev: unknown) => void) | null,
            onstop: null as (() => void) | null,
            start: (ts = 0) => {
              rec.state = "recording";
              rec.timeslices.push(ts);
            },
            stop: () => {
              rec.stoppedCount += 1;
              rec.state = "inactive";
              // Emit a final empty blob + final payload on stop.
              rec.ondataavailable?.({ data: makeBlob(new Uint8Array(0)) });
              rec.ondataavailable?.({
                data: makeBlob(new Uint8Array([9, 9])),
                timecode: 6_000,
              });
              rec.onstop?.();
            },
          };
          recorder = rec;
          return rec;
        },
      },
    });

    expect(session.tier).toBe("K3");
    expect(session.mimeType).toBe("video/mp4;codecs=avc1.640028");
    expect(recorder.timeslices).toEqual([DEFAULT_FRAGMENT_DURATION_MS]);
    expect(seenMimes.length).toBeGreaterThan(0);

    // Emit chunk 0 (slow arrayBuffer) then chunk 1 (fast arrayBuffer).
    recorder.ondataavailable?.({
      data: makeBlob(new Uint8Array([1, 2]), b0.promise),
      timecode: 2_000,
    });
    recorder.ondataavailable?.({
      data: makeBlob(new Uint8Array([3, 4, 5]), b1.promise),
      timecode: 4_000,
    });

    // Resolve chunk 1 first, before chunk 0!
    b1.resolve(new Uint8Array([3, 4, 5]).buffer);
    await Promise.resolve();
    await Promise.resolve();
    expect(fragments).toEqual([]);

    b0.resolve(new Uint8Array([1, 2]).buffer);
    const stopPromise = session.stop();
    await session.stop(); // Idempotent stop check.
    await stopPromise;

    expect(recorder.stoppedCount).toBe(1);
    expect(fragments.map((f) => Array.from(f.data))).toEqual([
      [1, 2],
      [3, 4, 5],
      [9, 9],
    ]);
    expect(fragments.map((f) => f.ptsSec)).toEqual([2, 4, 6]);
  });

  it("throws when no supported MP4 MediaRecorder mime exists", () => {
    expect(() =>
      startBrowserVideoCapture({
        tier: "K3",
        stream: makeStream(),
        onFragment: () => undefined,
        factories: {
          isMediaRecorderTypeSupported: () => false,
        },
      }),
    ).toThrow(/No supported MP4 MediaRecorder mimeType/);
  });

  it("tracks rung updates via reconfigure and forwards recorder errors", async () => {
    let recorder!: MediaRecorderLike;
    const onError = vi.fn();

    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: makeStream(),
      initialRung: "1080p30",
      onFragment: () => undefined,
      onError,
      factories: {
        isMediaRecorderTypeSupported: () => true,
        createMediaRecorder: (_stream, opts) => {
          recorder = {
            state: "inactive",
            mimeType: opts.mimeType,
            ondataavailable: null,
            onerror: null,
            onstop: null,
            start: () => {
              (recorder as { state: string }).state = "recording";
            },
            stop: () => {
              (recorder as { state: string }).state = "inactive";
              recorder.onstop?.();
            },
          };
          return recorder;
        },
      },
    });

    await session.reconfigure("720p30");
    expect(session.currentRung()).toBe("720p30");

    recorder.onerror?.(new Error("recorder hardware lost"));
    expect(onError).toHaveBeenCalledTimes(1);
    await session.stop();
  });

  it("computes accurate durations across jittered epoch timecodes without losing fragmentSec on chunk 1", async () => {
    let recorder!: MediaRecorderLike;
    const fragments: BrowserVideoFragment[] = [];

    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: makeStream(),
      initialRung: "1080p30",
      onFragment: (frag) => {
        fragments.push(frag);
      },
      factories: {
        isMediaRecorderTypeSupported: () => true,
        createMediaRecorder: (_stream, opts) => {
          recorder = {
            state: "inactive",
            mimeType: opts.mimeType,
            ondataavailable: null,
            onerror: null,
            onstop: null,
            start: () => {
              (recorder as { state: string }).state = "recording";
            },
            stop: () => {
              (recorder as { state: string }).state = "inactive";
              recorder.onstop?.();
            },
          };
          return recorder;
        },
      },
    });

    recorder.ondataavailable?.({
      data: makeBlob(new Uint8Array([1])),
      timecode: 1_700_000_002_000,
    });
    recorder.ondataavailable?.({
      data: makeBlob(new Uint8Array([2])),
      timecode: 1_700_000_004_005,
    });
    recorder.ondataavailable?.({
      data: makeBlob(new Uint8Array([3])),
      timecode: 1_700_000_005_995,
    });

    await session.stop();

    expect(fragments.map((f) => f.durationSec)).toEqual([2, 2.005, 1.99]);
    expect(fragments.map((f) => f.ptsSec)).toEqual([2, 4.005, 5.995]);
  });
});

describe("startBrowserVideoCapture (K2 MediaStreamTrackProcessor + VideoEncoder)", () => {
  it("configures H.264 rung, inserts 2s keyframes, supports live reconfigure, and always closes VideoFrames", async () => {
    const configs: VideoEncoderConfigLike[] = [];
    const keyFlags: boolean[] = [];
    const closedFrames: number[] = [];
    let encoderInit!: VideoEncoderInitLike;
    let encoderFlushed = 0;
    let encoderClosed = false;

    const frameQueue: {
      resolve: (res: { done: boolean; value?: VideoFrameLike }) => void;
    }[] = [];
    const reader: ReadableStreamReaderLike<VideoFrameLike> = {
      read: () =>
        new Promise((resolve) => {
          frameQueue.push({ resolve });
        }),
      cancel: async () => {
        while (frameQueue.length > 0) {
          frameQueue.shift()?.resolve({ done: true });
        }
      },
    };

    const fragments: BrowserVideoFragment[] = [];

    const session = startBrowserVideoCapture({
      tier: "K2",
      stream: makeStream(),
      initialRung: "1080p30",
      onFragment: (frag) => {
        fragments.push(frag);
      },
      factories: {
        createTrackProcessor: () => ({
          readable: { getReader: () => reader },
        }),
        createVideoEncoder: (init) => {
          encoderInit = init;
          const enc: VideoEncoderLike = {
            state: "configured",
            configure: (cfg) => {
              configs.push(cfg);
            },
            encode: (frame, opts) => {
              keyFlags.push(Boolean(opts?.keyFrame));
              const ts = frame.timestamp ?? 0;
              const payload = new Uint8Array([
                opts?.keyFrame ? 1 : 0,
                ts % 255,
              ]);
              encoderInit.output({
                byteLength: payload.byteLength,
                type: opts?.keyFrame ? "key" : "delta",
                timestamp: ts,
                duration: 1_000_000,
                copyTo: (dest) => dest.set(payload),
              } satisfies VideoEncoderChunkLike);
            },
            flush: async () => {
              encoderFlushed += 1;
            },
            close: () => {
              encoderClosed = true;
              (enc as { state: string }).state = "closed";
            },
          };
          return enc;
        },
      },
    });

    const pushFrame = async (id: number, tsUs: number) => {
      const slot = frameQueue.shift();
      slot?.resolve({
        done: false,
        value: {
          timestamp: tsUs,
          close: () => {
            closedFrames.push(id);
          },
        },
      });
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    };

    await pushFrame(1, 0); // first frame -> IDR
    await pushFrame(2, 1_000_000); // delta
    await pushFrame(3, 2_000_000); // >= 2s -> IDR

    await session.reconfigure("720p30");
    await pushFrame(4, 3_000_000); // first frame after reconfigure -> IDR

    await session.stop();
    await session.stop(); // idempotent

    expect(configs).toHaveLength(2);
    expect(configs[0]).toMatchObject({
      codec: VIDEO_RUNG_SPECS["1080p30"].codecString,
      width: 1920,
      height: 1080,
      bitrate: VIDEO_RUNG_SPECS["1080p30"].targetBitrateBps,
    });
    expect(configs[1]).toMatchObject({
      codec: VIDEO_RUNG_SPECS["720p30"].codecString,
      width: 1280,
      height: 720,
      bitrate: VIDEO_RUNG_SPECS["720p30"].targetBitrateBps,
    });
    expect(keyFlags).toEqual([true, false, true, true]);
    expect(closedFrames).toEqual([1, 2, 3, 4]);
    expect(encoderFlushed).toBeGreaterThanOrEqual(2);
    expect(encoderClosed).toBe(true);
    expect(fragments.length).toBe(4);
    expect(fragments.map((f) => f.hasKeyframe)).toEqual([
      true,
      false,
      true,
      true,
    ]);
  });

  it("closes VideoFrame in finally even when VideoEncoder.encode throws", async () => {
    let closed = false;
    const onError = vi.fn();
    let readCount = 0;

    const session = startBrowserVideoCapture({
      tier: "K2",
      stream: makeStream(),
      initialRung: "720p30",
      onFragment: () => undefined,
      onError,
      factories: {
        createTrackProcessor: () => ({
          readable: {
            getReader: () => ({
              read: async () => {
                readCount += 1;
                if (readCount === 1) {
                  return {
                    done: false,
                    value: {
                      timestamp: 0,
                      close: () => {
                        closed = true;
                      },
                    },
                  };
                }
                return { done: true };
              },
              cancel: async () => undefined,
            }),
          },
        }),
        createVideoEncoder: () => ({
          state: "configured",
          configure: () => undefined,
          encode: () => {
            throw new Error("encode crashed");
          },
          flush: async () => undefined,
          close: () => undefined,
        }),
      },
    });

    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    await session.stop();

    expect(closed).toBe(true);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError.mock.calls[0]?.[0]?.message).toContain("encode crashed");
  });

  it("rejects streams without a video track", () => {
    expect(() =>
      startBrowserVideoCapture({
        tier: "K2",
        stream: makeStream(false),
        onFragment: () => undefined,
      }),
    ).toThrow(/no active video track/);
  });
});
