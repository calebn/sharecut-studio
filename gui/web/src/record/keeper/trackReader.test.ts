import { afterEach, expect, it, vi } from "vitest";
import { openTrackReader } from "./trackReader";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function input(elapsed = 10) {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
  const epoch = Date.now();
  let now = 5000;
  vi.stubGlobal("performance", { timeOrigin: epoch - now, now: () => now });
  const advance = (ms: number) => {
    now += ms;
    vi.setSystemTime(Date.now() + ms);
  };
  advance(elapsed);
  const track = {
    readyState: "live",
    getSettings: () => ({ groupId: "microphone" }),
    stop: vi.fn(),
  };
  const stream = { getAudioTracks: () => [track] } as unknown as MediaStream;
  const controller = new AbortController();
  const frames: { close: () => void }[] = [];
  const cancel = vi.fn();
  let supply!: ReadableStreamDefaultController<AudioData>;
  const readable = new ReadableStream<AudioData>({
    start(c) {
      supply = c;
    },
    cancel,
  });
  vi.stubGlobal(
    "MediaStreamTrackProcessor",
    class {
      constructor(options: { track: MediaStreamTrack; maxBufferSize: number }) {
        expect(options.track).toBe(track);
        expect(options.maxBufferSize * 10).toBeGreaterThanOrEqual(1800);
      }
      readable = readable;
    },
  );
  const chunks: number[][] = [];
  const gap = vi.fn();
  const open = () =>
    openTrackReader(
      stream,
      (pcm, rate, at) => chunks.push([pcm[0]!, rate, at - epoch]),
      gap,
      controller.signal,
    );
  const push = async (
    at: number,
    marker: number,
    extra: Partial<AudioData> = {},
  ) => {
    const frame = {
      timestamp: (5000 + at) * 1000,
      sampleRate: 44100,
      numberOfChannels: 1,
      numberOfFrames: 441,
      copyTo: (out: Float32Array, options: AudioDataCopyToOptions) => {
        expect(options).toEqual({ format: "f32-planar", planeIndex: 0 });
        out.fill(marker);
      },
      close: vi.fn(),
      ...extra,
    } as AudioData;
    frames.push(frame);
    supply.enqueue(frame);
    for (let turn = 0; turn < 5; turn++) await Promise.resolve();
  };
  return {
    open,
    advance,
    push,
    epoch,
    controller,
    track,
    frames,
    cancel,
    supply,
    chunks,
    gap,
  };
}

it("places delayed audio on the track clock, closes frames and drains through a boundary", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 0.125);
  const r = await opening;
  expect(r).not.toBeNull();
  expect(await r!.resume()).toBe("running");
  const done = vi.fn();
  const drain = r!.drain(mic.epoch + 25).then(done);
  mic.advance(320);
  await mic.push(10, 0.25);
  expect(done).not.toHaveBeenCalled();
  await mic.push(20, 0.375);
  await drain;
  expect(mic.chunks).toEqual([
    [0.125, 44100, 0],
    [0.25, 44100, 10],
    [0.375, 44100, 20],
  ]);
  expect(mic.gap).not.toHaveBeenCalled();
  r!.stop();
  r!.stop();
  expect(mic.cancel).toHaveBeenCalledTimes(1);
  expect(mic.track.stop).not.toHaveBeenCalled();
  for (const f of mic.frames) expect(f.close).toHaveBeenCalledTimes(1);
});

it("keeps minor timestamp jitter and marks a missing packet before resuming", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  mic.advance(50);
  await mic.push(10.1, 2);
  await mic.push(19.9, 3);
  expect(mic.gap).not.toHaveBeenCalled();
  mic.gap.mockImplementation(() => expect(mic.chunks).toHaveLength(3));
  await mic.push(40, 5);
  expect(mic.gap).toHaveBeenCalledTimes(1);
  expect(mic.chunks.at(-1)).toEqual([5, 44100, 40]);
  expect(mic.gap).toHaveBeenCalledWith(mic.epoch + 29.9, mic.epoch + 40);
  r!.stop();
});

it("drops corrupt, overlapping and future frames without rebasing them to delivery", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  mic.advance(60);
  await mic.push(-600, 2);
  await mic.push(10, 3, { numberOfChannels: 3 });
  await mic.push(20, 4, {
    copyTo() {
      throw new Error("detached");
    },
  });
  await mic.push(30, Number.NaN);
  await mic.push(6000, 6);
  await mic.push(50, 7);
  expect(mic.chunks).toEqual([
    [1, 44100, 0],
    [7, 44100, 50],
  ]);
  expect(mic.gap).toHaveBeenCalled();
  for (const f of mic.frames) expect(f.close).toHaveBeenCalledOnce();
  r!.stop();
});

it("bounds an unfinished tail and marks it missing", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  const drain = r!.drain(mic.epoch + 30);
  await vi.advanceTimersByTimeAsync(5000);
  await drain;
  expect(mic.gap).toHaveBeenCalled();
  mic.controller.abort();
  expect(mic.cancel).toHaveBeenCalledOnce();
});

it("ends an active reader with a gap instead of switching a failed source", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  const drain = r!.drain(mic.epoch + 30);
  expect(r!.ended).toBe(false);
  mic.supply.error(new Error("device lost"));
  await drain;
  expect(r!.ended).toBe(true);
  expect(await r!.resume()).toBe("closed");
  expect(mic.gap).toHaveBeenCalledOnce();
  expect(mic.track.stop).not.toHaveBeenCalled();
});

it("probes actual audio output before activation and leaves video-only processors alone", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 1, { numberOfChannels: 3 });
  expect(await opening).toBeNull();
  expect(mic.frames[0]?.close).toHaveBeenCalledOnce();
  expect(mic.chunks).toEqual([]);
  expect(mic.gap).toHaveBeenCalledOnce();
  vi.stubGlobal(
    "MediaStreamTrackProcessor",
    class {
      constructor() {
        throw new TypeError("video only");
      }
    },
  );
  expect(await mic.open()).toBeNull();
  vi.stubGlobal("MediaStreamTrackProcessor", undefined);
  expect(await mic.open()).toBeNull();
});

it("aborts a pending probe without delivering a frame", async () => {
  const mic = input();
  const opening = mic.open();
  mic.controller.abort();
  await expect(opening).rejects.toMatchObject({ name: "AbortError" });
  expect(mic.cancel).toHaveBeenCalledOnce();
  expect(mic.track.stop).not.toHaveBeenCalled();
});

it("matches the first worklet channel when mono constraints yield stereo", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 0.25, { numberOfChannels: 2 });
  const r = await opening;
  expect(mic.chunks).toEqual([[0.25, 44100, 0]]);
  r!.stop();
});

it("declines an unrelated timestamp epoch and a track that produces no frames", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(-4500, 1);
  expect(await opening).toBeNull();
  expect(mic.chunks).toEqual([]);
  vi.useRealTimers();
  vi.unstubAllGlobals();
  const silent = input();
  const pending = silent.open();
  await vi.advanceTimersByTimeAsync(2000);
  expect(await pending).toBeNull();
  expect(silent.cancel).toHaveBeenCalledOnce();
  expect(silent.gap).toHaveBeenCalledOnce();
});

it("keeps backlogged audio on the same monotonic timeline across a wall-clock step", async () => {
  const mic = input();
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  mic.advance(50);
  vi.setSystemTime(mic.epoch + 1050);
  await mic.push(10, 2);
  await mic.push(20, 3);
  await mic.push(30, 4);
  expect(mic.gap).not.toHaveBeenCalled();
  expect(mic.chunks).toEqual([
    [1, 44100, 0],
    [2, 44100, 10],
    [3, 44100, 20],
    [4, 44100, 30],
  ]);
  r!.stop();
});

it("leaves generated tracks without a device clock to the existing graph", async () => {
  const mic = input();
  mic.track.getSettings = () => ({ groupId: "" });
  expect(await mic.open()).toBeNull();
  expect(mic.cancel).not.toHaveBeenCalled();
});

it("holds early packets and their drains until the final sample has elapsed", async () => {
  const mic = input(0);
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  const done = vi.fn();
  const drain = r!.drain(mic.epoch + 5).then(done);
  mic.advance(9);
  await vi.advanceTimersByTimeAsync(9);
  expect(mic.chunks).toEqual([]);
  expect(done).not.toHaveBeenCalled();
  mic.advance(1);
  await vi.advanceTimersByTimeAsync(1);
  await drain;
  expect(mic.chunks).toEqual([[1, 44100, 0]]);
  expect(mic.gap).not.toHaveBeenCalled();
  r!.stop();
});

it("cancels a held packet without publishing it", async () => {
  const mic = input(0);
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  mic.controller.abort();
  expect(r!.ended).toBe(true);
  expect(vi.getTimerCount()).toBe(0);
  mic.advance(20);
  await vi.advanceTimersByTimeAsync(20);
  expect(mic.chunks).toEqual([]);
  expect(mic.gap).not.toHaveBeenCalled();
});

it("marks an unconfirmed packet end as missing instead of publishing early or blocking", async () => {
  const mic = input(0);
  const opening = mic.open();
  await mic.push(0, 1);
  const r = await opening;
  await vi.advanceTimersByTimeAsync(20);
  expect(mic.chunks).toEqual([]);
  expect(mic.gap).toHaveBeenCalledOnce();
  mic.advance(20);
  await mic.push(10, 2);
  expect(mic.chunks).toEqual([[2, 44100, 10]]);
  r!.stop();
});
