import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { VideoWriterSink } from "./videoKeeperRuntime";
import { computeFallbackDigest } from "./videoKeeperWriterHelpers";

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
