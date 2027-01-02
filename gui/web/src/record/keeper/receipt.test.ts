import { afterEach, expect, it, vi } from "vitest";
import { roomWord } from "../../test/roomWord";
import { observeStatus, receiptTime, received, upperOffset } from "./receipt";
import { reconcileInventory } from "./reconcile";
import { KeeperSession } from "./session";
import { keeperWavPath, MemorySink } from "./store";

const time = 1700000000000;
afterEach(() => vi.restoreAllMocks());
it("dates the socket before React updates and never resets its receipt", () => {
  const mock = vi.spyOn(performance, "now").mockReturnValue(10);
  const snap = received(roomWord("test", 0));
  mock.mockReturnValue(30);
  expect(receiptTime(received(snap))).toBe(performance.timeOrigin + 10);
});
it("keeps each room's tightest authenticated upper clock bound", () => {
  vi.spyOn(performance, "now").mockReturnValue(100);
  const base = performance.timeOrigin;
  for (const lag of [40, 2, 15])
    observeStatus(
      { session_id: "clockroom", server_time_ns: (base + lag) * 1e6 },
      base,
    );
  expect(upperOffset("clockroom", base)).toBeCloseTo(2.051, 2);
  expect(upperOffset("unrelated", base)).toBeUndefined();
});
it("closes on the capture bound even when the delayed Stop arrives after the packet", async () => {
  const sessionId = "clockbound";
  const base = performance.timeOrigin;
  vi.spyOn(performance, "now").mockReturnValue(22);
  observeStatus(
    { session_id: sessionId, server_time_ns: (time + 4) * 1e6 },
    base,
  );
  const sink = new MemorySink(),
    onIncomplete = vi.fn();
  const session = new KeeperSession(sink, undefined, { onIncomplete });
  const gate = {
    sessionId,
    participantId: "p",
    takeIndex: 0,
    role: "guest",
    consented: true,
    roomState: "recording",
    recordingMs: 0,
    streamAvailable: true,
    muted: false,
  } as const;
  session.hear(received(roomWord(sessionId, 0)), base);
  await session.apply(gate, base);
  session.push(new Float32Array(960).fill(0.25), 48000, base);
  session.hear(received(roomWord(sessionId, 20, { stopMs: 20 })), base + 24);
  await session.apply({ ...gate, roomState: "stopped" }, base + 24);
  expect(onIncomplete).toHaveBeenCalledWith(0);
  expect(session.files[0]?.samplesWritten).toBe(768);
});
it("never publishes an uncertain file when the time observation was unavailable", async () => {
  const sessionId = "unobserved";
  const sink = new MemorySink(),
    onIncomplete = vi.fn();
  const session = new KeeperSession(sink, undefined, { onIncomplete });
  const gate = {
    sessionId,
    participantId: "p",
    takeIndex: 0,
    role: "guest",
    consented: true,
    roomState: "recording",
    recordingMs: 0,
    streamAvailable: true,
    muted: false,
  } as const;
  session.hear(received(roomWord(sessionId, 0)), time);
  await session.apply(gate, time);
  session.push(new Float32Array(960).fill(0.25), 48000, time);
  const stopped = received(roomWord(sessionId, 20, { stopMs: 20 }));
  session.hear(stopped, time + 24);
  await session.apply({ ...gate, roomState: "stopped" }, time + 24);
  await reconcileInventory(sink, sessionId, "p", stopped.takes);
  expect(onIncomplete).toHaveBeenCalledWith(0);
  expect(session.files).toEqual([]);
  expect(
    await sink.read(keeperWavPath({ ...gate, segmentIndex: 0 })),
  ).toHaveLength(44 + 1920);
});
