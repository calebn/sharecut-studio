import { Blob as NodeBlob } from "node:buffer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createFakeSyncOpfs,
  FAKE_KEEPER_DIR,
  type FakeSyncOpfs,
  loopbackSyncWriter,
  patternBytes,
  testJournal,
} from "../../test/fakeSyncOpfs";
import { keeperMetaBytes } from "../../test/keepers";
import { sha256Hex } from "./fingerprint";
import { holdKeeperReclaim } from "./reclaim";
import {
  type ByteSink,
  createOpfsSink,
  type KeeperMeta,
  keeperMetaComplete,
  keeperMetaMatchesPath,
  keeperMetaPath,
  keeperSegmentPaths,
  keeperWavPath,
  MAX_KEEPER_SEGMENTS,
  MAX_KEEPER_TAKES,
  MemorySink,
  missingKeeperWavState,
  OpfsUnavailableError,
  ORPHAN_KEEPER_RETENTION_MS,
  parseKeeperMeta,
  prunedKeeperMarker,
  pruneExpiredKeeperWavs,
  removeBestEffort,
  roomToneWavPath,
  writeKeeperMeta,
} from "./store";
import type { SyncWriterClient } from "./syncWriterClient";
import { SyncWriterUnavailableError } from "./syncWriterProtocol";

type FakeWritable = {
  write: ReturnType<typeof vi.fn>;
  seek: ReturnType<typeof vi.fn>;
  truncate: ReturnType<typeof vi.fn>;
  abort: ReturnType<typeof vi.fn>;
  close: ReturnType<typeof vi.fn>;
};

function fakeWritable(failWrite = false): FakeWritable {
  let writes = 0;
  return {
    // The first write is the readiness probe inside createOpfsSink.
    write: vi.fn(async () => {
      writes += 1;
      if (failWrite && writes > 1) throw new Error("quota exceeded");
    }),
    seek: vi.fn(async () => undefined),
    truncate: vi.fn(async () => undefined),
    abort: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
  };
}

async function opfsSinkWith(
  writable: FakeWritable,
  options: Parameters<typeof createOpfsSink>[0] = {},
) {
  const createWritable = vi.fn(async () => writable);
  const root = {
    getDirectoryHandle: vi.fn(async () => root),
    getFileHandle: vi.fn(async (name: string) => {
      if (name.endsWith(".pending"))
        throw new DOMException(name, "NotFoundError");
      return { createWritable };
    }),
    removeEntry: vi.fn(async () => undefined),
  };
  vi.stubGlobal("navigator", {
    storage: { getDirectory: async () => root },
  });
  const sink = await createOpfsSink(options);
  writable.close.mockClear();
  return { sink, createWritable };
}

describe("createOpfsSink open", () => {
  const stream = { write: vi.fn(), close: vi.fn() };
  const path = "Sharecut Recordings/a/0/p/0.wav";

  it("prefers the in-place sync writer", async () => {
    const writable = fakeWritable();
    try {
      const syncWriter = {
        open: vi.fn(async () => stream),
        probe: vi.fn(async () => undefined),
      } as unknown as SyncWriterClient;
      const { sink, createWritable } = await opfsSinkWith(writable, {
        syncWriter,
      });
      const probeCalls = createWritable.mock.calls.length;
      const opened = await sink.open(path);
      const bytes = new Uint8Array([1]);
      await opened.write(bytes, 0);
      expect(stream.write).toHaveBeenCalledWith(bytes, 0);
      await opened.close();
      expect(stream.close).toHaveBeenCalled();
      expect(createWritable).toHaveBeenCalledTimes(probeCalls);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("falls back to createWritable when unavailable", async () => {
    const writable = fakeWritable();
    try {
      const syncWriter = {
        open: vi.fn(async () => {
          throw new SyncWriterUnavailableError("failed");
        }),
        probe: vi.fn(async () => undefined),
      } as unknown as SyncWriterClient;
      const { sink, createWritable } = await opfsSinkWith(writable, {
        syncWriter,
      });
      await sink.open(path);
      expect(createWritable).toHaveBeenLastCalledWith();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("rethrows a real writer error without falling back", async () => {
    const writable = fakeWritable();
    try {
      const syncWriter = {
        open: vi.fn(async () => {
          throw new Error("locked");
        }),
        probe: vi.fn(async () => undefined),
      } as unknown as SyncWriterClient;
      const { sink, createWritable } = await opfsSinkWith(writable, {
        syncWriter,
      });
      const probeCalls = createWritable.mock.calls.length;
      await expect(sink.open(path)).rejects.toThrow("locked");
      expect(createWritable).toHaveBeenCalledTimes(probeCalls);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("uses createWritable directly when the sync writer is disabled", async () => {
    const writable = fakeWritable();
    try {
      const { sink, createWritable } = await opfsSinkWith(writable, {
        syncWriter: null,
      });
      await sink.open(path);
      expect(createWritable).toHaveBeenLastCalledWith();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("createOpfsSink", () => {
  it("identifies an environment without OPFS before recording", async () => {
    vi.stubGlobal("navigator", { storage: {} });
    try {
      await expect(createOpfsSink()).rejects.toBeInstanceOf(
        OpfsUnavailableError,
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("probes a writable OPFS file and removes it before returning a sink", async () => {
    const writable = {
      write: vi.fn(async (_data: unknown) => undefined),
      close: vi.fn(async () => undefined),
    };
    const root = {
      getDirectoryHandle: vi.fn(async () => root),
      getFileHandle: vi.fn(async () => ({
        createWritable: async () => writable,
      })),
      removeEntry: vi.fn(async () => undefined),
    };
    vi.stubGlobal("navigator", {
      storage: { getDirectory: async () => root },
    });
    try {
      const sink = await createOpfsSink();
      expect(root.getDirectoryHandle).toHaveBeenCalledWith(
        "Sharecut Recordings",
        { create: true },
      );
      expect(root.getFileHandle).toHaveBeenCalledWith(
        expect.stringMatching(/^\.sharecut-opfs-probe-/),
        { create: true },
      );
      expect(writable.write).toHaveBeenCalledWith(new Uint8Array([0]));
      expect(writable.close).toHaveBeenCalledOnce();
      expect(root.removeEntry).toHaveBeenCalledWith(
        expect.stringMatching(/^\.sharecut-opfs-probe-/),
      );
      await sink.write(
        "Sharecut Recordings/a/0/p/0.json",
        new Uint8Array([7, 8]),
      );
      expect(
        Array.from(
          new Uint8Array(writable.write.mock.lastCall?.[0] as ArrayBuffer),
        ),
      ).toEqual([7, 8]);
      expect(writable.close).toHaveBeenCalledTimes(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("rejects when the OPFS probe cannot write", async () => {
    const failure = new Error("quota exceeded");
    const writable = {
      write: vi.fn(async () => Promise.reject(failure)),
      close: vi.fn(async () => undefined),
    };
    const root = {
      getDirectoryHandle: vi.fn(async () => root),
      getFileHandle: vi.fn(async () => ({
        createWritable: async () => writable,
      })),
      removeEntry: vi.fn(async () => undefined),
    };
    vi.stubGlobal("navigator", {
      storage: { getDirectory: async () => root },
    });
    try {
      await expect(createOpfsSink()).rejects.toBe(failure);
      expect(writable.close).toHaveBeenCalledOnce();
      expect(root.removeEntry).toHaveBeenCalledWith(
        expect.stringMatching(/^\.sharecut-opfs-probe-/),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("createOpfsSink writes", () => {
  it("aborts instead of committing a failed whole-file write", async () => {
    const writable = fakeWritable(true);
    try {
      const { sink } = await opfsSinkWith(writable);
      await expect(
        sink.write("Sharecut Recordings/a/0/p/0.json", new Uint8Array([1])),
      ).rejects.toThrow("quota exceeded");
      expect(writable.abort).toHaveBeenCalledOnce();
      expect(writable.close).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("patches a header in place, keeping the existing PCM", async () => {
    const writable = fakeWritable();
    try {
      const { sink, createWritable } = await opfsSinkWith(writable);
      await sink.rewriteHeader?.(
        "Sharecut Recordings/a/0/p/0.wav",
        new Uint8Array(44),
        48,
      );
      expect(createWritable).toHaveBeenLastCalledWith({
        keepExistingData: true,
      });
      expect(writable.truncate).toHaveBeenCalledWith(48);
      expect(writable.seek).toHaveBeenCalledWith(0);
      expect(writable.close).toHaveBeenCalledOnce();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("aborts a failed header patch", async () => {
    const writable = fakeWritable();
    writable.truncate.mockRejectedValueOnce(new Error("locked"));
    try {
      const { sink } = await opfsSinkWith(writable);
      await expect(
        sink.rewriteHeader?.(
          "Sharecut Recordings/a/0/p/0.wav",
          new Uint8Array(44),
          48,
        ),
      ).rejects.toThrow("locked");
      expect(writable.abort).toHaveBeenCalledOnce();
      expect(writable.close).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("keeper metadata", () => {
  const meta: KeeperMeta = {
    sessionId: "cool-room",
    takeIndex: 1,
    participantId: "p_g",
    segmentIndex: 2,
    sampleRate: 48_000,
    joinOffsetMs: 1500,
    samplesWritten: 10,
    complete: true,
  };
  const wavPath = keeperWavPath(meta);

  it("round-trips through the single writer", async () => {
    const sink = new MemorySink();
    await writeKeeperMeta(sink, wavPath, meta);
    expect(parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)))).toEqual(
      meta,
    );
  });

  it("keeps pending metadata uncompleted until the writer finalizes it", async () => {
    const sink = new MemorySink();
    await writeKeeperMeta(sink, wavPath, { ...meta, complete: false });
    const pending = await sink.read(keeperMetaPath(wavPath));
    expect(parseKeeperMeta(pending)).toEqual({ ...meta, complete: false });
    expect(keeperMetaComplete(pending)).toBe(false);
    expect(await missingKeeperWavState(sink, wavPath)).toBe("missing");

    await writeKeeperMeta(sink, wavPath, meta);
    const finalized = await sink.read(keeperMetaPath(wavPath));
    expect(parseKeeperMeta(finalized)).toEqual(meta);
    expect(keeperMetaComplete(finalized)).toBe(true);
    expect(await missingKeeperWavState(sink, wavPath)).toBe("reclaimed");
  });

  it("round-trips valid clip regions and rejects malformed ones", () => {
    const withRegions = {
      ...meta,
      clippingRegions: [{ startMs: 1, endMs: 5 }],
    };
    const enc = (v: unknown) => new TextEncoder().encode(JSON.stringify(v));
    expect(parseKeeperMeta(enc(withRegions))).toEqual(withRegions);
    expect(
      parseKeeperMeta(enc({ ...meta, clippingRegions: [] }))?.clippingRegions,
    ).toEqual([]);
    expect(
      parseKeeperMeta(
        enc({ ...meta, clippingRegions: [{ startMs: 5, endMs: 1 }] }),
      ),
    ).toBeNull();
    expect(parseKeeperMeta(enc({ ...meta, clippingRegions: "x" }))).toBeNull();
    expect(parseKeeperMeta(enc(meta))?.clippingRegions).toBeUndefined();
    expect(
      parseKeeperMeta(enc({ ...meta, clippingTruncated: true }))
        ?.clippingTruncated,
    ).toBe(true);
    expect(
      parseKeeperMeta(enc({ ...meta, clippingTruncated: "yes" })),
    ).toBeNull();
  });

  it("rejects metadata without explicit completion and retains modern completion", () => {
    const { complete: _omit, ...legacy } = meta;
    const bytes = new TextEncoder().encode(JSON.stringify(legacy));
    expect(parseKeeperMeta(bytes)).toBeNull();
    expect(keeperMetaComplete(bytes)).toBe(false);
    expect(
      parseKeeperMeta(new TextEncoder().encode(JSON.stringify(meta))),
    ).toEqual(meta);
  });

  it.each([
    ["missing bytes", null],
    ["invalid JSON", "{"],
    ["non-object", "3"],
    ["string index", JSON.stringify({ ...meta, takeIndex: "1" })],
    ["negative samples", JSON.stringify({ ...meta, samplesWritten: -1 })],
    ["other rate", JSON.stringify({ ...meta, sampleRate: 44_100 })],
    ["negative offset", JSON.stringify({ ...meta, joinOffsetMs: -1 })],
    ["non-boolean complete", JSON.stringify({ ...meta, complete: "yes" })],
  ])("rejects %s", (_label, text) => {
    expect(
      parseKeeperMeta(text === null ? null : new TextEncoder().encode(text)),
    ).toBeNull();
  });

  it("matches metadata to its path through keeperWavPath", () => {
    expect(keeperMetaMatchesPath(meta, wavPath)).toBe(true);
    expect(keeperMetaMatchesPath({ ...meta, segmentIndex: 3 }, wavPath)).toBe(
      false,
    );
    expect(keeperMetaMatchesPath({ ...meta, sessionId: "../x" }, wavPath)).toBe(
      false,
    );
  });
});

describe("keeperSegmentPaths", () => {
  async function collect(sink: MemorySink, lastTake: number) {
    const out: string[] = [];
    for await (const ref of keeperSegmentPaths(sink, "s", "p", lastTake)) {
      out.push(`${ref.takeIndex}/${ref.segmentIndex}`);
    }
    return out;
  }

  it("walks every take and segment in order", async () => {
    const sink = new MemorySink();
    await sink.write(
      keeperWavPath({
        sessionId: "s",
        takeIndex: 0,
        participantId: "p",
        segmentIndex: 1,
      }),
      new Uint8Array(),
    );
    await sink.write(
      keeperWavPath({
        sessionId: "s",
        takeIndex: 1,
        participantId: "p",
        segmentIndex: 0,
      }),
      new Uint8Array(),
    );
    expect(await collect(sink, 1)).toEqual(["0/0", "0/1", "1/0"]);
  });

  it("caps enumeration against stray names and huge take indexes", async () => {
    const sink = new MemorySink();
    await sink.write(
      "Sharecut Recordings/s/0/p/999999999.json",
      new Uint8Array(),
    );
    const nextSegmentIndex = vi.spyOn(sink, "nextSegmentIndex");
    const refs = await collect(sink, 1e9);
    expect(refs).toHaveLength(MAX_KEEPER_SEGMENTS);
    expect(nextSegmentIndex).toHaveBeenCalledTimes(MAX_KEEPER_TAKES);
  });
});

describe("keeperWavPath", () => {
  it("keys files by session/take/participant/segment", () => {
    expect(
      keeperWavPath({
        sessionId: "cool-room",
        takeIndex: 1,
        participantId: "p_g",
        segmentIndex: 2,
      }),
    ).toBe("Sharecut Recordings/cool-room/1/p_g/2.wav");
  });

  it("rejects path traversal", () => {
    expect(() =>
      keeperWavPath({
        sessionId: "../etc",
        takeIndex: 0,
        participantId: "p_g",
        segmentIndex: 0,
      }),
    ).toThrow(/invalid keeper path/);
  });

  it("guards take and segment indexes", () => {
    expect(() =>
      keeperWavPath({
        sessionId: "cool-room",
        takeIndex: 0,
        participantId: "p_g",
        segmentIndex: Number.NaN,
      }),
    ).toThrow(/invalid keeper path/);
  });
});

describe("roomToneWavPath", () => {
  it("keys the bed under Sharecut Recordings/{session}/room-tone/", () => {
    expect(roomToneWavPath("cool-room", "p_g")).toBe(
      "Sharecut Recordings/cool-room/room-tone/p_g.wav",
    );
  });

  it("rejects path traversal", () => {
    expect(() => roomToneWavPath("../etc", "p_g")).toThrow(
      /invalid keeper path/,
    );
  });
});

describe("MemorySink", () => {
  it("round-trips bytes", async () => {
    const sink = new MemorySink();
    await sink.write("a/b.wav", new Uint8Array([1, 2, 3]));
    expect(await sink.read("a/b.wav")).toEqual(new Uint8Array([1, 2, 3]));
    await sink.remove("a/b.wav");
    expect(await sink.read("a/b.wav")).toBeNull();
    expect(await sink.read("missing")).toBeNull();
  });

  it("counts the next segment from existing wav names", async () => {
    const sink = new MemorySink();
    await sink.write(
      "Sharecut Recordings/cool-room/0/p_g/0.wav",
      new Uint8Array([1]),
    );
    await sink.write(
      "Sharecut Recordings/cool-room/0/p_g/2.wav",
      new Uint8Array([1]),
    );
    expect(await sink.nextSegmentIndex("cool-room", 0, "p_g")).toBe(3);
    expect(await sink.nextSegmentIndex("cool-room", 1, "p_g")).toBe(0);
  });

  it("patches a header in place and truncates to the kept length", async () => {
    const sink = new MemorySink();
    await sink.write("a.wav", new Uint8Array([9, 9, 1, 2, 3]));
    await sink.rewriteHeader("a.wav", new Uint8Array([7, 7]), 4);
    expect(await sink.read("a.wav")).toEqual(new Uint8Array([7, 7, 1, 2]));
    await expect(
      sink.rewriteHeader("missing.wav", new Uint8Array([1]), 1),
    ).rejects.toThrow("not found");
    expect(await (await sink.readBlob("a.wav"))?.arrayBuffer()).toEqual(
      new Uint8Array([7, 7, 1, 2]).buffer,
    );
    expect(await sink.readBlob("missing.wav")).toBeNull();
  });

  it("keeps pending or completion metadata in the segment index without its WAV", async () => {
    const sink = new MemorySink();
    await sink.write(
      "Sharecut Recordings/cool-room/0/p_g/3.json",
      new Uint8Array([1]),
    );
    expect(await sink.nextSegmentIndex("cool-room", 0, "p_g")).toBe(4);
  });

  it("prunes only expired metadata-free WAVs after capture settles and reserves their indexes", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room", takeIndex: 0, participantId: "guest" };
    const old = keeperWavPath({ ...ids, segmentIndex: 0 });
    const recent = keeperWavPath({ ...ids, segmentIndex: 1 });
    const pending = keeperWavPath({ ...ids, segmentIndex: 2 });
    await sink.write(old, new Uint8Array([1]));
    await sink.write(recent, new Uint8Array([2]));
    await sink.write(pending, new Uint8Array([3]));
    await sink.write(keeperMetaPath(pending), keeperMetaBytes(ids, false));
    const now = Date.now();
    sink.modified.set(old, now - ORPHAN_KEEPER_RETENTION_MS - 1);
    sink.modified.set(pending, now - ORPHAN_KEEPER_RETENTION_MS - 1);
    expect(await pruneExpiredKeeperWavs(sink, () => false, now)).toMatchObject({
      pruned: 0,
    });
    expect(await pruneExpiredKeeperWavs(sink, () => true, now)).toMatchObject({
      pruned: 1,
    });
    expect(await sink.read(old)).toBeNull();
    expect(await sink.read(recent)).not.toBeNull();
    expect(await sink.read(pending)).not.toBeNull();
    expect(prunedKeeperMarker(await sink.read(keeperMetaPath(old)), old)).toBe(
      true,
    );
    expect(await missingKeeperWavState(sink, old)).toBe("pruned");
    expect(await sink.nextSegmentIndex("room", 0, "guest")).toBe(3);
    expect(await pruneExpiredKeeperWavs(sink, () => true, now)).toMatchObject({
      pruned: 0,
    });
  });

  it("keeps an expired WAV visible if deletion fails after reserving its index", async () => {
    const sink = new MemorySink();
    const wav = keeperWavPath({
      sessionId: "room",
      takeIndex: 0,
      participantId: "guest",
      segmentIndex: 0,
    });
    await sink.write(wav, new Uint8Array([1]));
    sink.modified.set(wav, 0);
    vi.spyOn(sink, "remove").mockRejectedValueOnce(new Error("locked"));
    const cleanup = await pruneExpiredKeeperWavs(sink, () => true);
    expect(cleanup).toMatchObject({ pruned: 0, complete: false });
    expect(await sink.read(wav)).not.toBeNull();
    expect(await sink.nextSegmentIndex("room", 0, "guest")).toBe(1);
    expect(
      await pruneExpiredKeeperWavs(sink, () => true, cleanup.nextRunAt),
    ).toMatchObject({ pruned: 1 });
  });

  it("keeps an expired WAV while a recovery download holds deletion", async () => {
    const sink = new MemorySink();
    const wav = keeperWavPath({
      sessionId: "room",
      takeIndex: 0,
      participantId: "guest",
      segmentIndex: 0,
    });
    await sink.write(wav, new Uint8Array([1]));
    sink.modified.set(wav, 0);
    const release = await holdKeeperReclaim(sink);
    const cleanup = await pruneExpiredKeeperWavs(sink, () => true);
    expect(cleanup).toMatchObject({
      pruned: 0,
    });
    expect(await sink.read(wav)).not.toBeNull();
    release();
    expect(
      await pruneExpiredKeeperWavs(sink, () => true, cleanup.nextRunAt),
    ).toMatchObject({
      pruned: 1,
    });
    expect(await sink.read(wav)).toBeNull();
  });

  it("keeps an expired OPFS WAV while another tab holds its download", async () => {
    const descriptor = Object.getOwnPropertyDescriptor(navigator, "locks");
    let shared = 0;
    const locks = {
      async request(
        _name: string,
        options: { mode?: string },
        callback: (lock: Lock | null) => unknown,
      ) {
        if (options.mode === "shared") {
          shared += 1;
          try {
            return await callback({} as Lock);
          } finally {
            shared -= 1;
          }
        }
        return callback(shared ? null : ({} as Lock));
      },
    };
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: locks,
    });
    try {
      const sink = Object.assign(new MemorySink(), {
        deletionLockName: "sharecut-test-keeper-deletion",
      });
      const otherTab = Object.create(sink) as MemorySink;
      const wav = keeperWavPath({
        sessionId: "room",
        takeIndex: 0,
        participantId: "guest",
        segmentIndex: 0,
      });
      await sink.write(wav, new Uint8Array([1]));
      sink.modified.set(wav, 0);
      const release = await holdKeeperReclaim(otherTab);
      expect(await pruneExpiredKeeperWavs(sink, () => true)).toMatchObject({
        pruned: 0,
      });
      expect(await sink.read(wav)).not.toBeNull();
      release();
      await vi.waitFor(() => expect(shared).toBe(0));
      expect(await pruneExpiredKeeperWavs(sink, () => true)).toMatchObject({
        pruned: 1,
      });
    } finally {
      if (descriptor) Object.defineProperty(navigator, "locks", descriptor);
      else Reflect.deleteProperty(navigator, "locks");
    }
  });

  it("retains OPFS WAVs when origin-wide locking is unavailable", async () => {
    const sink = Object.assign(new MemorySink(), {
      deletionLockName: "sharecut-test-keeper-deletion",
    });
    const wav = keeperWavPath({
      sessionId: "room",
      takeIndex: 0,
      participantId: "guest",
      segmentIndex: 0,
    });
    await sink.write(wav, new Uint8Array([1]));
    sink.modified.set(wav, 0);
    expect(await pruneExpiredKeeperWavs(sink, () => true)).toMatchObject({
      pruned: 0,
    });
    expect(await sink.read(wav)).not.toBeNull();
  });
});

describe("OPFS cleanup", () => {
  it("returns zero only for a missing segment directory and propagates scan failures", async () => {
    const entries = vi.fn<() => AsyncIterable<[string, { kind: string }]>>();
    const directory = {
      getDirectoryHandle: vi.fn<() => Promise<unknown>>(),
      getFileHandle: async () => ({
        createWritable: async () => ({
          write: async () => undefined,
          close: async () => undefined,
        }),
      }),
      removeEntry: async () => undefined,
      entries,
    };
    directory.getDirectoryHandle.mockResolvedValue(directory);
    vi.stubGlobal("navigator", {
      storage: { getDirectory: async () => directory },
    });
    try {
      const sink = await createOpfsSink();
      entries.mockImplementationOnce(() => ({
        [Symbol.asyncIterator]: () => ({
          next: async () => {
            throw new DOMException("busy", "InvalidStateError");
          },
        }),
      }));
      await expect(sink.nextSegmentIndex("s", 0, "p")).rejects.toThrow("busy");
      entries.mockImplementationOnce(async function* () {
        yield ["0.wav", { kind: "file" }];
        throw new DOMException("scan disappeared", "NotFoundError");
      });
      await expect(sink.nextSegmentIndex("s", 0, "p")).rejects.toThrow(
        "scan disappeared",
      );
      directory.getDirectoryHandle.mockRejectedValueOnce(
        new DOMException("missing", "NotFoundError"),
      );
      await expect(sink.nextSegmentIndex("s", 0, "p")).resolves.toBe(0);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("returns null only for missing reads and rejects a read that stays locked", async () => {
    const getFile = vi.fn<() => Promise<Blob>>();
    const root = {
      getDirectoryHandle: async () => root,
      getFileHandle: async (name: string) => {
        if (name.endsWith(".sharecut-next")) {
          throw new DOMException("missing", "NotFoundError");
        }
        return {
          createWritable: async () => ({
            write: async () => undefined,
            close: async () => undefined,
          }),
          getFile,
        };
      },
      removeEntry: async () => undefined,
    };
    vi.stubGlobal("navigator", {
      storage: { getDirectory: async () => root },
    });
    try {
      const sink = await createOpfsSink();
      getFile.mockRejectedValue(new DOMException("busy", "InvalidStateError"));
      await expect(sink.readBlob?.("a.wav")).rejects.toMatchObject({
        name: "NoModificationAllowedError",
      });
      getFile.mockRejectedValueOnce(
        new DOMException("missing", "NotFoundError"),
      );
      await expect(sink.readBlob?.("a.wav")).resolves.toBeNull();
      getFile.mockRejectedValue(new DOMException("busy", "InvalidStateError"));
      await expect(sink.read("a.wav")).rejects.toMatchObject({
        name: "NoModificationAllowedError",
      });
      getFile.mockResolvedValueOnce(new Blob([new Uint8Array([1])]));
      await expect(sink.read("a.wav")).resolves.toEqual(new Uint8Array([1]));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("ignores already-removed files but reports other deletion failures", async () => {
    const original = Object.getOwnPropertyDescriptor(navigator, "storage");
    const removeEntry = vi.fn<() => Promise<void>>();
    const directory = {
      getDirectoryHandle: async () => directory,
      getFileHandle: async () => ({
        createWritable: async () => ({
          write: async () => undefined,
          close: async () => undefined,
        }),
      }),
      removeEntry,
    };
    Object.defineProperty(navigator, "storage", {
      configurable: true,
      value: { getDirectory: async () => directory },
    });
    try {
      const sink = await createOpfsSink();
      removeEntry.mockRejectedValueOnce(
        new DOMException("missing", "NotFoundError"),
      );
      await expect(sink.remove("a/b.wav")).resolves.toBeUndefined();
      removeEntry.mockRejectedValueOnce(
        new DOMException("denied", "NotAllowedError"),
      );
      await expect(sink.remove("a/b.wav")).rejects.toThrow("denied");
      await expect(sink.remove("a/../b.wav")).rejects.toThrow(
        /invalid keeper path part/,
      );
      await expect(sink.remove("a/..")).rejects.toThrow(
        /invalid keeper path part/,
      );
      await expect(sink.remove("")).rejects.toThrow(/invalid keeper path/);
    } finally {
      if (original) {
        Object.defineProperty(navigator, "storage", original);
      } else {
        Reflect.deleteProperty(navigator, "storage");
      }
    }
  });
});

describe("keeper completion markers", () => {
  const enc = (value: unknown) =>
    new TextEncoder().encode(JSON.stringify(value));

  it("requires explicit complete:true metadata for completion markers", () => {
    const ids = { sessionId: "r", takeIndex: 0, participantId: "p" };
    expect(keeperMetaComplete(null)).toBe(false);
    expect(keeperMetaComplete(keeperMetaBytes(ids, true))).toBe(true);
    expect(keeperMetaComplete(keeperMetaBytes(ids, false))).toBe(false);
    // A pending record is written at segment open, so a torn or malformed
    // file may describe a WAV that never closed.
    expect(keeperMetaComplete(new Uint8Array([123]))).toBe(false);
    expect(keeperMetaComplete(enc({ complete: true }))).toBe(false);
  });

  it("classifies a missing WAV as reclaimed only with a completion marker", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "r", takeIndex: 0, participantId: "p" };
    const wav = keeperWavPath({ ...ids, segmentIndex: 0 });
    expect(await missingKeeperWavState(sink, wav)).toBe("missing");
    await sink.write(keeperMetaPath(wav), keeperMetaBytes(ids, false));
    expect(await missingKeeperWavState(sink, wav)).toBe("missing");
    await sink.write(keeperMetaPath(wav), new Uint8Array([123]));
    expect(await missingKeeperWavState(sink, wav)).toBe("missing");
    await sink.write(keeperMetaPath(wav), keeperMetaBytes(ids, true));
    expect(await missingKeeperWavState(sink, wav)).toBe("reclaimed");
  });

  it("removeBestEffort reports failures without throwing", async () => {
    const sink = new MemorySink();
    await sink.write("a.wav", new Uint8Array([1]));
    expect(await removeBestEffort(sink, "a.wav")).toBe(true);
    vi.spyOn(sink, "remove").mockRejectedValueOnce(new Error("locked"));
    expect(await removeBestEffort(sink, "a.wav")).toBe(false);
  });
});

function unavailable(reason: "unsupported" | "failed") {
  return new SyncWriterUnavailableError(reason);
}

function scriptedWriter(overrides: Record<string, unknown> = {}) {
  const writer = {
    open: vi.fn(async () => ({ write: vi.fn(), close: vi.fn() })),
    probe: vi.fn(async () => undefined),
    writeFile: vi.fn(async () => undefined),
    rewriteHeader: vi.fn(async () => undefined),
    ...overrides,
  };
  return writer as typeof writer & SyncWriterClient;
}

const KEEPER_WAV = `${FAKE_KEEPER_DIR}/0.wav`;
const KEEPER_JSON = `${FAKE_KEEPER_DIR}/0.json`;

function guardedWritableProxy(fs: FakeSyncOpfs): FileSystemDirectoryHandle {
  const wrap = <T extends object>(target: T): T =>
    new Proxy(target, {
      get(object, key, receiver) {
        const value = Reflect.get(object, key, receiver);
        if (key === "createWritable") {
          return () => {
            throw new Error("createWritable was called");
          };
        }
        if (
          typeof value === "function" &&
          (key === "getFileHandle" || key === "getDirectoryHandle")
        ) {
          return async (...args: unknown[]) =>
            wrap(
              await (value as (...a: unknown[]) => Promise<object>).apply(
                object,
                args,
              ),
            );
        }
        return typeof value === "function" ? value.bind(object) : value;
      },
    });
  return wrap(fs.root);
}

describe("createOpfsSink on handles without createWritable", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("probes through the sync writer when handles lack createWritable", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const loop = loopbackSyncWriter(fs);
    const syncWriter = scriptedWriter({
      probe: vi.fn((path: string) => loop.probe(path)),
      writeFile: vi.fn((path: string, bytes: Uint8Array) =>
        loop.writeFile(path, bytes),
      ),
    });
    const sink = await createOpfsSink({ syncWriter });
    await sink.write(KEEPER_JSON, new Uint8Array([3, 1, 4]));
    expect(Array.from((await sink.read(KEEPER_JSON)) ?? [])).toEqual([3, 1, 4]);
    expect(syncWriter.probe).toHaveBeenCalledTimes(1);
    expect(syncWriter.probe).toHaveBeenCalledWith(
      expect.stringMatching(/\.sharecut-opfs-probe-/),
    );
  });

  it("write routes to syncWriter.writeFile and never touches createWritable", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    vi.stubGlobal("navigator", {
      storage: { getDirectory: async () => guardedWritableProxy(fs) },
    });
    const syncWriter = scriptedWriter();
    const sink = await createOpfsSink({ syncWriter, verifyWritable: false });
    const bytes = new Uint8Array([1, 2, 3]);
    await sink.write(KEEPER_JSON, bytes);
    expect(syncWriter.writeFile).toHaveBeenCalledWith(KEEPER_JSON, bytes);
  });

  it("rewriteHeader routes to syncWriter.rewriteHeader", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.seed(KEEPER_WAV, patternBytes(100, 1));
    vi.stubGlobal("navigator", {
      storage: { getDirectory: async () => guardedWritableProxy(fs) },
    });
    const syncWriter = scriptedWriter();
    const sink = await createOpfsSink({ syncWriter, verifyWritable: false });
    const header = new Uint8Array(44);
    await sink.rewriteHeader?.(KEEPER_WAV, header, 60);
    expect(syncWriter.rewriteHeader).toHaveBeenCalledWith(
      KEEPER_WAV,
      header,
      60,
    );
  });

  it("open with an unsupported writer and no createWritable throws OpfsUnavailableError", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const syncWriter = scriptedWriter({
      open: vi.fn(async () => {
        throw unavailable("unsupported");
      }),
    });
    const sink = await createOpfsSink({ syncWriter, verifyWritable: false });
    await expect(sink.open(KEEPER_WAV)).rejects.toBeInstanceOf(
      OpfsUnavailableError,
    );
  });

  it("createOpfsSink with neither API throws OpfsUnavailableError (instanceof)", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    await expect(createOpfsSink({ syncWriter: null })).rejects.toBeInstanceOf(
      OpfsUnavailableError,
    );
    const unsupported = scriptedWriter({
      probe: vi.fn(async () => {
        throw unavailable("unsupported");
      }),
    });
    await expect(
      createOpfsSink({ syncWriter: unsupported }),
    ).rejects.toBeInstanceOf(OpfsUnavailableError);
  });

  it("a transient writer failure and no createWritable throws a retryable non-Opfs error and does not latch; the next call succeeds", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const probe = vi
      .fn<(path: string) => Promise<void>>()
      .mockRejectedValueOnce(unavailable("failed"))
      .mockResolvedValue(undefined);
    const loop = loopbackSyncWriter(fs);
    const syncWriter = scriptedWriter({
      probe,
      writeFile: vi.fn((path: string, bytes: Uint8Array) =>
        loop.writeFile(path, bytes),
      ),
    });
    const failure = await createOpfsSink({ syncWriter }).catch(
      (error: unknown) => error,
    );
    expect(failure).toBeInstanceOf(Error);
    expect(failure).not.toBeInstanceOf(OpfsUnavailableError);
    expect(failure).not.toBeInstanceOf(SyncWriterUnavailableError);
    const sink = await createOpfsSink({ syncWriter });
    await sink.write(KEEPER_JSON, new Uint8Array([2, 7]));
    expect(Array.from((await sink.read(KEEPER_JSON)) ?? [])).toEqual([2, 7]);
    expect(probe).toHaveBeenCalledTimes(2);
  });

  it("a transient open failure and no createWritable is retryable and the next open succeeds", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const stream = { write: vi.fn(), close: vi.fn() };
    const open = vi
      .fn<(path: string) => Promise<typeof stream>>()
      .mockRejectedValueOnce(unavailable("failed"))
      .mockResolvedValue(stream);
    const sink = await createOpfsSink({
      syncWriter: scriptedWriter({ open }),
      verifyWritable: false,
    });
    const failure = await sink
      .open(KEEPER_WAV)
      .catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(Error);
    expect(failure).not.toBeInstanceOf(OpfsUnavailableError);
    const opened = await sink.open(KEEPER_WAV);
    const bytes = new Uint8Array([9, 9]);
    await opened.write(bytes, 44);
    await opened.close();
    expect(stream.write).toHaveBeenCalledWith(bytes, 44);
    expect(stream.close).toHaveBeenCalledOnce();
  });

  it("a transient writeFile failure and no createWritable is retryable and the next write succeeds", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const writeFile = vi
      .fn<(path: string, bytes: Uint8Array) => Promise<void>>()
      .mockRejectedValueOnce(unavailable("failed"))
      .mockResolvedValue(undefined);
    const sink = await createOpfsSink({
      syncWriter: scriptedWriter({ writeFile }),
      verifyWritable: false,
    });
    const failure = await sink
      .write(KEEPER_JSON, new Uint8Array([1]))
      .catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(Error);
    expect(failure).not.toBeInstanceOf(OpfsUnavailableError);
    await expect(
      sink.write(KEEPER_JSON, new Uint8Array([2])),
    ).resolves.toBeUndefined();
  });

  it("an unsupported writer on a write with no createWritable throws OpfsUnavailableError", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: scriptedWriter({
        writeFile: vi.fn(async () => {
          throw unavailable("unsupported");
        }),
      }),
      verifyWritable: false,
    });
    await expect(
      sink.write(KEEPER_JSON, new Uint8Array([1])),
    ).rejects.toBeInstanceOf(OpfsUnavailableError);
  });
});

describe("createOpfsSink routing with createWritable present", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("falls back to createWritable for write and rewriteHeader when the writer is unavailable", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.seed(KEEPER_WAV, patternBytes(100, 1));
    fs.install();
    const syncWriter = scriptedWriter({
      writeFile: vi.fn(async () => {
        throw unavailable("failed");
      }),
      rewriteHeader: vi.fn(async () => {
        throw unavailable("failed");
      }),
    });
    const sink = await createOpfsSink({ syncWriter, verifyWritable: false });
    await sink.write(KEEPER_JSON, new Uint8Array([7, 8]));
    await sink.rewriteHeader?.(KEEPER_WAV, patternBytes(44, 5), 60);
    expect(syncWriter.writeFile).toHaveBeenCalledTimes(1);
    expect(syncWriter.rewriteHeader).toHaveBeenCalledTimes(1);
    expect(Array.from(fs.bytes(KEEPER_JSON) ?? [])).toEqual([7, 8]);
    expect(fs.bytes(KEEPER_WAV)?.byteLength).toBe(60);
  });

  it("does not fall back on a real writer error such as QuotaExceeded", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.install();
    const syncWriter = scriptedWriter({
      writeFile: vi.fn(async () => {
        throw new DOMException("full", "QuotaExceededError");
      }),
    });
    const sink = await createOpfsSink({ syncWriter, verifyWritable: false });
    await expect(
      sink.write(KEEPER_JSON, new Uint8Array([1])),
    ).rejects.toMatchObject({ name: "QuotaExceededError" });
    expect(fs.log.some((entry) => entry.startsWith("writable."))).toBe(false);
    expect(fs.exists(KEEPER_JSON)).toBe(false);
  });

  it("probes with createWritable only when the writer is unavailable", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.install();
    const syncWriter = scriptedWriter({
      probe: vi.fn(async () => {
        throw unavailable("failed");
      }),
      writeFile: vi.fn(async () => {
        throw unavailable("failed");
      }),
    });
    const sink = await createOpfsSink({ syncWriter });
    expect(fs.log.some((entry) => entry.startsWith("writable.write"))).toBe(
      true,
    );
    await sink.write(KEEPER_JSON, new Uint8Array([4, 2]));
    expect(Array.from((await sink.read(KEEPER_JSON)) ?? [])).toEqual([4, 2]);
  });
});

describe("keeper bytes are identical across the worker and createWritable routes", () => {
  const CHECKPOINT_PATH = "Sharecut Recordings/.keeper-cleanup.json";
  const PRUNED_MARKER = new TextEncoder().encode(
    '{"pruned":true,"segmentIndex":1}',
  );

  afterEach(() => vi.unstubAllGlobals());

  async function exercise(sink: ByteSink) {
    const ids = { sessionId: "a", takeIndex: 0, participantId: "p" };
    const wav = keeperWavPath({ ...ids, segmentIndex: 0 });
    const header = patternBytes(44, 9);
    const pcm = patternBytes(400, 21);
    const stream = await sink.open(wav);
    await stream.write(new Uint8Array(44), 0);
    await stream.write(pcm, 44);
    await stream.close();
    const meta: KeeperMeta = {
      ...ids,
      segmentIndex: 0,
      sampleRate: 48_000,
      joinOffsetMs: 0,
      samplesWritten: 0,
      complete: false,
    };
    await writeKeeperMeta(sink, wav, meta);
    await sink.rewriteHeader?.(wav, header, 44 + 300);
    const finalized = await sink.read(wav);
    await writeKeeperMeta(sink, wav, {
      ...meta,
      samplesWritten: 150,
      complete: true,
      fileSha256: finalized ? await sha256Hex(finalized) : undefined,
      byteLength: finalized?.byteLength,
    });
    await sink.write(
      CHECKPOINT_PATH,
      new TextEncoder().encode('{"checkpoint":1}'),
    );
    await sink.write(
      keeperMetaPath(keeperWavPath({ ...ids, segmentIndex: 1 })),
      PRUNED_MARKER,
    );
    await sink.write(roomToneWavPath("a", "p"), patternBytes(2_000, 33));
  }

  async function digestOf(fs: FakeSyncOpfs) {
    const out: Record<string, string> = {};
    for (const [path, bytes] of [...fs.files()].sort(([a], [b]) =>
      a.localeCompare(b),
    )) {
      out[path] = await sha256Hex(bytes);
    }
    return out;
  }

  it("writes the same WAV, meta, checkpoint, marker and room tone through both routes", async () => {
    const worker = createFakeSyncOpfs();
    worker.install();
    const viaWorker = await createOpfsSink({
      syncWriter: loopbackSyncWriter(worker) as unknown as SyncWriterClient,
      verifyWritable: false,
    });
    await exercise(viaWorker);
    const workerDigest = await digestOf(worker);

    const fallback = createFakeSyncOpfs({ writable: true });
    fallback.install();
    const viaWritable = await createOpfsSink({
      syncWriter: null,
      verifyWritable: false,
    });
    await exercise(viaWritable);
    const fallbackDigest = await digestOf(fallback);

    expect(Object.keys(workerDigest).length).toBeGreaterThanOrEqual(5);
    expect(workerDigest).toEqual(fallbackDigest);
  });
});

describe("keeper reads return whole bytes or a lock error", () => {
  const OLD = patternBytes(40, 3);
  const NEW = patternBytes(10, 91);
  const JOURNAL = `${KEEPER_JSON}.sharecut-next`;

  beforeEach(() => vi.stubGlobal("Blob", NodeBlob));
  afterEach(() => vi.unstubAllGlobals());

  async function sinkOn(fs: FakeSyncOpfs) {
    fs.install();
    return createOpfsSink({
      syncWriter: loopbackSyncWriter(fs) as unknown as SyncWriterClient,
      verifyWritable: false,
    });
  }

  it("retries a read whose snapshot a journaled write replaced", async () => {
    const fs = createFakeSyncOpfs({ staleRead: "throws" });
    fs.seed(KEEPER_JSON, OLD);
    fs.inject({
      path: "0.json",
      op: "file.read",
      run: () => {
        fs.seed(JOURNAL, testJournal(NEW));
        fs.seed(KEEPER_JSON, NEW);
      },
    });
    const sink = await sinkOn(fs);
    expect(Array.from((await sink.read(KEEPER_JSON)) ?? [])).toEqual(
      Array.from(NEW),
    );
  });

  it("fails with a lock error rather than return bytes it could not verify", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(KEEPER_JSON, OLD);
    fs.seed(JOURNAL, patternBytes(20, 1));
    for (let nth = 1; nth <= 16; nth += 1) {
      fs.inject({
        path: ".sharecut-next",
        op: "getFile",
        nth,
        run: () => fs.seed(JOURNAL, patternBytes(20, nth)),
      });
    }
    const sink = await sinkOn(fs);
    await expect(sink.read(KEEPER_JSON)).rejects.toMatchObject({
      name: "NoModificationAllowedError",
    });
  });

  it("hands out a blob of the journal's payload that outlives the journal", async () => {
    const fs = createFakeSyncOpfs({ staleRead: "throws" });
    fs.seed(KEEPER_JSON, NEW.slice(0, 3));
    fs.seed(JOURNAL, testJournal(NEW));
    const sink = await sinkOn(fs);
    const blob = await sink.readBlob?.(KEEPER_JSON);
    await fs.engine().removeEntry(JOURNAL);
    expect(
      Array.from(new Uint8Array((await blob?.arrayBuffer()) ?? [])),
    ).toEqual(Array.from(NEW));
  });
});

describe("a failed createWritable fallback leaves storage as it was", () => {
  const A = patternBytes(16, 7);
  const JOURNAL = `${KEEPER_JSON}.sharecut-next`;

  beforeEach(() => vi.stubGlobal("Blob", NodeBlob));
  afterEach(() => vi.unstubAllGlobals());

  const failing = () =>
    scriptedWriter({
      open: vi.fn(async () => {
        throw unavailable("failed");
      }),
      writeFile: vi.fn(async () => {
        throw unavailable("failed");
      }),
    });

  it("does not leave an empty metadata file behind", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: failing(),
      verifyWritable: false,
    });
    await expect(
      sink.write(KEEPER_JSON, new Uint8Array([1, 2])),
    ).rejects.toBeInstanceOf(Error);
    expect(await sink.read(KEEPER_JSON)).toBeNull();
  });

  it("keeps a file that was already there", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(KEEPER_JSON, A);
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: failing(),
      verifyWritable: false,
    });
    await expect(
      sink.write(KEEPER_JSON, new Uint8Array([1, 2])),
    ).rejects.toBeInstanceOf(Error);
    expect(Array.from((await sink.read(KEEPER_JSON)) ?? [])).toEqual(
      Array.from(A),
    );
  });

  it("does not leave an empty segment that shifts the next index", async () => {
    const fs = createFakeSyncOpfs();
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: failing(),
      verifyWritable: false,
    });
    await expect(sink.open(KEEPER_WAV)).rejects.toBeInstanceOf(Error);
    await expect(sink.nextSegmentIndex("a", 0, "p")).resolves.toBe(0);
  });

  it("keeps the journal until the swap commits", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.seed(KEEPER_JSON, A.slice(0, 5));
    fs.seed(JOURNAL, testJournal(A));
    fs.inject({
      path: "0.json",
      op: "writable.write",
      run: () => {
        throw new DOMException("full", "QuotaExceededError");
      },
    });
    fs.install();
    const sink = await createOpfsSink({
      syncWriter: failing(),
      verifyWritable: false,
    });
    await expect(
      sink.write(KEEPER_JSON, patternBytes(16, 9)),
    ).rejects.toMatchObject({ name: "QuotaExceededError" });
    expect(Array.from((await sink.read(KEEPER_JSON)) ?? [])).toEqual(
      Array.from(A),
    );
  });
});
