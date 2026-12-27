import { describe, expect, it, vi } from "vitest";
import { audioReserveHeld } from "./audioReserve";
import {
  createCrashableVideoStorage,
  createOpfsVideoStorageBackend,
  createVideoOpfsWriter,
} from "./videoOpfsWriter";

vi.mock("./audioReserve", { spy: true });

describe("createVideoOpfsWriter", () => {
  it("hides uncommitted appended bytes from read() until flush() resolves", async () => {
    const storage = createCrashableVideoStorage();
    const writer = createVideoOpfsWriter(storage);

    await writer.open(0, "avc1.640028");
    await writer.append(0, new Uint8Array([1, 2, 3, 4]));

    // Unflushed bytes exist on disk buffer, yet durable read() returns empty.
    expect(storage.inspectRawFile(0)).toEqual(new Uint8Array([1, 2, 3, 4]));
    expect(writer.durableSizeBytes(0)).toBe(0);
    await expect(writer.read(0, 0, 10)).resolves.toEqual(new Uint8Array(0));

    await writer.flush(0);
    expect(writer.durableSizeBytes(0)).toBe(4);
    await expect(writer.read(0, 0, 4)).resolves.toEqual(
      new Uint8Array([1, 2, 3, 4]),
    );

    // Next pending fragment stays hidden until flushed.
    await writer.append(0, new Uint8Array([5, 6, 7]));
    await expect(writer.read(0, 0, 10)).resolves.toEqual(
      new Uint8Array([1, 2, 3, 4]),
    );

    await writer.closeAll();
  });

  it("never overwrites a segment that already holds bytes", async () => {
    const storage = createCrashableVideoStorage();
    const first = createVideoOpfsWriter(storage);
    await first.open(0, "avc1.640028");
    await first.append(0, new Uint8Array([1, 2, 3]));
    await first.flush(0);
    await first.closeAll();

    const second = createVideoOpfsWriter(storage);
    await expect(second.open(0, "avc1.640028")).resolves.toBe(1);
    await second.append(1, new Uint8Array([4]));
    await second.flush(1);

    await expect(second.open(1, "avc1.640028")).resolves.toBe(2);
    expect(storage.inspectRawFile(0)).toEqual(new Uint8Array([1, 2, 3]));
    await expect(second.read(1, 0, 1)).resolves.toEqual(new Uint8Array([4]));
    await second.closeAll();
  });

  it("truncates uncommitted tail bytes beyond durableLenBytes on recovery", async () => {
    const storage = createCrashableVideoStorage();
    const writer1 = createVideoOpfsWriter(storage);

    await writer1.open(2, "avc1.640028");
    await writer1.append(2, new Uint8Array([10, 20, 30, 40]));
    await writer1.flush(2);
    // Mid-write unflushed tail bytes + abrupt tab-kill partial write.
    await writer1.append(2, new Uint8Array([99, 98]));
    storage.simulateCrashWrite(2, new Uint8Array([255, 254, 253]));

    expect(storage.inspectRawFile(2).byteLength).toBe(9);

    // Simulate process restart with fresh writer against surviving storage.
    const writer2 = createVideoOpfsWriter(storage);
    await expect(writer2.observedSizeBytes(2)).resolves.toBe(9);

    const report = await writer2.recoverDurableSegment(2, 4);
    expect(report).toEqual({
      segmentIndex: 2,
      observedBytes: 9,
      truncatedToBytes: 4,
      discardedTrailingBytes: 5,
    });
    expect(writer2.durableSizeBytes(2)).toBe(4);
    await expect(writer2.read(2, 0, 10)).resolves.toEqual(
      new Uint8Array([10, 20, 30, 40]),
    );
    expect(storage.inspectRawFile(2)).toEqual(new Uint8Array([10, 20, 30, 40]));
    await writer2.closeAll();
  });

  it("refuses a folder name that leaves the recording", () => {
    expect(() =>
      createOpfsVideoStorageBackend({
        sessionId: "../bad",
        takeIndex: 0,
        participantId: "p1",
      }),
    ).toThrow(/invalid keeper path part/);
  });

  it("falls back cleanly to createWritable when SyncAccessHandle is unavailable", async () => {
    let stored = new Uint8Array(0);
    const makeDir = (): FileSystemDirectoryHandle =>
      ({
        getDirectoryHandle: async () => makeDir(),
        getFileHandle: async () =>
          ({
            createWritable: async () => {
              let cursor = 0;
              return {
                seek: async (pos: number) => {
                  cursor = pos;
                },
                write: async (buf: ArrayBuffer) => {
                  const bytes = new Uint8Array(buf);
                  const next = new Uint8Array(
                    Math.max(stored.byteLength, cursor + bytes.byteLength),
                  );
                  next.set(stored, 0);
                  next.set(bytes, cursor);
                  stored = next;
                },
                truncate: async (len: number) => {
                  stored = stored.slice(0, len);
                },
                close: async () => undefined,
                abort: async () => undefined,
              };
            },
            getFile: async () =>
              ({
                size: stored.byteLength,
                slice: (s: number, e: number) => ({
                  arrayBuffer: async () => stored.slice(s, e).buffer,
                }),
              }) as unknown as File,
          }) as unknown as FileSystemFileHandle,
      }) as unknown as FileSystemDirectoryHandle;

    const writer = createVideoOpfsWriter(
      createOpfsVideoStorageBackend({
        sessionId: "sess-2",
        takeIndex: 0,
        participantId: "p2",
        root: makeDir(),
      }),
    );
    await writer.open(0, "avc1.42E01E");
    await writer.append(0, new Uint8Array([42, 43, 44]));
    await writer.flush(0);
    await expect(writer.read(0, 1, 3)).resolves.toEqual(
      new Uint8Array([43, 44]),
    );
    vi.mocked(audioReserveHeld).mockResolvedValue(false);
    await expect(writer.append(0, new Uint8Array([45]))).rejects.toMatchObject({
      name: "QuotaExceededError",
    });
    expect(stored).toHaveLength(3);
    await writer.closeAll();
  });
});
