import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { last } from "../../test/at";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  type FakeSyncOpfsOptions,
  patternBytes,
} from "../../test/fakeSyncOpfs";
import {
  type FakeSyncWorker,
  fakeSyncWorker,
  stubSyncWorkers,
} from "../../test/fakeSyncWorker";
import { createVideoFiles } from "./videoFiles";
import {
  createOpfsVideoStorageBackend,
  createVideoOpfsWriter,
} from "./videoOpfsWriter";

const DIR = "Sharecut Recordings/s1/0/p1";
const MP4 = `${DIR}/video-0.mp4`;
const JSON_PATH = `${DIR}/video-0.json`;
const hex = (bytes: Uint8Array) => bytesToHex(sha256(bytes));

/** A page as in browsers, where only a worker gets a sync access handle. */
function page(
  options: Pick<FakeSyncOpfsOptions, "writable" | "lockedRead" | "lockedError">,
  worker: Parameters<typeof fakeSyncWorker>[1] = {},
) {
  const fs = createFakeSyncOpfs({ workerOnly: true, ...options });
  return { ...writerOver(fs, worker), fs };
}

function writerOver(
  fs: FakeSyncOpfs,
  worker: Parameters<typeof fakeSyncWorker>[1] = {},
) {
  const workers: FakeSyncWorker[] = [];
  const files = createVideoFiles(
    () => {
      const next = fakeSyncWorker(fs, worker);
      workers.push(next);
      return next;
    },
    { canFallBack: () => false },
  );
  const writer = createVideoOpfsWriter(
    createOpfsVideoStorageBackend(
      { sessionId: "s1", takeIndex: 0, participantId: "p1", root: fs.root },
      files,
    ),
    undefined,
    files.digest,
  );
  return { workers, files, writer };
}

const onPage = (fs: FakeSyncOpfs) =>
  fs.log.filter((op) => op.startsWith("writable."));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("a guest's video file", () => {
  it.each([
    ["Safari before 26, without createWritable", false],
    ["Chrome and Safari 26, with createWritable", true],
  ])(
    "is written, read and hashed in workers in %s",
    async (_name, writable) => {
      const { fs, writer } = page({ writable, lockedRead: "throws" });
      const parts = [patternBytes(300, 1), patternBytes(200, 2)];
      const whole = new Uint8Array([...parts[0]!, ...parts[1]!]);

      await expect(writer.open(0, "avc1")).resolves.toBe(0);
      await writer.append(0, parts[0]!);
      await expect(writer.read(0, 0, 300)).resolves.toHaveLength(0);
      await writer.flush(0);
      await writer.append(0, parts[1]!);
      await expect(writer.read(0, 100, 500)).resolves.toEqual(
        parts[0]!.slice(100),
      );
      await writer.flush(0);

      await writer.close?.(0);
      await expect(writer.digest?.(0, 500)).resolves.toBe(hex(whole));
      await expect(writer.read(0, 250, 500)).resolves.toEqual(whole.slice(250));
      expect(onPage(fs)).toEqual([]);
      const dir = await fs.root.getDirectoryHandle("Sharecut Recordings");
      expect(fs.bytes(MP4)).toEqual(whole);
      // A sealed file is free, or it could never be removed to save space.
      await expect(
        dir
          .getDirectoryHandle("s1")
          .then((next) => next.getDirectoryHandle("0"))
          .then((next) => next.getDirectoryHandle("p1"))
          .then((next) => next.removeEntry("video-0.mp4")),
      ).resolves.toBeUndefined();
    },
  );

  it("costs the disk its own size, not a copy of itself for every fragment", async () => {
    // A 5 minute 1080p30 segment, 375 MB in 2 s fragments, at 1 : 1000.
    const record = async (writer: ReturnType<typeof page>["writer"]) => {
      await writer.open(0, "avc1");
      for (let i = 0; i < 150; i += 1) {
        await writer.append(0, patternBytes(2_500, i));
        await writer.flush(0);
      }
      await writer.close?.(0);
    };
    const worker = page({ writable: true });
    await record(worker.writer);
    const copying = page({ writable: true }, { supported: false });
    await record(copying.writer);

    expect(worker.fs.bytes(MP4)).toEqual(copying.fs.bytes(MP4));
    expect(worker.fs.diskBytes()).toBe(375_000);
    expect(copying.fs.diskBytes()).toBe(28_312_500);
  });

  it("falls back to createWritable only where the browser has it", async () => {
    const old = page({ writable: true }, { supported: false });
    await old.writer.open(0, "avc1");
    await old.writer.append(0, patternBytes(10, 1));
    await old.writer.flush(0);
    expect(old.fs.bytes(MP4)).toEqual(patternBytes(10, 1));

    const neither = page({ writable: false }, { supported: false });
    await expect(neither.writer.open(0, "avc1")).rejects.toThrow(
      "In-place OPFS writes are unavailable.",
    );
  });

  it("goes on in a new worker when one breaks down between two fragments", async () => {
    const { fs, writer, workers } = page({});
    await writer.open(0, "avc1");
    await writer.append(0, patternBytes(10, 1));
    await writer.flush(0);
    last(workers).crash();
    await writer.append(0, patternBytes(10, 2));
    last(workers).crash();
    await writer.flush(0);

    expect(fs.bytes(MP4)).toEqual(
      new Uint8Array([...patternBytes(10, 1), ...patternBytes(10, 2)]),
    );
    expect(writer.durableSizeBytes(0)).toBe(20);
  });

  it("reports a fragment that cannot be written, and keeps the ones before it", async () => {
    const { fs, writer } = page({});
    await writer.open(0, "avc1");
    await writer.append(0, patternBytes(10, 1));
    await writer.flush(0);
    fs.inject({ path: MP4, op: "write", run: tearThenFail(fs) });
    fs.inject({ path: MP4, op: "write", run: tearThenFail(fs) });
    await expect(writer.append(0, patternBytes(10, 2))).rejects.toThrow("full");
    await writer.flush(0);
    await writer.close?.(0);

    expect(fs.bytes(MP4)).toEqual(patternBytes(10, 1));
    await expect(writer.digest?.(0, 10)).resolves.toBe(
      hex(patternBytes(10, 1)),
    );
  });

  it("gives up on a disk that never answers, and frees the file", async () => {
    vi.useFakeTimers();
    const fs = createFakeSyncOpfs({ workerOnly: true });
    const engine = fs.engine();
    const { writer } = writerOver(fs, {
      engine: {
        openHandle: async (path, how) => ({
          ...(await engine.openHandle(path, how)),
          write: () => new Promise<number>(() => undefined),
        }),
      },
    });
    await writer.open(0, "avc1");
    const append = expect(
      writer.append(0, patternBytes(10, 1)),
    ).rejects.toThrow("timed out");
    await vi.advanceTimersByTimeAsync(60_000);
    await append;
    await expect(writerOver(fs).writer.open(0, "avc1")).resolves.toBe(0);
  });

  it.each([
    ["Chrome", "NoModificationAllowedError"],
    ["Safari", "InvalidStateError"],
  ] as const)(
    "takes the next number when something else has the file open in %s",
    async (_name, lockedError) => {
      const { fs, writer } = page({ lockedError });
      fs.seed(MP4, new Uint8Array());
      fs.hold(MP4);
      await expect(writer.open(0, "avc1")).resolves.toBe(1);
    },
  );

  it("keeps every flushed byte when the page is killed", async () => {
    const { fs, writer } = page({});
    await writer.open(0, "avc1");
    await writer.append(0, patternBytes(10, 1));
    await writer.flush(0);
    await writer.append(0, patternBytes(10, 2));
    fs.restart();

    const reloaded = writerOver(fs).writer;
    expect(fs.bytes(MP4)).toEqual(patternBytes(10, 1));
    await expect(reloaded.open(0, "avc1")).resolves.toBe(1);
    await expect(reloaded.recoverDurableSegment(0, 8)).resolves.toEqual({
      segmentIndex: 0,
      observedBytes: 10,
      truncatedToBytes: 8,
      discardedTrailingBytes: 2,
    });
    await expect(reloaded.read(0, 0, 10)).resolves.toEqual(
      patternBytes(10, 1).slice(0, 8),
    );
  });

  it("refuses to go on in a file that lost bytes", async () => {
    const { fs, writer } = page({});
    await writer.open(0, "avc1");
    await writer.append(0, patternBytes(10, 1));
    await writer.flush(0);
    await writer.close?.(0);
    fs.seed(MP4, patternBytes(4, 1));

    await expect(writer.append(0, patternBytes(10, 2))).rejects.toThrow(
      "shorter",
    );
    await expect(writer.digest?.(0, 10)).rejects.toThrow("shorter");
    expect(fs.bytes(MP4)).toEqual(patternBytes(4, 1));
  });
});

describe("a segment's record", () => {
  it("has the time of a worker's start and of a fragment on a slow disk", async () => {
    vi.useFakeTimers();
    const fs = createFakeSyncOpfs({ workerOnly: true });
    const engine = fs.engine();
    const { files } = writerOver(fs, {
      engine: {
        openHandle: async (path, how) => {
          if (path === JSON_PATH) {
            await new Promise((resolve) => setTimeout(resolve, 14_000));
          }
          return engine.openHandle(path, how);
        },
      },
    });
    const written = files.writeFile(JSON_PATH, patternBytes(10, 1));
    written.catch(() => undefined);
    await vi.advanceTimersByTimeAsync(14_500);
    await expect(written).resolves.toBeUndefined();
    expect(fs.bytes(JSON_PATH)).toEqual(patternBytes(10, 1));
  });
});

/** Half of the bytes reach the file, then the disk is full. */
function tearThenFail(fs: FakeSyncOpfs) {
  return () => {
    fs.seed(MP4, patternBytes(15, 1));
    throw new DOMException("disk full", "QuotaExceededError");
  };
}

describe("the video hash", () => {
  const file = (size: number) => {
    const bytes = new Uint8Array(size).fill(7);
    const sizes: number[] = [];
    const slice = (start: number, end: number) => {
      const part = bytes.slice(start, end);
      sizes.push(part.byteLength);
      return {
        size: part.byteLength,
        arrayBuffer: async () => part.buffer,
      };
    };
    return { blob: { size, slice } as unknown as Blob, bytes, sizes };
  };
  const MIB = 1024 * 1024;

  it("is taken in a worker, one 16 MiB part at a time", async () => {
    const { files, workers } = page({});
    const { blob, bytes, sizes } = file(40 * MIB);
    await expect(files.digest(blob)).resolves.toBe(hex(bytes));
    expect(sizes).toEqual([16 * MIB, 16 * MIB, 8 * MIB]);
    expect(workers.map((worker) => worker.types)).toEqual([
      ["hash", "hash", "hash"],
    ]);
  });

  it("is taken on the page when the worker breaks down", async () => {
    const { files, workers } = page({});
    const { blob, bytes } = file(20 * MIB);
    let checks = 0;
    const digest = files.digest(blob, () => {
      checks += 1;
      if (checks === 2) last(workers).crash();
    });
    await expect(digest).resolves.toBe(hex(bytes));
  });

  it("stops between two parts when it is told to", async () => {
    const { files, workers } = page({});
    const { blob } = file(40 * MIB);
    let checks = 0;
    const digest = files.digest(blob, () => {
      checks += 1;
      if (checks > 1) throw new Error("not now");
    });
    await expect(digest).rejects.toThrow("not now");
    expect(last(workers).types).toEqual(["hash"]);
  });
});

describe("the video workers", () => {
  it("are not the ones audio writes in", async () => {
    vi.resetModules();
    const fs = createFakeSyncOpfs({ workerOnly: true });
    const started = stubSyncWorkers(fs);
    const { sharedVideoFiles } = await import("./videoFiles");
    const { sharedKeeperSyncWriter } = await import("./syncWriterClient");
    await sharedVideoFiles().open(MP4);
    await sharedKeeperSyncWriter().open(`${DIR}/0.wav`);

    expect(started.slice(0, 2).map(({ name }) => name)).toEqual([
      "sharecut-video-writer",
      "sharecut-keeper-writer",
    ]);
  });
});
