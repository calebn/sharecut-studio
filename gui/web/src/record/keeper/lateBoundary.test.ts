import { expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { roomWord } from "../../test/roomWord";
import { KeeperSession } from "./session";
import { keeperWavPath, MemorySink } from "./store";

const ids = { sessionId: "probe", participantId: "p_guest" };
const epoch = 1_700_000_000_000;
const rate = 48000;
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
  return { session, missing, push, samples, sink };
}

it.each([15, 25])(
  "excludes unambiguously post-Stop samples, stop %i",
  async (stopMs) => {
    const { session, push, samples, sink } = capture();
    session.hear(roomWord(ids.sessionId, 0), epoch);
    await session.apply(openGate, epoch);
    push(0, 480);
    session.captureGap(epoch + 10, epoch + 20);
    push(20, 480, 3);
    session.hear(roomWord(ids.sessionId, stopMs, { stopMs }), epoch + 40);
    await session.apply({ ...openGate, roomState: "stopped" }, epoch + 40);
    await session.dispose();
    if (session.files.length > 1)
      expect(samples(1).every((s) => s === 12288)).toBe(true);
    else
      expect(
        sink.files.has(
          keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 1 }),
        ),
      ).toBe(false);
    expect(session.files.reduce((n, f) => n + f.samplesWritten, 0)).toEqual(
      480 + Math.max(0, stopMs - 20) * 48,
    );
  },
);
it.each([4015, 4025])(
  "settled room excludes post-Stop samples, stop %i",
  async (stopMs) => {
    const { session, push, samples, sink } = capture();
    session.hear(roomWord(ids.sessionId, 0), epoch);
    await session.apply(openGate, epoch);
    push(0, 192000);
    session.hear(roomWord(ids.sessionId, 4000), epoch + 4000);
    push(4000, 480);
    session.captureGap(epoch + 4010, epoch + 4020);
    push(4020, 480, 3);
    session.hear(roomWord(ids.sessionId, stopMs, { stopMs }), epoch + 4040);
    await session.apply({ ...openGate, roomState: "stopped" }, epoch + 4040);
    await session.dispose();
    if (session.files.length > 1)
      expect(samples(1).every((s) => s === 12288)).toBe(true);
    else
      expect(
        sink.files.has(
          keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 1 }),
        ),
      ).toBe(false);
    expect(session.files.reduce((n, f) => n + f.samplesWritten, 0)).toEqual(
      192480 + Math.max(0, stopMs - 4020) * 48,
    );
  },
);
it.each([4015, 4025])(
  "settled room excludes post-Pause samples, stop %i",
  async (stopMs) => {
    const { session, push, samples, sink } = capture();
    session.hear(roomWord(ids.sessionId, 0), epoch);
    await session.apply(openGate, epoch);
    push(0, 192000);
    session.hear(roomWord(ids.sessionId, 4000), epoch + 4000);
    push(4000, 480);
    session.captureGap(epoch + 4010, epoch + 4020);
    push(4020, 480, 3);
    session.hear(
      roomWord(ids.sessionId, stopMs, { pauses: [[stopMs, null]] }),
      epoch + 4040,
    );
    await session.apply({ ...openGate, roomState: "paused" }, epoch + 4040);
    // No paused file can leave the device. The next observation confirms
    // there was no intervening Resume while this snapshot was in transit.
    expect(session.files.every((f) => f.segmentIndex === 0)).toBe(true);
    session.hear(
      roomWord(ids.sessionId, 4050, { pauses: [[stopMs, null]] }),
      epoch + 4050,
    );
    await session.dispose();
    if (session.files.length > 1)
      expect(samples(1).every((s) => s === 12288)).toBe(true);
    else
      expect(
        sink.files.has(
          keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 1 }),
        ),
      ).toBe(false);
    expect(session.files.reduce((n, f) => n + f.samplesWritten, 0)).toEqual(
      192480 + Math.max(0, stopMs - 4020) * 48,
    );
  },
);
