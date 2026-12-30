import { setFlagsFromString } from "node:v8";
import { runInNewContext } from "node:vm";
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
import { stubSyncWorkers } from "../../test/fakeSyncWorker";
import type { VideoWriterSink } from "./videoKeeperRuntime";
import {
  computeFallbackDigest,
  createMemoryWriterSink,
} from "./videoKeeperWriterHelpers";

const MIB = 1024 * 1024;

function zeroWriter(reads: number[]): VideoWriterSink {
  return {
    open: async () => undefined,
    append: () => undefined,
    flush: async () => undefined,
    read: async (_segmentIndex, start, end) => {
      reads.push(end - start);
      return new Uint8Array(end - start);
    },
  };
}

describe("computeFallbackDigest", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reads at most one 16 MiB slice at a time", async () => {
    const reads: number[] = [];

    const digest = await computeFallbackDigest(zeroWriter(reads), 0, 40 * MIB);

    expect(Math.max(...reads)).toBeLessThanOrEqual(16 * MIB);
    expect(digest).toBe(bytesToHex(sha256(new Uint8Array(40 * MIB))));
  });

  it("hashes in a worker, off the page", async () => {
    vi.resetModules();
    const workers = stubSyncWorkers(createFakeSyncOpfs({ workerOnly: true }));
    const fresh = await import("./videoKeeperWriterHelpers");

    const digest = await fresh.computeFallbackDigest(
      zeroWriter([]),
      0,
      20 * MIB,
    );

    expect(digest).toBe(bytesToHex(sha256(new Uint8Array(20 * MIB))));
    expect(workers.map(({ worker }) => worker.types)).toEqual([
      ["hash", "hash"],
    ]);
  });

  it("returns the true sha without WebCrypto", async () => {
    vi.stubGlobal("crypto", undefined);

    const digest = await computeFallbackDigest(zeroWriter([]), 3, 1024);

    expect(digest).toBe(bytesToHex(sha256(new Uint8Array(1024))));
  });
});

describe("createMemoryWriterSink", () => {
  it("keeps a segment that holds data and opens the next free index", async () => {
    const writer = createMemoryWriterSink();
    await writer.open(0, "avc1");
    await writer.append(0, new Uint8Array([1, 2]));
    await writer.append(1, new Uint8Array([3]));

    const index = await writer.open(0, "avc1");

    expect(index).toBe(2);
    await writer.flush(0);
    expect(await writer.read(0, 0, 2)).toEqual(new Uint8Array([1, 2]));
  });
});

function fill(length: number, first: number): Uint8Array {
  return Uint8Array.from({ length }, (_, i) => first + i);
}

async function sinkWithThreeChunks() {
  const writer = createMemoryWriterSink();
  await writer.open(0, "avc1");
  for (const first of [0, 3, 6]) {
    await writer.append(0, fill(3, first));
    await writer.flush(0);
  }
  return writer;
}

describe("createMemoryWriterSink reads", () => {
  it("returns every byte in order after several flushes", async () => {
    const writer = await sinkWithThreeChunks();

    expect(await writer.read(0, 0, 9)).toEqual(fill(9, 0));
  });

  it("returns ranges that start and end inside chunks", async () => {
    const writer = await sinkWithThreeChunks();
    const whole = fill(9, 0);

    for (let start = -10; start <= 10; start += 1) {
      for (let end = -10; end <= 10; end += 1) {
        expect(await writer.read(0, start, end)).toEqual(
          whole.slice(start, end),
        );
      }
    }
  });

  it("shows nothing before flush and only flushed bytes after it", async () => {
    const writer = createMemoryWriterSink();
    await writer.open(0, "avc1");
    await writer.append(0, fill(3, 0));
    expect(await writer.read(0, 0, 3)).toEqual(new Uint8Array(0));

    await writer.flush(0);
    await writer.append(0, fill(3, 3));

    expect(await writer.read(0, 0, 6)).toEqual(fill(3, 0));
  });

  it("returns a copy of the appended bytes", async () => {
    const writer = createMemoryWriterSink();
    await writer.open(0, "avc1");
    const data = fill(3, 0);
    await writer.append(0, data);
    await writer.flush(0);
    data.fill(9);

    (await writer.read(0, 0, 3)).fill(7);

    expect(await writer.read(0, 0, 3)).toEqual(fill(3, 0));
  });

  it("does not hand out a flushed index again", async () => {
    const writer = await sinkWithThreeChunks();

    const index = await writer.open(0, "avc1");
    await writer.append(1, fill(3, 20));
    await writer.flush(1);

    expect(index).toBe(1);
    expect(await writer.read(0, 0, 9)).toEqual(fill(9, 0));
    expect(await writer.read(1, 0, 3)).toEqual(fill(3, 20));
  });

  it("holds each flushed byte once", async () => {
    setFlagsFromString("--expose-gc");
    const collect: () => void = runInNewContext("gc");
    const retained = async () => {
      for (let i = 0; i < 3; i += 1) {
        collect();
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      return process.memoryUsage().arrayBuffers;
    };
    const writer = createMemoryWriterSink();
    await writer.open(0, "avc1");
    const before = await retained();

    for (let i = 0; i < 16; i += 1) {
      await writer.append(0, new Uint8Array(MIB));
      await writer.flush(0);
    }

    expect((await retained()) - before).toBeLessThan(24 * MIB);
    expect((await writer.read(0, 0, 16 * MIB)).byteLength).toBe(16 * MIB);
  });
});
