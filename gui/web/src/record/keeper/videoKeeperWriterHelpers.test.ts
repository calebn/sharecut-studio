import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { afterEach, describe, expect, it, vi } from "vitest";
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
