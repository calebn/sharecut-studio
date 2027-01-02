import { afterEach, describe, expect, it, vi } from "vitest";
import { deferred } from "../../test/deferred";
import { roomWord } from "../../test/roomWord";
import { CaptureGap } from "./captureGap";
import { KEEPER_STALL_MESSAGE } from "./keeperFiles";
import { KEEPER_SAMPLE_RATE } from "./pcm";
import { pending, reconcileInventory } from "./reconcile";
import type { KeeperGate } from "./segments";
import { KeeperSession } from "./session";
import {
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  parseKeeperMeta,
} from "./store";

const ids = { sessionId: "nap-room", participantId: "p_g" };
const gate = (overrides: Partial<KeeperGate> = {}) => ({
  ...ids,
  role: "guest" as const,
  consented: true,
  roomState: "recording" as const,
  takeIndex: 0,
  recordingMs: 0,
  streamAvailable: true,
  muted: false,
  ...overrides,
});
/** A person at a microphone: sound is recorded as the clock runs, in chunks of a second. */
function recorder(session: KeeperSession) {
  let now = 0;
  const pauses: [number, number | null][] = [];
  const hear = (stopMs: number | null = null) =>
    session.hear(roomWord(ids.sessionId, now, { pauses, stopMs }), now);
  hear();
  return {
    speak(seconds: number) {
      for (let i = 0; i < seconds; i++) {
        const sound = new Float32Array(KEEPER_SAMPLE_RATE).fill(0.1);
        session.push(sound, KEEPER_SAMPLE_RATE, now);
        now += 1_000;
      }
    },
    sleep: (ms: number) => {
      now += ms;
    },
    hear: () => hear(),
    pause: async () => {
      pauses.push([now, null]);
      hear();
      await session.apply(gate({ roomState: "paused" }));
    },
    resume: async () => {
      const last = pauses.at(-1);
      if (last) last[1] = now;
      hear();
      await session.apply(gate());
    },
    stop: async () => {
      hear(now);
      await session.apply(gate({ roomState: "stopped" }));
    },
  };
}

const files = (session: KeeperSession) =>
  session.files.map((f) => [
    f.segmentIndex,
    f.joinOffsetMs,
    f.samplesWritten / KEEPER_SAMPLE_RATE,
  ]);

describe("sound missing from a file", () => {
  afterEach(() => vi.restoreAllMocks());

  it("starts a file where the sound comes back after a sleep", async () => {
    const session = new KeeperSession(new MemorySink());
    const guest = recorder(session);
    await session.apply(gate());
    guest.speak(10);
    guest.sleep(60_000);
    guest.speak(5);
    guest.hear();
    guest.speak(5);
    await guest.stop();
    expect(files(session)).toEqual([
      [0, 0, 10],
      [1, 70_000, 10],
    ]);
    expect(session.segmentsOpened(0)).toBe(2);
  });

  it("does not take the burst after a blocked page for a gap, nor run out of room", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    const guest = recorder(session);
    await session.apply(gate());
    guest.speak(1);
    // Nothing the disk answers is heard while the chunks arrive.
    guest.speak(4 * 60);
    expect(session.error).toBeNull();
    await session.flush();
    guest.speak(1);
    await guest.stop();
    expect(files(session)).toEqual([[0, 0, 242]]);
  });

  it("writes a long backlog in pieces a slow disk can take", async () => {
    const sink = new MemorySink();
    const open = sink.open.bind(sink);
    const sizes: number[] = [];
    sink.open = async (path) => {
      const stream = await open(path);
      return {
        ...stream,
        write: async (bytes, offset) => {
          sizes.push(bytes.byteLength);
          await stream.write(bytes, offset);
        },
      };
    };
    const session = new KeeperSession(sink);
    await session.apply(gate());
    const guest = recorder(session);
    guest.speak(100);
    // Confirm the whole backlog with a room observation before disposal.
    // Without this, the same samples remain on disk awaiting room history.
    guest.hear();
    await session.dispose();
    expect(session.files[0]?.samplesWritten).toBe(100 * KEEPER_SAMPLE_RATE);
    expect(Math.max(...sizes)).toBe(30 * KEEPER_SAMPLE_RATE * 2);
  });

  it("retains a whole unconfirmed slow-disk backlog through disposal and reconciliation", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(gate());
    recorder(session).speak(100);
    await session.dispose();
    const path = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
    const sidecar = keeperMetaPath(path);
    expect(session.files).toHaveLength(0);
    expect(pending(await sink.read(sidecar), path)?.samplesWritten).toBe(
      100 * KEEPER_SAMPLE_RATE,
    );
    const wav = await sink.read(path);
    expect(wav?.length).toBe(44 + 2 * 100 * KEEPER_SAMPLE_RATE);
    await reconcileInventory(
      sink,
      ids.sessionId,
      ids.participantId,
      roomWord(ids.sessionId, 100001, { stopMs: 100000 }).takes,
    );
    expect(parseKeeperMeta(await sink.read(sidecar))?.samplesWritten).toBe(
      100 * KEEPER_SAMPLE_RATE,
    );
    const after = await sink.read(path);
    expect(after?.length).toBe(wav?.length);
    expect(after?.subarray(44).every((byte, i) => byte === wav?.[44 + i])).toBe(
      true,
    );
  });

  it("goes on in the place a full file ended, and after a gap past it", async () => {
    const session = new KeeperSession(new MemorySink(), undefined, {
      maxSegmentSamples: 4 * KEEPER_SAMPLE_RATE,
    });
    const guest = recorder(session);
    await session.apply(gate({ recordingMs: 0 }));
    guest.speak(6);
    guest.sleep(3_000);
    guest.speak(5);
    await guest.stop();
    expect(files(session)).toEqual([
      [0, 0, 4],
      [1, 4_000, 2],
      [2, 9_000, 4],
      [3, 13_000, 1],
    ]);
  });

  it("finds no gap in a pause, whose next file starts at Resume", async () => {
    const session = new KeeperSession(new MemorySink());
    const guest = recorder(session);
    await session.apply(gate());
    guest.speak(5);
    await guest.pause();
    guest.sleep(40_000);
    await guest.resume();
    guest.speak(5);
    await guest.stop();
    expect(files(session)).toEqual([
      [0, 0, 5],
      [1, 5_000, 5],
    ]);
  });

  it("ends the file when the queue is full, and goes on in its place once there is room", async () => {
    const failures: string[] = [];
    const session = new KeeperSession(
      new MemorySink(),
      (error) => failures.push(error.message),
      { maxQueuedSamples: 4 * KEEPER_SAMPLE_RATE },
    );
    const guest = recorder(session);
    await session.apply(gate());
    // The page was blocked for longer than the queue holds.
    guest.speak(7);
    await session.flush();
    guest.speak(3);
    expect(failures).toEqual([KEEPER_STALL_MESSAGE]);
    expect(session.error).toBeNull();
    expect(session.isWriting).toBe(true);
    await guest.stop();
    expect(files(session)).toEqual([
      [0, 0, 4],
      [1, 7_000, 3],
    ]);
  });

  it("loses no sample to the rounding of another sample rate", async () => {
    const session = new KeeperSession(new MemorySink());
    await session.apply(gate());
    for (let i = 0; i < 3_000; i++) {
      session.push(new Float32Array(128).fill(0.1), 44_100);
    }
    await session.apply(gate({ roomState: "stopped" }));
    expect(session.files[0]?.samplesWritten).toBe(
      Math.round((3_000 * 128 * KEEPER_SAMPLE_RATE) / 44_100),
    );
  });
});

describe("CaptureGap", () => {
  const run = (hours: number, offMs: (at: number) => number): number | null => {
    const gap = new CaptureGap();
    for (let ms = 0; ms < hours * 3_600_000; ms += 1_000) {
      const at = ms + offMs(ms);
      if (gap.before(at, 1_000)) return ms;
    }
    return null;
  };

  it.each([300e-6, -300e-6])(
    "follows two clocks that part by %f over a long day",
    (rate) => {
      expect(run(12, (ms) => ms * rate)).toBeNull();
    },
  );

  it("adds up short holes", () => {
    // A quarter of a second lost every minute.
    const found = run(1, (ms) => Math.floor(ms / 60_000) * 250);
    expect(found).toBeGreaterThan(3 * 60_000);
    expect(found).toBeLessThan(8 * 60_000);
  });
});

describe("a limit that ends with the page's standstill", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("gives the disk its time again, as its answer may only be waiting", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const slow = deferred();
    const open = sink.open.bind(sink);
    sink.open = async (path) => {
      const stream = await open(path);
      return {
        ...stream,
        write: async (bytes, offset) => {
          if (offset !== 0) await slow.promise;
          await stream.write(bytes, offset);
        },
      };
    };
    const session = new KeeperSession(sink);
    await session.apply(gate());
    const now = performance.now();
    const clock = vi.spyOn(performance, "now").mockReturnValue(now);
    session.push(new Float32Array(480).fill(0.1), KEEPER_SAMPLE_RATE);
    clock.mockReturnValue(now + 16_000);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(session.error).toBeNull();
    slow.resolve();
    clock.mockRestore();
    await session.dispose();
    expect(session.files[0]?.samplesWritten).toBe(480);
  });
});
