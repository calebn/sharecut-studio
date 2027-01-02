import { describe, expect, it } from "vitest";
import { pcmWavHeader } from "../../audio/wavHeader";
import { KEEPER_JOURNAL_SUFFIX } from "./opfsPath";
import { KeeperSession } from "./session";
import { keeperMetaPath, keeperWavPath, MemorySink } from "./store";

const id = {
  sessionId: "room",
  participantId: "guest",
  takeIndex: 0,
  segmentIndex: 0,
};
const path = keeperWavPath(id);
const sidecar = keeperMetaPath(path);
const empty = new Uint8Array(pcmWavHeader(0, 48000, 1));
const waiting = {
  ...id,
  waiting: true,
  wallMs: 1700000000000,
  sampleRate: 48000,
  joinOffsetMs: 0,
  samplesWritten: 0,
};

async function seed(meta: object = waiting, data = empty) {
  const sink = new MemorySink();
  await sink.write(path, data);
  await sink.write(sidecar, new TextEncoder().encode(JSON.stringify(meta)));
  return sink;
}
async function reload(sink: MemorySink, reported = 0) {
  const session = new KeeperSession(sink);
  await session.restoreCursor(id.sessionId, 0, id.participantId, reported);
  return session.segmentsOpened(0);
}

describe("a tab dies after saving the timing marker, before the first PCM write", () => {
  it.each([0, 44])("gives back an unreported %i-byte tail", async (size) => {
    const sink = await seed(waiting, empty.slice(0, size));
    expect(await reload(sink)).toBe(0);
    expect(await reload(sink)).toBe(0);
    expect(sink.files.size).toBe(0);
  });
  it("leaves an active stream alone until its writer has gone", async () => {
    const sink = await seed();
    const stream = await sink.open(path);
    expect(await reload(sink)).toBe(1);
    expect(sink.files.size).toBe(2);
    await stream.close();
    expect(await reload(sink)).toBe(0);
  });
  it("keeps the first committed sample even if the timing marker still says zero", async () => {
    const sink = await seed(waiting, new Uint8Array([...empty, 1, 2]));
    expect(await reload(sink)).toBe(1);
    expect(await sink.read(path)).toHaveLength(46);
  });
  it("never reuses an index the room already counted", async () => {
    const sink = await seed();
    expect(await reload(sink, 1)).toBe(1);
    expect(sink.files.size).toBe(2);
  });
  it.each([path, sidecar])(
    "leaves an interrupted journal at %s intact",
    async (target) => {
      const sink = await seed();
      await sink.write(target + KEEPER_JOURNAL_SUFFIX, new Uint8Array([1]));
      expect(await reload(sink)).toBe(1);
      expect(sink.files.size).toBe(3);
    },
  );
  it.each([
    { ...waiting, samplesWritten: 1 },
    { ...waiting, parts: [] },
    { ...id, excluded: true, start_wall_ms: 10, end_wall_ms: 20 },
    { ...id, pruned: true },
    {
      ...id,
      complete: true,
      sampleRate: 48000,
      joinOffsetMs: 0,
      samplesWritten: 0,
    },
  ])("preserves reserved indices", async (meta) => {
    const sink = await seed(meta);
    expect(await reload(sink)).toBe(1);
    expect(sink.files.size).toBe(2);
  });
});
