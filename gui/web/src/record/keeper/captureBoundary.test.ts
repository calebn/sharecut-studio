import { afterEach, expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { roomWord } from "../../test/roomWord";
import type { KeeperGate } from "./segments";
import { KeeperSession } from "./session";
import { keeperWavPath, MemorySink } from "./store";

const ids = { sessionId: "probe", participantId: "p_guest" };
const epoch = 1_700_000_000_000;
const rate = 48000;
const at = (ms: number) => vi.setSystemTime(epoch + ms);
afterEach(() => {
  vi.useRealTimers();
});

for (const mode of [
  "live",
  "muted",
  "paused",
  "stopped",
  "rejected",
] as const) {
  for (const delayed of [false, true]) {
    it(`${mode} gate, ${delayed ? "delayed" : "immediate"} marker`, async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      at(0);
      const sink = new MemorySink();
      const session = new KeeperSession(sink);
      const gate = (changes: Partial<KeeperGate>) =>
        session.apply({
          ...ids,
          role: "guest",
          consented: true,
          roomState: "recording",
          takeIndex: 0,
          recordingMs: 0,
          muted: false,
          streamAvailable: true,
          ...changes,
        });
      const capture = (number: number) => {
        const capturedAt = Date.now();
        const pcm = new Float32Array(480).fill(number / 8);
        return () => session.push(pcm, rate, capturedAt);
      };
      session.hear(roomWord(ids.sessionId, 0), Date.now());
      await gate({});
      capture(1)();
      at(10);
      const pauses: [number, number | null][] =
        mode === "paused" ? [[10, null]] : [];
      const stopMs = mode === "stopped" ? 10 : null;
      session.hear(roomWord(ids.sessionId, 10, { pauses, stopMs }), Date.now());
      await gate({
        recordingMs: 10,
        muted: mode === "muted",
        consented: mode !== "rejected",
        roomState:
          mode === "paused"
            ? "paused"
            : mode === "stopped"
              ? "stopped"
              : "recording",
      });
      at(15);
      const middle = capture(2);
      if (!delayed) middle();
      at(30);
      if (mode === "paused") pauses[0] = [10, 30];
      const next = mode === "stopped" ? 1 : 0;
      const snap = roomWord(ids.sessionId, 30, { pauses, stopMs });
      if (next && snap.takes?.[0]) {
        snap.takes.push({
          ...snap.takes[0],
          take_index: 1,
          session_start_wall_ms: epoch + 30,
          stopped_wall_ms: null,
        });
        snap.take_index = 1;
      }
      session.hear(snap, Date.now());
      await gate({
        takeIndex: next,
        recordingMs: next ? 0 : mode === "paused" ? 10 : 30,
      });
      at(32);
      if (delayed) middle();
      at(35);
      capture(3)();
      // Confirm the final marker on the room clock before disposing.
      at(45);
      session.hear({ ...snap, server_time_ns: Date.now() * 1e6 }, Date.now());
      await session.dispose();
      expect(session.error).toBeNull();
      const blocks = session.files.map(({ takeIndex, segmentIndex }) => {
        const wav = sink.files.get(
          keeperWavPath({ ...ids, takeIndex, segmentIndex }),
        )!;
        const header = parseWavHeader(wav.buffer);
        const samples = new Int16Array(
          wav.buffer,
          header.dataOffset,
          header.dataSize / 2,
        );
        expect(samples.length % 480).toEqual(0);
        return Array.from({ length: samples.length / 480 }, (_, n) => {
          const part = samples.subarray(n * 480, (n + 1) * 480);
          expect(part.every((x) => x === part[0])).toBe(true);
          return Math.round(part[0]! / 4096);
        });
      });
      expect(blocks).toEqual(
        mode === "live"
          ? [[1, 2, 3]]
          : mode === "muted"
            ? [[1, 0, 3]]
            : [[1], [3]],
      );
    });
  }
}

const openGate = {
  ...ids,
  role: "guest",
  consented: true,
  roomState: "recording",
  takeIndex: 0,
  recordingMs: 0,
  streamAvailable: true,
  muted: false,
} as const;

function capture(maxSegmentSamples?: number) {
  const sink = new MemorySink();
  const missing = vi.fn();
  const session = new KeeperSession(sink, undefined, {
    onIncomplete: missing,
    maxSegmentSamples,
  });
  const push = (at: number, n: number, value = 1) =>
    session.push(new Float32Array(n).fill(value / 8), rate, epoch + at);
  const samples = (index = 0) => {
    const wav = sink.files.get(
      keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: index }),
    )!;
    const header = parseWavHeader(wav.buffer);
    return new Int16Array(wav.buffer, header.dataOffset, header.dataSize / 2);
  };
  return { session, missing, push, samples };
}

it("keeps the permitted part of a packet spanning Stop and drains before closing", async () => {
  const { session, push, samples } = capture();
  await session.apply(openGate, epoch);
  push(0, 480);
  session.attachDrain(async (until) => {
    expect(until).toBe(epoch + 15);
    push(10, 480, 2);
  });
  await session.apply({ ...openGate, roomState: "stopped" }, epoch + 15);
  await session.dispose();
  expect(samples()).toHaveLength(720);
  expect(samples()[719]).toBe(8192);
});

it("captures the last permitted samples on leave and never reopens for a late packet", async () => {
  const { session, push, samples } = capture();
  vi.useFakeTimers({ toFake: ["Date"] });
  at(15);
  await session.apply(openGate, epoch);
  push(0, 480);
  session.attachDrain(async () => push(10, 480, 2));
  await session.dispose();
  push(35, 480, 3);
  expect(samples()).toHaveLength(720);
  expect(samples()[719]).toBe(8192);
  expect(session.isWriting).toBe(false);
});

it.each([480, 960])(
  "anchors after a 10 ms gap with a %i sample file limit",
  async (limit) => {
    const { session, push, samples, missing } = capture(limit);
    session.hear(roomWord(ids.sessionId, 0), epoch);
    await session.apply(openGate, epoch);
    push(0, 480);
    session.captureGap(epoch + 10, epoch + 20);
    push(20, 480, 3);
    session.hear(roomWord(ids.sessionId, 30, { stopMs: 30 }), epoch + 30);
    await session.apply({ ...openGate, roomState: "stopped" }, epoch + 30);
    await session.dispose();
    expect(
      session.files.map((f) => [f.joinOffsetMs, f.samplesWritten]),
    ).toEqual([
      [0, 480],
      [20, 480],
    ]);
    expect(samples(1)[0]).toBe(12288);
    expect(missing).toHaveBeenCalledExactlyOnceWith(0);
  },
);

it("splits a buffered packet at mute and unmute before a delayed writer opens", async () => {
  const { session, push, samples } = capture();
  const begin = session.apply(openGate, epoch);
  const mute = session.apply({ ...openGate, muted: true }, epoch + 5);
  const unmute = session.apply(openGate, epoch + 15);
  push(0, 960);
  await Promise.all([begin, mute, unmute]);
  await session.dispose();
  expect(samples()).toEqual(new Int16Array(960).fill(4096).fill(0, 240, 720));
});

it("drains only the old microphone through the switch and opens a separate file", async () => {
  const { session, push, samples, missing } = capture();
  await session.apply(openGate, epoch);
  push(0, 480);
  const stop = vi.fn();
  session.attachDrain(async () => push(10, 240, 2));
  session.releaseInput(stop, epoch + 15);
  const drainNext = vi.fn(async () => {});
  session.attachDrain(drainNext);
  const switched = session.apply(openGate, epoch + 20);
  push(20, 480, 3);
  await switched;
  expect(drainNext).not.toHaveBeenCalled();
  await session.dispose();
  expect(stop).toHaveBeenCalledOnce();
  expect(samples()).toHaveLength(720);
  expect(samples()[719]).toBe(8192);
  expect(samples(1)[0]).toBe(12288);
  expect(missing).toHaveBeenCalledWith(0);
});

it("preserves short gap offsets when Stop reaches the page 10 ms late", async () => {
  const { session, push } = capture();
  session.hear(roomWord(ids.sessionId, 0), epoch);
  await session.apply(openGate, epoch);
  push(0, 480);
  session.captureGap(epoch + 10, epoch + 20);
  push(20, 480, 3);
  session.hear(roomWord(ids.sessionId, 30, { stopMs: 30 }), epoch + 40);
  await session.apply({ ...openGate, roomState: "stopped" }, epoch + 40);
  await session.dispose();
  expect(session.files.map((f) => f.joinOffsetMs)).toEqual([0, 20]);
});
