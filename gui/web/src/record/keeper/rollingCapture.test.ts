import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { deferred } from "../../test/deferred";
import { uploadKeeperWav } from "../upload/pump";
import { inspectKeeperRecovery } from "../upload/recovery";
import { memoryUploadTransport } from "../upload/transport";
import { useRecordUpload } from "../upload/useRecordUpload";
import { sha256Hex } from "./fingerprint";
import { KEEPER_SAMPLE_RATE, toKeeperPcm } from "./pcm";
import type { KeeperGate } from "./segments";
import { type KeeperClipEvent, KeeperSession } from "./session";
import {
  type ByteSink,
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  parseKeeperMeta,
} from "./store";

const ids = { sessionId: "synthetic-local", participantId: "p_host" };
type Gate = KeeperGate & typeof ids;
const rate = KEEPER_SAMPLE_RATE;
const gate = (overrides: Partial<Gate> = {}): Gate => ({
  ...ids,
  role: "host",
  consented: true,
  roomState: "recording",
  takeIndex: 0,
  recordingMs: 0,
  streamAvailable: true,
  muted: false,
  ...overrides,
});
const path = (segmentIndex: number, takeIndex = 0) =>
  keeperWavPath({ ...ids, takeIndex, segmentIndex });
const packet = (count: number, start = 0): Float32Array =>
  Float32Array.from(
    { length: count },
    (_, i) => ((i + start) % 1000) / 2000 - 0.25,
  );

async function complete(sink: ByteSink, segmentIndex: number, takeIndex = 0) {
  const wavPath = path(segmentIndex, takeIndex);
  const meta = parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)));
  const wav = await sink.read(wavPath);
  expect(meta?.complete).toBe(true);
  expect(wav).not.toBeNull();
  if (!meta || !wav) throw new Error("missing complete keeper");
  const header = parseWavHeader(wav.slice().buffer);
  expect(header).toMatchObject({
    sampleRate: rate,
    channels: 1,
    bitsPerSample: 16,
    dataSize: meta.samplesWritten * 2,
  });
  expect(meta.byteLength).toBe(wav.length);
  expect(meta.fileSha256).toBe(await sha256Hex(wav));
  const view = new DataView(wav.buffer, wav.byteOffset, wav.byteLength);
  const pcm = Array.from({ length: meta.samplesWritten }, (_, i) =>
    view.getInt16(header.dataOffset + i * 2, true),
  );
  return { meta, pcm, wav };
}

describe("transparent host keeper continuation", () => {
  it("rolls exact resampled samples, keeps the take and uploads an immutable prefix before Stop", async () => {
    const sink = new MemorySink();
    const reports: [number, number][] = [];
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
      onSegmentOpen: (take, count) => reports.push([take, count]),
    });
    await session.apply(gate({ recordingMs: 37 }));
    const a = packet(128);
    session.push(a, rate);
    await session.flush();
    await vi.waitFor(() => expect(session.files).toHaveLength(1));
    expect(session.isWriting).toBe(true);
    const first = await complete(sink, 0);
    expect(first.meta).toMatchObject({
      takeIndex: 0,
      segmentIndex: 0,
      joinOffsetMs: 37,
      samplesWritten: 96,
    });
    const recover = await inspectKeeperRecovery(sink, path(0));
    expect(recover.kind).toBe("complete");
    const transport = memoryUploadTransport();
    const ack = await uploadKeeperWav({
      wav: first.wav,
      takeIndex: 0,
      segmentIndex: 0,
      transport,
      ackedParts: [],
      fileAck: false,
      joinOffsetMs: first.meta.joinOffsetMs,
    });
    expect(ack.fileAck).toBe(true);
    expect(session.isWriting).toBe(true);
    const b = packet(128, 128);
    session.push(b, 44_100);
    await session.flush();
    await session.apply(gate({ muted: true, recordingMs: 60_000 }));
    const c = packet(27, 300);
    session.push(c, rate);
    await session.apply(gate({ roomState: "stopped", recordingMs: 60_001 }));
    expect(session.error).toBeNull();
    const expected = [
      ...toKeeperPcm(a, rate),
      ...toKeeperPcm(b, 44_100),
      ...toKeeperPcm(c, rate, true),
    ];
    const files = await Promise.all(
      session.files.map((meta) => complete(sink, meta.segmentIndex)),
    );
    expect(files.flatMap(({ pcm }) => pcm)).toEqual(expected);
    expect(
      files.map(({ meta }) => [
        meta.takeIndex,
        meta.segmentIndex,
        meta.joinOffsetMs,
      ]),
    ).toEqual(files.map((_, index) => [0, index, 37 + index * 2]));
    expect(reports).toEqual(files.map((_, index) => [0, index + 1]));
    expect((await complete(sink, 0)).meta.fileSha256).toBe(
      first.meta.fileSha256,
    );
  });

  it("polls the completed keeper prefix while the same take's tail is pending", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
    });
    const memory = memoryUploadTransport();
    const transport = {
      async status() {
        const status = await memory.status();
        return {
          segments: status.segments.map((row) => ({
            ...row,
            participant_id: ids.participantId,
          })),
        };
      },
      put: vi.fn(async (args: Parameters<typeof memory.put>[0]) => ({
        ...(await memory.put(args)),
        participant_id: ids.participantId,
      })),
    };
    const input = {
      ...ids,
      takeIndex: 0,
      enabled: true,
      roomState: "recording" as const,
      captureSettled: false,
      transport,
      sink,
    };
    const { result, unmount } = renderHook(() => useRecordUpload(input));
    try {
      await vi.waitFor(() => expect(result.current.pending).toBe(false));
      await session.apply(gate({ recordingMs: 37 }));
      const readBlob = vi.spyOn(sink, "readBlob");
      const read = vi.spyOn(sink, "read");
      session.push(packet(128), rate);
      await session.flush();
      await vi.waitFor(
        () =>
          expect(result.current.segments).toEqual([
            {
              take: 0,
              segment: 0,
              state: "saved",
              chunks: null,
              landFailed: false,
            },
          ]),
        { timeout: 5_000 },
      );
      expect(session.isWriting).toBe(true);
      expect(transport.put).toHaveBeenCalledTimes(1);
      expect(transport.put.mock.calls[0]?.[0]).toMatchObject({
        takeIndex: 0,
        segmentIndex: 0,
        joinOffsetMs: 37,
        final: true,
      });
      const rows = (await transport.status()).segments;
      expect(rows).toHaveLength(1);
      expect(rows[0]).toMatchObject({
        segment_index: 0,
        file_ack: true,
        landed: true,
        byte_length: 44 + 96 * 2,
      });
      expect(readBlob.mock.calls.map(([p]) => p)).not.toContain(path(1));
      expect(read.mock.calls.map(([p]) => p)).not.toContain(path(1));
      const pending = parseKeeperMeta(await sink.read(keeperMetaPath(path(1))));
      expect(pending).toMatchObject({ complete: false, joinOffsetMs: 39 });
      expect((await sink.read(path(1)))?.length).toBe(44 + 32 * 2);
    } finally {
      unmount();
      await session.dispose();
    }
  }, 10_000);

  it("seals an exact full segment while still recording without reserving an empty tail", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
    });
    await session.apply(gate());
    session.push(packet(96), rate);
    await session.flush();
    await vi.waitFor(() => expect(session.files).toHaveLength(1));
    expect(session.isWriting).toBe(true);
    expect(session.segmentsOpened(0)).toBe(1);
    await session.apply(gate({ recordingMs: 2 }));
    await session.apply(gate({ roomState: "stopped", recordingMs: 2 }));
    expect(session.files).toHaveLength(1);
    expect(
      await sink.nextSegmentIndex(ids.sessionId, 0, ids.participantId),
    ).toBe(1);
    expect((await complete(sink, 0)).meta.samplesWritten).toBe(96);
  });

  it.each([
    ["close", "stopped"],
    ["hash", "stopped"],
    ["close", "paused"],
    ["hash", "paused"],
  ] as const)(
    "drains continuation while earlier %s is held and fences %s",
    async (heldOperation, terminal) => {
      const sink = new MemorySink();
      const entered = deferred();
      const release = deferred();
      const originalOpen = sink.open.bind(sink);
      const originalReadBlob = sink.readBlob.bind(sink);
      sink.open = async (wavPath) => {
        const stream = await originalOpen(wavPath);
        if (wavPath !== path(0) || heldOperation !== "close") return stream;
        return {
          ...stream,
          close: async () => {
            entered.resolve();
            await release.promise;
            await stream.close();
          },
        };
      };
      sink.readBlob = async (wavPath) => {
        if (wavPath === path(0) && heldOperation === "hash") {
          entered.resolve();
          await release.promise;
        }
        return originalReadBlob(wavPath);
      };
      const session = new KeeperSession(sink, undefined, {
        maxSegmentSamples: 96,
      });
      await session.apply(gate());
      const a = packet(128);
      session.push(a, rate);
      await entered.promise;
      expect(session.isWriting).toBe(true);
      const b = packet(20, 128);
      session.push(b, rate);
      await vi.waitFor(async () =>
        expect((await sink.read(path(1)))?.length).toBe(44 + (32 + 20) * 2),
      );
      expect(session.files).toHaveLength(0);
      let settled = false;
      const stop = session
        .apply(gate({ roomState: terminal, recordingMs: 4 }))
        .then(() => {
          settled = true;
        });
      await vi.waitFor(() => expect(session.isWriting).toBe(false));
      session.push(packet(10), rate);
      expect(settled).toBe(false);
      release.resolve();
      await stop;
      expect(session.error).toBeNull();
      const first = await complete(sink, 0);
      const second = await complete(sink, 1);
      expect([...first.pcm, ...second.pcm]).toEqual([
        ...toKeeperPcm(a, rate),
        ...toKeeperPcm(b, rate),
      ]);
      expect(second.meta.joinOffsetMs).toBe(2);
      expect(session.files).toHaveLength(2);
    },
  );

  it.each(["close", "hash"] as const)(
    "retains the two recoverable files when an earlier detached %s fails and retry advances",
    async (operation) => {
      const sink = new MemorySink();
      const entered = deferred();
      const release = deferred();
      const failure = async () => {
        entered.resolve();
        await release.promise;
        throw new Error("synthetic keeper seal failed");
      };
      const originalOpen = sink.open.bind(sink);
      const originalReadBlob = sink.readBlob.bind(sink);
      sink.open = async (wavPath) => {
        const stream = await originalOpen(wavPath);
        return wavPath === path(0) && operation === "close"
          ? { ...stream, close: failure }
          : stream;
      };
      sink.readBlob = async (wavPath) => {
        if (wavPath === path(0) && operation === "hash") await failure();
        return originalReadBlob(wavPath);
      };
      const errors: Error[] = [];
      const reports: [number, number][] = [];
      const session = new KeeperSession(sink, (error) => errors.push(error), {
        maxSegmentSamples: 96,
        onSegmentOpen: (take, count) => reports.push([take, count]),
      });
      await session.apply(gate());
      session.push(packet(128), rate);
      await entered.promise;
      await vi.waitFor(async () =>
        expect((await sink.read(path(1)))?.length).toBe(44 + 32 * 2),
      );
      await session.apply(gate({ recordingMs: 100 }));
      release.resolve();
      await vi.waitFor(() =>
        expect(session.error?.message).toBe("synthetic keeper seal failed"),
      );
      expect(session.isWriting).toBe(false);
      expect(errors).toHaveLength(1);
      expect(session.files).toHaveLength(0);
      await session.retry();
      expect(session.error).toBeNull();
      expect(session.isWriting).toBe(true);
      session.push(packet(48, 128), rate);
      await session.apply(gate({ roomState: "stopped", recordingMs: 101 }));
      for (const [i, frames] of [96, 32].entries()) {
        const meta = parseKeeperMeta(await sink.read(keeperMetaPath(path(i))));
        expect(meta?.complete).toBe(false);
        expect((await sink.read(path(i)))?.length).toBe(44 + frames * 2);
      }
      expect(reports).toEqual([
        [0, 1],
        [0, 2],
        [0, 3],
      ]);
      expect(session.files.map((m) => m.segmentIndex)).toEqual([2]);
      expect((await complete(sink, 2)).meta).toMatchObject({
        segmentIndex: 2,
        joinOffsetMs: 100,
        samplesWritten: 48,
      });
    },
  );

  it("keeps pause/resume recording-clock offsets and reload reserves the next index", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
    });
    await session.apply(gate({ recordingMs: 10 }));
    session.push(packet(128), rate);
    await session.apply(gate({ roomState: "paused", recordingMs: 13 }));
    session.push(packet(64), rate);
    await session.apply(gate({ recordingMs: 60 }));
    session.push(packet(48, 128), rate);
    await session.apply(gate({ roomState: "stopped", recordingMs: 61 }));
    expect(
      session.files.map((m) => [
        m.segmentIndex,
        m.joinOffsetMs,
        m.samplesWritten,
      ]),
    ).toEqual([
      [0, 10, 96],
      [1, 12, 32],
      [2, 60, 48],
    ]);
    const reloaded = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 96,
    });
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    await reloaded.apply(gate({ recordingMs: 100 }));
    reloaded.push(packet(48, 176), rate);
    await reloaded.apply(gate({ roomState: "stopped", recordingMs: 101 }));
    expect((await complete(sink, 3)).meta).toMatchObject({
      joinOffsetMs: 100,
      segmentIndex: 3,
      samplesWritten: 48,
    });
  });

  it("does not invent clipping in a slice without hot samples across a single quantum", async () => {
    const sink = new MemorySink();
    const clipping: KeeperClipEvent[] = [];
    const session = new KeeperSession(sink, undefined, {
      maxSegmentSamples: 48,
      onClipping: (event) => clipping.push(event),
    });
    await session.apply(gate());
    const data = new Float32Array(128).fill(0.2);
    data[0] = 0.99;
    data[127] = 0.99;
    session.push(data, rate);
    await session.apply(gate({ roomState: "stopped", recordingMs: 3 }));
    const a = await complete(sink, 0);
    const b = await complete(sink, 1);
    const c = await complete(sink, 2);
    expect([...a.pcm, ...b.pcm, ...c.pcm]).toEqual([
      ...toKeeperPcm(data, rate),
    ]);
    expect(a.meta.clippingRegions).toEqual([{ startMs: 0, endMs: 1 }]);
    expect(b.meta.clippingRegions).toEqual([]);
    expect(c.meta.clippingRegions).toEqual([{ startMs: 0, endMs: 1 }]);
    expect(
      clipping.some((e) => e.segmentIndex === 1 && e.regions.length > 0),
    ).toBe(false);
  });
});
