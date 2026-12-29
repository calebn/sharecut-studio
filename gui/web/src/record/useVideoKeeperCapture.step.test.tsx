import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import type {
  MediaRecorderLike,
  MediaStreamTrackLike,
} from "./keeper/browserVideoCapture";
import { concatBytes } from "./keeper/fmp4";
import { VIDEO_RUNG_SPECS } from "./keeper/videoCapabilities";
import type { VideoWriterSink } from "./keeper/videoKeeperRuntime";
import { useVideoKeeperCapture } from "./useVideoKeeperCapture";
import type { VideoPreflightBrowserAdapter } from "./videoPreflight";

const PIECE_SEC = 2;
const nowSec = () => performance.now() / 1000;
const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

const adapter: VideoPreflightBrowserAdapter = {
  isNativeApp: () => false,
  isMediaRecorderTypeSupported: (mime) => mime.startsWith("video/mp4"),
  probeOpfsWritable: async () => true,
  estimateStorage: async () => ({ quota: 2 ** 35, usage: 0 }),
  persistStorage: async () => true,
};

/** What a test sets, or draws for each call. */
type Flaws = {
  copyTakesMs: () => number;
  /** Whether a recorder of a picture this wide fails, once it was started. */
  fails: (width: number) => boolean;
  stopTakesMs: () => number;
  writeTakesMs: () => number;
};

type Piece = { readonly atSec: number; readonly durationSec: number };
type File = { readonly startSec: number; readonly pieces: number[] };
type FakeRecorder = MediaRecorderLike & {
  readonly width: number;
  readonly bitrate: number | undefined;
  readonly end: () => void;
};

/** A page, a camera and a disk that take their time, at a clock that the timers move. */
function openPage(over: Partial<Flaws> = {}) {
  const flaws: Flaws = {
    copyTakesMs: () => 50,
    fails: () => false,
    stopTakesMs: () => 100,
    writeTakesMs: () => 5,
    ...over,
  };
  let sounds = 0;
  vi.stubGlobal(
    "AudioContext",
    class {
      state = "suspended";
      createMediaStreamDestination = () => ({
        stream: { getAudioTracks: () => [{ enabled: true }] },
      });
      createConstantSource = () => ({
        offset: { value: 1 },
        connect: () => undefined,
        start: () => undefined,
      });
      resume = async () => {
        this.state = "running";
        sounds += 1;
      };
      close = async () => {
        sounds -= 1;
      };
    },
  );

  const copies = new Set<MediaStreamTrackLike>();
  const makeTrack = (size: [number, number]): MediaStreamTrackLike => {
    let [width, height] = size;
    const track: MediaStreamTrackLike = {
      getSettings: () => ({ width, height }),
      clone: () => {
        const copy = makeTrack([width, height]);
        copies.add(copy);
        return copy;
      },
      applyConstraints: async (picture) => {
        await wait(flaws.copyTakesMs());
        ({ width, height } = picture);
      },
      stop: () => copies.delete(track),
    };
    return track;
  };
  const camera = makeTrack([1920, 1080]);
  const mediaStream = { getVideoTracks: () => [camera] };

  const pieces: Piece[] = [];
  const recorders: FakeRecorder[] = [];
  const makeRecorder = (
    track: MediaStreamTrackLike | undefined,
    bitrate: number | undefined,
  ): FakeRecorder => {
    const width = track?.getSettings?.().width ?? 0;
    let state = "inactive";
    let startSec = 0;
    let saidSec = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const say = (toSec: number) => {
      const durationSec = toSec - saidSec;
      const bytes = fmp4Fragment({ startSec: saidSec, durationSec });
      new DataView(bytes.buffer).setUint32(bytes.length - 4, pieces.length);
      const data = saidSec === 0 ? concatBytes(fmp4Init(), bytes) : bytes;
      pieces.push({ atSec: startSec + saidSec, durationSec });
      saidSec = toSec;
      recorder.ondataavailable?.({
        data: {
          size: data.length,
          arrayBuffer: async () => data.slice().buffer,
        },
      });
    };
    const next = () => {
      const atMs = (startSec + saidSec + PIECE_SEC) * 1000;
      timer = setTimeout(() => {
        say(saidSec + PIECE_SEC);
        next();
      }, atMs - performance.now());
    };
    const recorder: FakeRecorder = {
      width,
      bitrate,
      get state() {
        return state;
      },
      ondataavailable: null,
      onerror: null,
      onstop: null,
      start: () => {
        state = "recording";
        startSec = nowSec();
        if (!flaws.fails(width)) return next();
        timer = setTimeout(() => {
          state = "inactive";
          recorder.onerror?.(new Event("error"));
          recorder.onstop?.();
        }, 20);
      },
      stop: () => recorder.end(),
      end: () => {
        if (state === "inactive") return;
        state = "inactive";
        clearTimeout(timer);
        const lengthSec = nowSec() - startSec;
        setTimeout(() => {
          if (flaws.fails(width)) return recorder.onstop?.();
          while (lengthSec - saidSec > 0.01) {
            say(Math.min(lengthSec, saidSec + PIECE_SEC));
          }
          recorder.onstop?.();
        }, flaws.stopTakesMs());
      },
    };
    recorders.push(recorder);
    return recorder;
  };

  const files = new Map<number, File>();
  const writer: VideoWriterSink = {
    open: () => wait(flaws.writeTakesMs()).then(() => undefined),
    opened: (_take, { segmentIndex, startSec }) => {
      files.set(segmentIndex, { startSec, pieces: [] });
    },
    append: async (index, bytes) => {
      await wait(flaws.writeTakesMs());
      const last = new DataView(bytes.buffer, bytes.byteOffset);
      files.get(index)?.pieces.push(last.getUint32(bytes.length - 4));
    },
    flush: async () => undefined,
    finish: () => undefined,
    read: async () => new Uint8Array(0),
  };

  const { result, rerender, unmount } = renderHook(
    ({ stream }: { stream: typeof mediaStream | null }) =>
      useVideoKeeperCapture({
        enabled: true,
        cameraGranted: true,
        adapter,
        writer,
        mediaStream: stream,
        takeClockSec: nowSec,
        captureFactories: {
          isMediaRecorderTypeSupported: (mime) => mime.startsWith("video/mp4"),
          joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
          createMediaRecorder: (stream, { videoBitsPerSecond }) =>
            makeRecorder(stream.getVideoTracks()[0], videoBitsPerSecond),
        },
      }),
    { initialProps: { stream: mediaStream as typeof mediaStream | null } },
  );
  const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
  /** Until *step* is over, which it must be in half a minute. */
  const run = async <T,>(step: () => Promise<T>): Promise<T> => {
    let done: { value: T } | null = null;
    act(() => {
      void step().then((value) => {
        done = { value };
      });
    });
    for (let i = 0; i < 600 && !done; i += 1) await pass(50);
    if (!done) throw new Error("It never ended");
    return (done as { value: T }).value;
  };
  return {
    result,
    pass,
    recorders,
    files,
    start: () => run(() => result.current.startRecording()),
    stop: () => run(() => result.current.stopRecording()),
    step: (mayEnd = false) =>
      run(() => result.current.stepDown("busy", mayEnd)),
    loseCamera: () => {
      for (const recorder of recorders) recorder.end();
      rerender({ stream: null });
    },
    findCamera: () => rerender({ stream: mediaStream }),
    /** Leaves the page, and tells what is wrong with what it recorded. */
    leave: async () => {
      unmount();
      await pass(70_000);
      const saved = [...files.values()].flatMap((file) => file.pieces);
      const misplacedSec = [...files.values()].flatMap((file) => {
        const first = pieces[file.pieces[0] ?? -1];
        return first ? [Math.abs(file.startSec - first.atSec)] : [];
      });
      return {
        saved,
        made: pieces
          .map((_, index) => index)
          .sort((a, b) => (pieces[a]?.atSec ?? 0) - (pieces[b]?.atSec ?? 0)),
        misplacedSec: Math.max(0, ...misplacedSec),
        left: {
          copies: copies.size,
          recorders: recorders.filter((r) => r.state !== "inactive").length,
          sounds,
          timers: vi.getTimerCount(),
        },
      };
    },
  };
}

const NOTHING_LEFT = { copies: 0, recorders: 0, sounds: 0, timers: 0 };
const bitrateOf = (rung: "1080p30" | "720p30") =>
  VIDEO_RUNG_SPECS[rung].targetBitrateBps;

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useVideoKeeperCapture on a computer that can't keep up", () => {
  it("records on, and ends only when it may, where no smaller picture works", async () => {
    const page = openPage({ copyTakesMs: () => 60_000 });
    await page.start();
    await page.pass(5000);
    expect(await page.step()).toBe(false);
    expect(page.result.current.status).toMatchObject({
      rung: "1080p30",
      load: null,
      videoStopped: false,
    });
    expect(page.recorders).toHaveLength(1);
    await page.pass(5000);
    expect(await page.step(true)).toBe(true);
    expect(page.result.current.status).toMatchObject({
      videoStopped: true,
      load: { rung: "audio-only", reason: "busy" },
    });
    await page.pass(60_000);
    const { saved, made, left } = await page.leave();
    expect(saved).toEqual(made);
    expect(left).toEqual(NOTHING_LEFT);
  });

  it("goes back to the whole picture for the take when the smaller one's recorder fails", async () => {
    const page = openPage({ fails: (width) => width < 1920 });
    await page.start();
    await page.pass(5000);
    await page.step();
    await page.pass(5000);
    expect(page.recorders.map(({ width }) => width)).toEqual([
      1920, 1280, 1920,
    ]);
    expect(page.result.current).toMatchObject({
      error: null,
      status: { phase: "recording", rung: "1080p30", load: null },
    });
    expect(await page.step()).toBe(false);
    await page.stop();
    await page.start();
    await page.pass(3000);
    expect(page.recorders.map(({ width }) => width)).toEqual([
      1920, 1280, 1920, 1920,
    ]);
    const { saved, made, misplacedSec, left } = await page.leave();
    expect(saved).toEqual(made);
    expect(misplacedSec).toBeLessThan(0.1);
    expect(left).toEqual(NOTHING_LEFT);
  });

  it("says in the usual words that no recorder works any more", async () => {
    let broken = false;
    const page = openPage({ fails: () => broken });
    await page.start();
    await page.pass(5000);
    broken = true;
    await page.step();
    await page.pass(5000);
    expect(page.result.current.error).toBe(
      "This device couldn't save your video. Your audio is recorded separately. To try again, turn the camera off and on.",
    );
    await page.leave();
  });

  it("says what is recorded when the smaller picture can't be had again after a pause", async () => {
    let copyTakesMs = 50;
    const page = openPage({ copyTakesMs: () => copyTakesMs });
    await page.start();
    await page.pass(3000);
    await page.step();
    await page.pass(3000);
    expect(page.recorders.at(-1)?.bitrate).toBe(bitrateOf("720p30"));
    await page.stop();
    copyTakesMs = 60_000;
    await page.start();
    expect(page.recorders.at(-1)).toMatchObject({
      width: 1920,
      bitrate: bitrateOf("1080p30"),
    });
    expect(page.result.current.status).toMatchObject({
      rung: "1080p30",
      load: null,
    });
    await page.leave();
  });

  /** The same numbers for the same seed. */
  function dice(seed: number) {
    let state = seed;
    const roll = () => {
      state = (state * 48_271) % 2_147_483_647;
      return state / 2_147_483_647;
    };
    return {
      upTo: (most: number) => roll() * most,
      isLucky: (chance: number) => roll() < chance,
    };
  }

  it("loses, mixes up and leaves behind nothing, whatever comes together", async () => {
    let steps = 0;
    let failed = 0;
    for (let seed = 1; seed <= 60; seed += 1) {
      const { upTo, isLucky } = dice(seed * 7919);
      const breaks = isLucky(0.2);
      const page = openPage({
        copyTakesMs: () => (isLucky(0.1) ? 60_000 : upTo(500)),
        stopTakesMs: () => 50 + upTo(500),
        writeTakesMs: () => upTo(40),
        fails: (width) => breaks && width < 1920,
      });
      if (breaks) failed += 1;
      for (let stretch = upTo(3); stretch > 0; stretch -= 1) {
        await page.start();
        for (let left = upTo(3); left > 0; left -= 1) {
          await page.pass(2500 + upTo(6000));
          steps += 1;
          act(() => {
            void page.result.current.stepDown("busy", isLucky(0.3));
          });
          await page.pass(isLucky(0.5) ? upTo(600) : 4000);
        }
        if (isLucky(0.2)) page.loseCamera();
        await page.stop();
        page.findCamera();
        await page.pass(upTo(2000));
      }
      const { saved, made, misplacedSec, left } = await page.leave();
      expect({ seed, saved, left }).toEqual({
        seed,
        saved: made,
        left: NOTHING_LEFT,
      });
      // A whole camera that stops within its first piece is known no better.
      expect(misplacedSec, `seed ${String(seed)}`).toBeLessThan(0.6);
    }
    expect(steps).toBeGreaterThan(100);
    expect(failed).toBeGreaterThan(5);
  });
});
