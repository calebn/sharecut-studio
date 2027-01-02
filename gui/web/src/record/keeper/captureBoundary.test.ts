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
