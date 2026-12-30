import { describe, expect, it, vi } from "vitest";
import { deferred } from "../../test/deferred";
import { KEEPER_SAMPLE_RATE } from "./pcm";
import type { KeeperGate } from "./segments";
import { KeeperSession } from "./session";
import {
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  parseKeeperMeta,
} from "./store";

const ids = { sessionId: "retake-room", participantId: "p_g" };
const gate = (takeIndex: number, overrides: Partial<KeeperGate> = {}) => ({
  ...ids,
  role: "guest" as const,
  consented: true,
  roomState: "recording" as const,
  takeIndex,
  recordingMs: 0,
  streamAvailable: true,
  muted: false,
  ...overrides,
});
const path = (takeIndex: number, segmentIndex = 0) =>
  keeperWavPath({ ...ids, takeIndex, segmentIndex });
const sound = (samples = 480) => new Float32Array(samples).fill(0.1);

/** A sink whose hash of the first take's file waits until it is let go. */
function slowHash() {
  const sink = new MemorySink();
  const read = sink.readBlob.bind(sink);
  const held = deferred();
  sink.readBlob = async (wavPath) => {
    if (wavPath === path(0)) await held.promise;
    return read(wavPath);
  };
  const complete = async (wavPath: string) =>
    parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)))?.complete;
  return { sink, held, complete };
}

describe("finishing a file behind the next one", () => {
  it("records the next take while the last file is still hashed", async () => {
    const { sink, held, complete } = slowHash();
    const session = new KeeperSession(sink);
    await session.apply(gate(0));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    let saved = false;
    const stop = session.apply(gate(0, { roomState: "stopped" })).then(() => {
      saved = true;
    });
    await session.apply(gate(1));
    expect(session.isWriting).toBe(true);
    session.push(sound(960), KEEPER_SAMPLE_RATE);
    await session.flush();
    expect((await sink.read(path(1)))?.length).toBe(44 + 960 * 2);
    // The Stop is not done before its file is.
    expect(saved).toBe(false);
    expect(await complete(path(0))).toBe(false);
    expect(session.segmentsOpened(0)).toBe(1);

    held.resolve();
    await stop;
    expect(await complete(path(0))).toBe(true);
    expect(session.isWriting).toBe(true);
    await session.apply(gate(1, { roomState: "stopped" }));
    expect(session.files.map((f) => [f.takeIndex, f.samplesWritten])).toEqual([
      [0, 480],
      [1, 960],
    ]);
  });

  it("waits for every file before it is disposed, a page that closes included", async () => {
    const { sink, held, complete } = slowHash();
    const session = new KeeperSession(sink);
    await session.apply(gate(0));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    void session.apply(gate(0, { roomState: "stopped" }));
    await session.apply(gate(1));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    let gone = false;
    const dispose = session.dispose().then(() => {
      gone = true;
    });
    await vi.waitFor(async () => expect(sink.files.has(path(1))).toBe(true));
    expect(gone).toBe(false);
    held.resolve();
    await dispose;
    expect(await complete(path(0))).toBe(true);
    expect(await complete(path(1))).toBe(true);
  });

  it("still saves the last take when the disk fails the next one", async () => {
    const { sink, held, complete } = slowHash();
    const open = sink.open.bind(sink);
    const closed: string[] = [];
    sink.open = async (wavPath) => {
      const stream = await open(wavPath);
      return {
        write: async (bytes, offset) => {
          if (wavPath === path(1) && offset !== 0) throw new Error("disk full");
          await stream.write(bytes, offset);
        },
        close: async () => {
          closed.push(wavPath);
          await stream.close();
        },
      };
    };
    const session = new KeeperSession(sink);
    await session.apply(gate(0));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    const stop = session.apply(gate(0, { roomState: "stopped" }));
    await session.apply(gate(1));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    await vi.waitFor(() => expect(session.error?.message).toBe("disk full"));
    held.resolve();
    await stop;
    expect(await complete(path(0))).toBe(true);
    // The file that failed is let go for recovery without waiting for Retry.
    await vi.waitFor(() => expect(closed).toEqual([path(0), path(1)]));
    expect(await complete(path(1))).toBe(false);
  });

  it("keeps the indices whole when it fails before a continuation has its file", async () => {
    const sink = new MemorySink();
    const open = sink.open.bind(sink);
    let failed = false;
    sink.open = async (wavPath) => {
      const stream = await open(wavPath);
      return {
        ...stream,
        write: async (bytes, offset) => {
          if (offset !== 0 && !failed) {
            failed = true;
            throw new Error("disk full");
          }
          await stream.write(bytes, offset);
        },
      };
    };
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
    });
    await session.apply(gate(0));
    session.push(sound(300), KEEPER_SAMPLE_RATE);
    expect(session.segmentsOpened(0)).toBe(4);
    await vi.waitFor(() => expect(session.error?.message).toBe("disk full"));
    expect(session.segmentsOpened(0)).toBe(1);
    await session.retry();
    session.push(sound(48), KEEPER_SAMPLE_RATE);
    await session.apply(gate(0, { roomState: "stopped" }));
    expect(session.files.map((f) => f.segmentIndex)).toEqual([1]);
    expect(await sink.nextSegmentIndex(ids.sessionId, 0, "p_g")).toBe(2);
  });

  it("gives an empty file's index to the next one while an older file is hashed", async () => {
    const { sink, held } = slowHash();
    const session = new KeeperSession(sink);
    await session.apply(gate(0));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    void session.apply(gate(0, { roomState: "paused" }));
    await session.apply(gate(0, { recordingMs: 10 }));
    void session.apply(gate(0, { streamAvailable: false }));
    await session.apply(gate(0, { recordingMs: 20 }));
    session.push(sound(), KEEPER_SAMPLE_RATE);
    held.resolve();
    await session.apply(gate(0, { roomState: "stopped" }));
    expect(session.files.map((f) => [f.segmentIndex, f.joinOffsetMs])).toEqual([
      [0, 0],
      [1, 20],
    ]);
  });
});
