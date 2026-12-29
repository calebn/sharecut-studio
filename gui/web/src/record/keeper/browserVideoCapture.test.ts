import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeCamera } from "../../test/fakeCamera";
import { fmp4Fragment, fmp4Init } from "../../test/fmp4Boxes";
import { startBrowserVideoCapture } from "./browserVideoCapture";
import { concatBytes } from "./fmp4";
import { VIDEO_RUNG_SPECS } from "./videoCapabilities";
import {
  type BrowserVideoFragment,
  DEFAULT_FRAGMENT_DURATION_MS,
  type MediaRecorderEventLike,
  type MediaRecorderLike,
  type MediaStreamLike,
  type MediaStreamTrackLike,
  type ReadableStreamReaderLike,
  type VideoEncoderChunkLike,
  type VideoEncoderConfigLike,
  type VideoEncoderInitLike,
  type VideoEncoderLike,
  type VideoFrameLike,
} from "./videoCaptureTypes";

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

    const init = fmp4Init();
    const chunks = [0, 1, 2].map((i) =>
      fmp4Fragment({ startSec: i * 2, durationSec: 2, fill: i + 1 }),
    );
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
                data: makeBlob(chunks[2] as Uint8Array),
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
    const first = concatBytes(init, chunks[0] as Uint8Array);
    const second = chunks[1] as Uint8Array;
    recorder.ondataavailable?.({ data: makeBlob(first, b0.promise) });
    recorder.ondataavailable?.({ data: makeBlob(second, b1.promise) });

    // Resolve chunk 1 first, before chunk 0!
    b1.resolve(second.slice().buffer);
    await Promise.resolve();
    await Promise.resolve();
    expect(fragments).toEqual([]);

    b0.resolve(first.slice().buffer);
    const stopPromise = session.stop();
    await session.stop(); // Idempotent stop check.
    await stopPromise;

    expect(recorder.stoppedCount).toBe(1);
    expect(fragments.map((f) => f.data)).toEqual(chunks);
    expect(fragments.map((f) => f.initData)).toEqual([init, init, init]);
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

  it("asks for a keyframe, and so a fragment, every fragment interval", () => {
    const asked: unknown[] = [];
    expect(() =>
      startBrowserVideoCapture({
        tier: "K3",
        stream: makeStream(),
        onFragment: () => undefined,
        factories: {
          isMediaRecorderTypeSupported: () => true,
          createMediaRecorder: (_stream, opts) => {
            asked.push(opts.videoKeyFrameIntervalDuration);
            throw new Error("enough");
          },
        },
      }),
    ).toThrow("enough");
    expect(asked).toEqual([DEFAULT_FRAGMENT_DURATION_MS]);
  });

  it("tracks rung updates via reconfigure and forwards recorder errors", async () => {
    let recorder!: MediaRecorderLike;
    const onError = vi.fn();

    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: { getVideoTracks: () => [fakeCamera(1920, 1080).track] },
      initialRung: "1080p30",
      onFragment: () => undefined,
      onError,
      factories: {
        isMediaRecorderTypeSupported: () => true,
        joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
        createMediaRecorder: (_stream, opts) => {
          const made = {
            state: "inactive",
            mimeType: opts.mimeType,
            ondataavailable: null,
            onerror: null,
            onstop: null as (() => void) | null,
            start: () => {
              made.state = "recording";
            },
            stop: () => {
              made.state = "inactive";
              made.onstop?.();
            },
          };
          recorder = made;
          return made;
        },
      },
    });

    await session.reconfigure("720p30", async () => undefined);
    expect(session.currentRung()).toBe("720p30");

    recorder.onerror?.(new Error("recorder hardware lost"));
    recorder.onstop?.();
    expect(onError).toHaveBeenCalledTimes(1);
    await session.stop();
  });

  function recordBlobs(blobs: readonly Uint8Array[]) {
    let recorder!: MediaRecorderLike;
    const fragments: BrowserVideoFragment[] = [];
    const onError = vi.fn();
    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: makeStream(),
      onFragment: (frag) => {
        fragments.push(frag);
      },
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
    for (const blob of blobs) {
      recorder.ondataavailable?.({
        data: makeBlob(blob),
        timecode: 2_000,
      });
    }
    return session.stop().then(() => ({ fragments, onError }));
  }

  it("times each fragment from its boxes and never counts the header as media", async () => {
    const init = fmp4Init();
    const a = fmp4Fragment({ startSec: 0, durationSec: 5.05 });
    const b = fmp4Fragment({ startSec: 5.05, durationSec: 5.05 });
    const c = fmp4Fragment({
      startSec: 10.1,
      durationSec: 0.9,
      defaultDuration: true,
    });

    const { fragments, onError } = await recordBlobs([init, a, b, c]);

    expect(onError).not.toHaveBeenCalled();
    expect(fragments.map((f) => f.durationSec)).toEqual([5.05, 5.05, 0.9]);
    expect(fragments.map((f) => f.ptsSec)).toEqual([5.05, 10.1, 11]);
    expect(fragments.map((f) => f.initData)).toEqual([init, init, init]);
  });

  it("emits whole boxes when blobs split them", async () => {
    const init = fmp4Init();
    const a = fmp4Fragment({ startSec: 3, durationSec: 2 });
    const b = fmp4Fragment({ startSec: 5, durationSec: 2, fill: 7 });
    const all = concatBytes(init, a, b);

    const { fragments } = await recordBlobs([
      all.slice(0, 11),
      all.slice(11, init.length + 30),
      all.slice(init.length + 30, all.length - 3),
      all.slice(all.length - 3),
    ]);

    expect(fragments.map((f) => f.data)).toEqual([a, b]);
    expect(fragments.map((f) => f.ptsSec)).toEqual([2, 4]);
  });

  it("reports a recording that is not fragmented MP4", async () => {
    const { fragments, onError } = await recordBlobs([
      new Uint8Array([0, 0, 0, 9, 109, 100, 97, 116, 1]),
    ]);

    expect(fragments).toEqual([]);
    expect(onError).toHaveBeenCalledTimes(1);
  });
});

describe("startBrowserVideoCapture with the sync sound (K3)", () => {
  type FakeRecorder = MediaRecorderLike & {
    readonly tracks: unknown;
    readonly bitrate: number | undefined;
  };
  const soundTrack = { id: "sound" } as unknown as MediaStreamTrack;

  function start(options: {
    readonly supports: (mime: string) => boolean;
    readonly mimeType?: string;
    readonly failsAtStart?: boolean;
    readonly isRunning?: () => boolean;
    readonly neverStops?: boolean;
    readonly camera?: MediaStreamTrackLike;
    readonly saved?: Promise<void>;
  }) {
    const { camera: track } = options;
    const made: FakeRecorder[] = [];
    const close = vi.fn();
    const onError = vi.fn();
    const onSoundStalled = vi.fn();
    const fragments: BrowserVideoFragment[] = [];
    const isRunning = options.isRunning ?? (() => true);
    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: track ? { getVideoTracks: () => [track] } : makeStream(),
      sound: { track: soundTrack, close, isRunning },
      onSoundStalled,
      mimeType: options.mimeType ?? "video/mp4;codecs=avc1.640028",
      onFragment: (fragment) => {
        fragments.push(fragment);
        return options.saved;
      },
      onError,
      factories: {
        isMediaRecorderTypeSupported: options.supports,
        joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
        createMediaRecorder: (stream, opts) => {
          const recorder = {
            state: "inactive",
            mimeType: opts.mimeType,
            bitrate: opts.audioBitsPerSecond,
            tracks: stream.getVideoTracks(),
            ondataavailable: null,
            onerror: null,
            onstop: null as (() => void) | null,
            start: () => {
              if (options.failsAtStart && opts.audioBitsPerSecond) {
                throw new Error("no encoder");
              }
              recorder.state = "recording";
            },
            stop: () => {
              recorder.state = "inactive";
              if (!options.neverStops) recorder.onstop?.();
            },
          };
          made.push(recorder);
          return recorder;
        },
      },
    });
    const send = (bytes: Uint8Array, from = made.at(-1), timeStamp?: number) =>
      from?.ondataavailable?.({ data: makeBlob(bytes), timeStamp });
    return { session, made, close, onError, onSoundStalled, fragments, send };
  }

  const camera = { id: "cam-video-1" };
  const opus = 'video/mp4;codecs="avc1.640028,opus"';
  const aac = 'video/mp4;codecs="avc1.640028,mp4a.40.2"';

  it.each([
    ["Opus where there is a choice", () => true, opus],
    ["AAC without Opus", (mime: string) => !mime.includes("opus"), aac],
  ])("records both tracks, %s", async (_name, supports, mimeType) => {
    const { session, made, close } = start({ supports });
    expect(made).toHaveLength(1);
    expect(made[0]).toMatchObject({ mimeType, bitrate: 64_000 });
    expect(made[0]?.tracks).toEqual([camera, soundTrack]);
    expect(close).not.toHaveBeenCalled();
    await session.stop();
    expect(close).toHaveBeenCalledTimes(1);
  });

  it("records the picture alone where neither sound codec works", () => {
    const { made } = start({ supports: (mime) => !mime.includes(",") });
    expect(made).toHaveLength(1);
    expect(made[0]).toMatchObject({
      mimeType: "video/mp4;codecs=avc1.640028",
      bitrate: undefined,
      tracks: [camera],
    });
  });

  it("goes on with the picture alone when the recorder with sound fails", async () => {
    const thrown = start({ supports: () => true, failsAtStart: true });
    expect(thrown.made.map((r) => r.tracks)).toEqual([
      [camera, soundTrack],
      [camera],
    ]);
    expect(thrown.made[1]?.state).toBe("recording");

    const { made, session, send, fragments, onError } = start({
      supports: () => true,
    });
    const [first] = made;
    first?.onerror?.(new Error("EncodingError"));
    first?.onstop?.();
    expect(made[1]).toMatchObject({ state: "recording", tracks: [camera] });
    send(new Uint8Array([1, 2, 3]), first);
    send(
      concatBytes(fmp4Init(), fmp4Fragment({ startSec: 0, durationSec: 2 })),
    );
    await session.stop();
    expect(onError).not.toHaveBeenCalled();
    expect(fragments).toHaveLength(1);
  });

  it("reports a failure once video has come", () => {
    const { made, send, onError } = start({ supports: () => true });
    send(fmp4Init({ sound: true }));
    made[0]?.onerror?.(new Error("lost"));
    made[0]?.onstop?.();
    expect(made).toHaveLength(1);
    expect(onError).toHaveBeenCalledTimes(1);
  });

  describe("whose sound stops coming", () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });
    afterEach(() => {
      vi.useRealTimers();
    });
    const fragment = (startSec: number) =>
      fmp4Fragment({ startSec, durationSec: 2 });

    it("tells once when its context doesn't run for four seconds", async () => {
      let running = true;
      const { send, onSoundStalled } = start({
        supports: () => true,
        isRunning: () => running,
      });
      send(concatBytes(fmp4Init({ sound: true }), fragment(0)));
      running = false;
      await vi.advanceTimersByTimeAsync(3500);
      running = true;
      await vi.advanceTimersByTimeAsync(1000);
      running = false;
      await vi.advanceTimersByTimeAsync(3900);
      expect(onSoundStalled).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(5000);
      expect(onSoundStalled).toHaveBeenCalledTimes(1);
    });

    it.each([
      ["is slow to start", [5000, 14_000, 18_000]],
      ["has its first picture two fragments after the header", [2100, 8200]],
      ["holds one fragment back", [2100, 4200, 16_000, 18_100]],
    ])("waits for a recorder that %s", async (_, sendAtMs) => {
      const { send, onSoundStalled } = start({ supports: () => true });
      let nowMs = 0;
      for (const [n, atMs] of sendAtMs.entries()) {
        await vi.advanceTimersByTimeAsync(atMs - nowMs);
        nowMs = atMs;
        send(n ? fragment(2 * n - 2) : fmp4Init({ sound: true }));
      }
      await vi.advanceTimersByTimeAsync(15_000);
      expect(onSoundStalled).not.toHaveBeenCalled();
    });

    it("isn't misled by a disk that is slower than the recorder", async () => {
      let isSaved = () => undefined as void;
      const { send, onSoundStalled, fragments, session } = start({
        supports: () => true,
        saved: new Promise((resolve) => {
          isSaved = resolve;
        }),
      });
      send(fmp4Init({ sound: true }));
      for (const at of [0, 2, 4, 6, 8, 10, 12, 14, 16, 18]) {
        await vi.advanceTimersByTimeAsync(2000);
        send(fragment(at));
      }
      expect(fragments).toHaveLength(1);
      expect(onSoundStalled).not.toHaveBeenCalled();
      isSaved();
      await session.stop();
      expect(fragments).toHaveLength(10);
    });

    it.each([
      ["nothing comes", []],
      ["only the header comes", [fmp4Init({ sound: true })]],
      [
        "nothing more comes",
        [concatBytes(fmp4Init({ sound: true }), fragment(0))],
      ],
    ])("tells once when %s for eight fragments", async (_, sent) => {
      const { send, onSoundStalled } = start({ supports: () => true });
      for (const bytes of sent) send(bytes);
      // A recorder with nothing to give can send blobs without a byte.
      const empty = setInterval(() => send(new Uint8Array(0)), 2000);
      await vi.advanceTimersByTimeAsync(15_900);
      expect(onSoundStalled).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(20_000);
      clearInterval(empty);
      expect(onSoundStalled).toHaveBeenCalledTimes(1);
    });

    it("waits for a camera that gives no pictures for now", async () => {
      const paused = { id: "phone", muted: false };
      let running = true;
      const { send, onSoundStalled } = start({
        supports: () => true,
        isRunning: () => running,
        camera: paused,
      });
      send(concatBytes(fmp4Init({ sound: true }), fragment(0)));
      await vi.advanceTimersByTimeAsync(14_000);
      paused.muted = true;
      running = false;
      await vi.advanceTimersByTimeAsync(30_000);
      expect(onSoundStalled).not.toHaveBeenCalled();
      // The phone call is over: the camera is back, and its sound is not.
      paused.muted = false;
      await vi.advanceTimersByTimeAsync(3500);
      expect(onSoundStalled).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(500);
      expect(onSoundStalled).toHaveBeenCalledTimes(1);
    });

    it("says nothing without a sound track, once stopped or once the camera ended", async () => {
      const alone = start({
        supports: (mime) => !mime.includes(","),
        isRunning: () => false,
      });
      const stopped = start({ supports: () => true, isRunning: () => false });
      await stopped.session.stop();
      const ended = start({ supports: () => true, isRunning: () => false });
      (ended.made[0] as { state: string }).state = "inactive";
      const failed = start({ supports: () => true, isRunning: () => false });
      failed.made[0]?.onerror?.(new Error("EncodingError"));
      await vi.advanceTimersByTimeAsync(40_000);
      for (const { onSoundStalled } of [alone, stopped, ended, failed]) {
        expect(onSoundStalled).not.toHaveBeenCalled();
      }
    });

    it.each([
      ["3 s for one whose sound stopped", 4000, 3000, {}],
      ["3 s for one whose sound just stopped", 0, 3000, {}],
      [
        "3 s for one whose camera is in a phone call",
        0,
        3000,
        { isRunning: (): boolean => true, camera: { muted: true } },
      ],
      [
        "10 s for any other, which may be busy",
        4000,
        10_000,
        { isRunning: (): boolean => true },
      ],
    ])("waits at most %s to stop", async (_, afterMs, waitMs, more) => {
      const { session, close } = start({
        supports: () => true,
        isRunning: () => false,
        neverStops: true,
        ...more,
      });
      await vi.advanceTimersByTimeAsync(afterMs);
      const stopped = session.stop();
      await vi.advanceTimersByTimeAsync(waitMs - 100);
      expect(close).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(100);
      await stopped;
      expect(close).toHaveBeenCalledTimes(1);
    });

    it.each([
      ["leaves out the pictures of a sound that never came", true, 0],
      ["keeps the pictures of a sound that stopped", false, 1],
    ])("%s", async (_, runs, kept) => {
      const { send, session, onSoundStalled, fragments } = start({
        supports: () => true,
        isRunning: () => runs,
      });
      await vi.advanceTimersByTimeAsync(17_000);
      expect(onSoundStalled).toHaveBeenCalledTimes(1);
      // What Chromium kept comes with the stop.
      send(concatBytes(fmp4Init({ sound: true }), fragment(0)));
      await session.stop();
      expect(fragments).toHaveLength(kept);
    });
  });

  it.each([
    ["the blob's own time", 12_300, 0.3],
    ["the page's when the blob's is from another clock", 1.7e12, 0.6],
    ["the page's when the blob's is from before the start", 9000, 0.6],
  ])("takes the first picture's delay from %s", async (_, timeStamp, delay) => {
    const now = vi.spyOn(performance, "now").mockReturnValue(10_000);
    const { session, made, send, fragments } = start({ supports: () => true });
    now.mockReturnValue(12_600);
    const first = fmp4Fragment({ startSec: 0, durationSec: 2 });
    send(concatBytes(fmp4Init({ sound: true }), first), made[0], timeStamp);
    await session.stop();
    now.mockRestore();
    expect(fragments.map((f) => f.startDelaySec)).toEqual([delay]);
  });

  it.each([
    ["keeps a fragment until its next keyframe, as Chromium does", 14_100, 0.1],
    ["keeps one a little longer than its slice", 13_980, 0],
    ["is late by another one", 16_100, 0.1],
    ["gives everything, but the camera took more than a second", 13_300, 1],
    ["gives everything and the camera took a moment", 12_300, 0.3],
  ])(
    "tells how long the camera took when the recorder %s",
    async (_why, at, delay) => {
      const now = vi.spyOn(performance, "now").mockReturnValue(10_000);
      const { session, send, fragments } = start({ supports: () => true });
      now.mockReturnValue(at);
      send(
        concatBytes(
          fmp4Init({ sound: true }),
          fmp4Fragment({ startSec: 0, durationSec: 2 }),
        ),
      );
      await session.stop();
      now.mockRestore();
      expect(fragments.map((f) => f.startDelaySec)).toEqual([delay]);
    },
  );

  it("counts the whole wait for a camera that gave no pictures yet", async () => {
    const now = vi.spyOn(performance, "now").mockReturnValue(10_000);
    let unmute = (_event: { timeStamp: number }) => undefined as void;
    const { session, send, fragments } = start({
      supports: () => true,
      camera: {
        muted: true,
        addEventListener: (_type, listener) => {
          unmute = listener;
        },
      },
    });
    // The page hears of it late.
    now.mockReturnValue(34_000);
    unmute({ timeStamp: 33_000 });
    now.mockReturnValue(35_250);
    send(
      concatBytes(
        fmp4Init({ sound: true }),
        fmp4Fragment({ startSec: 0, durationSec: 2 }),
      ),
    );
    await session.stop();
    now.mockRestore();
    expect(fragments.map((f) => f.startDelaySec)).toEqual([23.25]);
  });

  it("tells how long the first picture took to come", async () => {
    const now = vi.spyOn(performance, "now").mockReturnValue(10_000);
    const { session, send, fragments } = start({ supports: () => true });
    // Four seconds of video, 4.25 s after the recorder was started.
    now.mockReturnValue(14_250);
    send(
      concatBytes(
        fmp4Init({ sound: true }),
        fmp4Fragment({ startSec: 0.1, durationSec: 2 }),
        fmp4Fragment({ startSec: 2.1, durationSec: 2 }),
      ),
    );
    now.mockReturnValue(16_900);
    send(fmp4Fragment({ startSec: 4.1, durationSec: 2 }));
    await session.stop();
    now.mockRestore();
    expect(fragments.map((f) => f.startDelaySec)).toEqual([
      0.25,
      undefined,
      undefined,
    ]);
  });
});

describe("startBrowserVideoCapture with a picture that gets smaller", () => {
  afterEach(() => vi.useRealTimers());

  function start(
    options: {
      readonly size?: readonly [number, number];
      readonly flaws?: { stays?: boolean; hangs?: boolean };
      /** Without it the picture is recorded alone. */
      readonly silent?: boolean;
      readonly failsFrom?: number;
      readonly neverStops?: boolean;
      readonly camera?: ReturnType<typeof fakeCamera>;
    } = {},
  ) {
    vi.useFakeTimers();
    const [width, height] = options.size ?? [1920, 1080];
    const camera = options.camera ?? fakeCamera(width, height, options.flaws);
    const sound = {
      track: { id: "sound" } as unknown as MediaStreamTrack,
      close: vi.fn(),
      isRunning: () => true,
    };
    const log: string[] = [];
    const fragments: BrowserVideoFragment[] = [];
    const recorders: {
      readonly ids: unknown[];
      readonly bitrate: number | undefined;
      readonly send: (bytes: Uint8Array) => void;
      readonly fail: (last?: Uint8Array) => void;
    }[] = [];
    const onError = vi.fn();
    const onSmallerFailed = vi.fn();
    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: { getVideoTracks: () => [camera.track] },
      sound: options.silent ? null : sound,
      onSmallerFailed,
      mimeType: "video/mp4;codecs=avc1.640028",
      onFragment: (fragment) => {
        fragments.push(fragment);
        log.push(`fragment to ${String(fragment.ptsSec)}`);
      },
      onError,
      factories: {
        isMediaRecorderTypeSupported: () => true,
        joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
        createMediaRecorder: (stream, opts) => {
          const n = recorders.length;
          let sent = false;
          const recorder: MediaRecorderLike & { state: string } = {
            state: "inactive",
            ondataavailable: null,
            onerror: null,
            onstop: null,
            start: () => {
              if (n >= (options.failsFrom ?? Infinity)) throw new Error("no");
              recorder.state = "recording";
              log.push(`start ${String(n)}`);
            },
            stop: () => {
              recorder.state = "inactive";
              log.push(`stop ${String(n)}`);
              // A recorder gives its last piece a while after it was told to stop.
              setTimeout(() => {
                if (options.neverStops) return;
                const tail = fmp4Fragment({ startSec: 2, durationSec: 2 });
                recorder.ondataavailable?.({
                  data: makeBlob(sent ? tail : piece),
                });
                recorder.onstop?.();
              }, 300);
            },
          };
          recorders.push({
            ids: stream.getVideoTracks().map(({ id }) => id),
            bitrate: opts.videoBitsPerSecond,
            send: (bytes) => {
              sent = true;
              recorder.ondataavailable?.({ data: makeBlob(bytes) });
            },
            fail: (last) => {
              recorder.state = "inactive";
              recorder.onerror?.(new Event("error"));
              if (last) recorder.ondataavailable?.({ data: makeBlob(last) });
              recorder.onstop?.();
            },
          });
          return recorder;
        },
      },
    });
    return {
      session,
      camera,
      sound,
      log,
      fragments,
      recorders,
      onError,
      onSmallerFailed,
    };
  }

  const piece = concatBytes(
    fmp4Init({ sound: true }),
    fmp4Fragment({ startSec: 0, durationSec: 2 }),
  );

  it("changes recorders in one go, with the same sound, and keeps the order", async () => {
    const { session, camera, sound, log, fragments, recorders } = start();
    await vi.advanceTimersByTimeAsync(2000);
    const stepped = session.reconfigure("720p30", async () => {
      log.push("between");
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(log).toEqual(["start 0", "start 1", "stop 0"]);
    expect(camera.copies).toEqual([
      { size: [1280, 720], fps: 30, stopped: false },
    ]);
    expect(recorders.map(({ ids }) => ids)).toEqual([
      ["camera", "sound"],
      ["copy-1", "sound"],
    ]);
    expect(recorders[1]?.bitrate).toBe(
      VIDEO_RUNG_SPECS["720p30"].targetBitrateBps,
    );
    await vi.advanceTimersByTimeAsync(300);
    await stepped;
    await vi.advanceTimersByTimeAsync(1700);
    recorders[1]?.send(piece);
    await vi.advanceTimersByTimeAsync(0);
    expect(log.slice(3)).toEqual(["fragment to 2", "between", "fragment to 4"]);
    expect(fragments[1]?.startDelaySec).toBe(0);
    expect(session.currentRung()).toBe("720p30");
    expect(sound.close).not.toHaveBeenCalled();
    const stopped = session.stop();
    await vi.advanceTimersByTimeAsync(300);
    await stopped;
    expect(sound.close).toHaveBeenCalledTimes(1);
    expect(camera.copies[0]?.stopped).toBe(true);
  });

  it.each([
    ["with sound", false, 300],
    ["with sound", false, 900],
    ["without sound", true, 300],
    ["without sound", true, 900],
  ])(
    "takes an encoder that is late after a step for no hole, %s",
    async (_name, silent, lateMs) => {
      const { session, fragments, recorders } = start({ silent });
      await vi.advanceTimersByTimeAsync(2000);
      recorders[0]?.send(piece);
      await vi.advanceTimersByTimeAsync(2000);
      const stepped = session.reconfigure("720p30", async () => undefined);
      await vi.advanceTimersByTimeAsync(300);
      await stepped;
      await vi.advanceTimersByTimeAsync(1700 + lateMs);
      recorders[1]?.send(piece);
      await vi.advanceTimersByTimeAsync(0);
      expect(fragments.map(({ ptsSec }) => ptsSec)).toEqual([2, 4, 6]);
      expect(fragments.map((each) => each.startDelaySec)).toEqual([
        0,
        undefined,
        0,
      ]);
    },
  );

  it("counts a camera that gives no pictures at a step as a hole", async () => {
    const { session, camera, fragments, recorders } = start();
    await vi.advanceTimersByTimeAsync(2000);
    recorders[0]?.send(piece);
    await vi.advanceTimersByTimeAsync(2000);
    camera.flaws.muted = true;
    const stepped = session.reconfigure("720p30", async () => undefined);
    await vi.advanceTimersByTimeAsync(4000);
    camera.unmute();
    await vi.advanceTimersByTimeAsync(2700);
    await stepped;
    recorders[1]?.send(piece);
    await vi.advanceTimersByTimeAsync(0);
    expect(fragments[2]?.startDelaySec).toBeCloseTo(4, 3);
  });

  it("asks for the whole picture when the smaller one's recorder fails", async () => {
    const { session, recorders, onError, onSmallerFailed } = start();
    await vi.advanceTimersByTimeAsync(2000);
    const stepped = session.reconfigure("720p30", async () => undefined);
    await vi.advanceTimersByTimeAsync(0);
    recorders[1]?.fail();
    expect(onSmallerFailed).toHaveBeenCalledTimes(1);
    expect(onError).not.toHaveBeenCalled();
    expect(recorders).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(300);
    await stepped;
  });

  it("asks for it too when the smaller one fails later, and keeps its last piece", async () => {
    const { session, recorders, fragments, onError, onSmallerFailed } = start();
    await vi.advanceTimersByTimeAsync(2000);
    const stepped = session.reconfigure("720p30", async () => undefined);
    await vi.advanceTimersByTimeAsync(300);
    await stepped;
    recorders[1]?.send(piece);
    recorders[1]?.fail(fmp4Fragment({ startSec: 2, durationSec: 1 }));
    await vi.advanceTimersByTimeAsync(0);
    expect(fragments.map(({ ptsSec }) => ptsSec)).toEqual([2, 4, 5]);
    expect(onSmallerFailed).toHaveBeenCalledTimes(1);
    expect(onError).not.toHaveBeenCalled();
  });

  it("says nothing of a recorder that fails as the next one takes over", async () => {
    const { session, recorders, onError, onSmallerFailed } = start();
    await vi.advanceTimersByTimeAsync(2000);
    const stepped = session.reconfigure("720p30", async () => undefined);
    await vi.advanceTimersByTimeAsync(0);
    recorders[0]?.fail(piece);
    await stepped;
    expect(onError).not.toHaveBeenCalled();
    expect(onSmallerFailed).not.toHaveBeenCalled();
  });

  it.each([
    ["of a camera that ran before has none", true, 0],
    ["of a camera that was just turned on has one", false, 0.6],
  ])("a start %s", async (_name, ranBefore, delaySec) => {
    const camera = fakeCamera(1920, 1080);
    const first = start({ camera });
    await vi.advanceTimersByTimeAsync(2000);
    first.recorders[0]?.send(piece);
    const stopped = first.session.stop();
    await vi.advanceTimersByTimeAsync(300);
    await stopped;
    const again = start(ranBefore ? { camera } : {});
    await vi.advanceTimersByTimeAsync(2600);
    again.recorders[0]?.send(piece);
    await vi.advanceTimersByTimeAsync(0);
    expect(again.fragments[0]?.startDelaySec).toBeCloseTo(delaySec, 3);
  });

  it("keeps the sound for the next step when one doesn't start", async () => {
    const options = { failsFrom: 1 };
    const { session, recorders } = start(options);
    const between = async () => undefined;
    await expect(session.reconfigure("720p30", between)).rejects.toThrow();
    options.failsFrom = Infinity;
    const stepped = session.reconfigure("360p30", between);
    await vi.advanceTimersByTimeAsync(300);
    await stepped;
    expect(recorders.at(-1)?.ids).toEqual(["copy-2", "sound"]);
  });

  it("gives up a copy that doesn't get smaller in time", async () => {
    const { session, camera, log } = start({ flaws: { hangs: true } });
    const stepped = expect(
      session.reconfigure("720p30", async () => undefined),
    ).rejects.toThrow("in time");
    await vi.advanceTimersByTimeAsync(3000);
    await stepped;
    expect(camera.copies[0]?.stopped).toBe(true);
    expect(log).toEqual(["start 0"]);
  });

  it("keeps an upright picture upright", async () => {
    const { session, camera } = start({ size: [1080, 1920] });
    void session.reconfigure("360p30", async () => undefined);
    await vi.advanceTimersByTimeAsync(0);
    expect(camera.copies[0]?.size).toEqual([360, 640]);
  });

  it.each([
    ["the browser keeps the size", { flaws: { stays: true } }],
    ["the new recorder doesn't start", { failsFrom: 1 }],
  ])("records on as it did when %s", async (_name, options) => {
    const { session, camera, log, recorders, fragments } = start(options);
    const between = vi.fn(async () => undefined);
    await expect(session.reconfigure("720p30", between)).rejects.toThrow();
    expect(between).not.toHaveBeenCalled();
    expect(session.currentRung()).toBe("1080p30");
    expect(camera.copies[0]?.stopped).toBe(true);
    expect(log).toEqual(["start 0"]);
    recorders[0]?.send(piece);
    await vi.advanceTimersByTimeAsync(0);
    expect(fragments).toHaveLength(1);
  });

  it("drops what a recorder that hung gives after the next one took over", async () => {
    const { session, recorders, fragments } = start({ neverStops: true });
    const stepped = session.reconfigure("720p30", async () => undefined);
    await vi.advanceTimersByTimeAsync(10_000);
    await stepped;
    recorders[0]?.send(piece);
    await vi.advanceTimersByTimeAsync(0);
    expect(fragments).toEqual([]);
  });

  it("makes no other recorder once it was stopped", async () => {
    const { session, camera, recorders } = start();
    const stepped = session.reconfigure("720p30", async () => undefined);
    const stopped = session.stop();
    await vi.advanceTimersByTimeAsync(300);
    await Promise.all([stepped, stopped]);
    expect(recorders).toHaveLength(1);
    expect(camera.copies[0]?.stopped).toBe(true);
  });

  it("tells when the file between the two can't be saved", async () => {
    const { session, onError } = start();
    const stepped = session.reconfigure("720p30", async () => {
      throw new Error("no disk");
    });
    await vi.advanceTimersByTimeAsync(300);
    await stepped;
    expect(onError).toHaveBeenCalledWith(new Error("no disk"));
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

    const between = vi.fn(async () => undefined);
    await session.reconfigure("720p30", between);
    expect(between).toHaveBeenCalledTimes(1);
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
