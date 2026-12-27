import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { describe, expect, it, vi } from "vitest";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  patternBytes,
  testJournal,
} from "../../test/fakeSyncOpfs";
import {
  createSyncWriterHandler,
  errorReply,
  KEEPER_FLUSH_INTERVAL_MS,
  type SyncAccessHandleLike,
  type SyncWriterEngine,
  type SyncWriterInMsg,
  type SyncWriterOutMsg,
} from "./syncWriterProtocol";

function setup() {
  let now = 0;
  const handle = {
    read: vi.fn((b: Uint8Array) => b.byteLength),
    write: vi.fn((b: Uint8Array) => b.byteLength),
    truncate: vi.fn(async () => undefined),
    getSize: vi.fn(async () => 1),
    flush: vi.fn(async () => undefined),
    close: vi.fn(async () => undefined),
  };
  const openHandle = vi.fn(async () => handle as SyncAccessHandleLike);
  const handler = createSyncWriterHandler({
    supported: true,
    openHandle,
    removeEntry: vi.fn(async () => undefined),
    exists: async () => true,
    readFile: vi.fn(async () => null),
    digest: vi.fn(async () => new Uint8Array(32)),
    sleep: vi.fn(async () => undefined),
    now: () => now,
  });
  return {
    handle,
    openHandle,
    handler,
    setNow: (n: number) => {
      now = n;
    },
  };
}

const bytes = (n: number) => new Uint8Array(n).buffer;

describe("createSyncWriterHandler", () => {
  it("writes in place at the requested offset", async () => {
    const { handler, handle } = setup();
    await handler({ type: "open", id: 1, path: "a.wav" });
    const out = await handler({
      type: "write",
      id: 2,
      bytes: bytes(4),
      offset: 44,
    });
    expect(out).toEqual({ type: "result", id: 2 });
    expect(handle.write).toHaveBeenCalledWith(expect.any(Uint8Array), {
      at: 44,
    });
  });

  it("flushes at most once per interval", async () => {
    const { handler, handle, setNow } = setup();
    await handler({ type: "open", id: 1, path: "a.wav" });
    setNow(KEEPER_FLUSH_INTERVAL_MS - 1);
    await handler({ type: "write", id: 2, bytes: bytes(2), offset: 0 });
    expect(handle.flush).not.toHaveBeenCalled();
    setNow(KEEPER_FLUSH_INTERVAL_MS);
    await handler({ type: "write", id: 3, bytes: bytes(2), offset: 2 });
    expect(handle.flush).toHaveBeenCalledTimes(1);
    await handler({ type: "write", id: 4, bytes: bytes(2), offset: 4 });
    expect(handle.flush).toHaveBeenCalledTimes(1);
  });

  it("reports a short write", async () => {
    const { handler, handle } = setup();
    handle.write.mockReturnValue(1);
    await handler({ type: "open", id: 1, path: "a.wav" });
    const out = await handler({
      type: "write",
      id: 2,
      bytes: bytes(4),
      offset: 0,
    });
    expect(out).toMatchObject({ type: "error", id: 2 });
    expect(out.type === "error" && out.message).toBe(
      "The full-quality recording writer wrote 1 of 4 bytes",
    );
  });

  it("rejects a write before open", async () => {
    const { handler } = setup();
    const out = await handler({
      type: "write",
      id: 1,
      bytes: bytes(1),
      offset: 0,
    });
    expect(out.type).toBe("error");
  });

  it("flushes then closes, and close is idempotent", async () => {
    const { handler, handle } = setup();
    await handler({ type: "open", id: 1, path: "a.wav" });
    expect(await handler({ type: "close", id: 2 })).toEqual({
      type: "result",
      id: 2,
    });
    expect(handle.flush).toHaveBeenCalledTimes(1);
    expect(handle.close).toHaveBeenCalledTimes(1);
    expect(await handler({ type: "close", id: 3 })).toEqual({
      type: "result",
      id: 3,
    });
    expect(handle.close).toHaveBeenCalledTimes(1);
  });

  it("still closes when the final flush fails", async () => {
    const { handler, handle } = setup();
    handle.flush.mockRejectedValue(new Error("disk full"));
    await handler({ type: "open", id: 1, path: "a.wav" });
    const out = await handler({ type: "close", id: 2 });
    expect(out).toMatchObject({ type: "error", message: "disk full" });
    expect(handle.close).toHaveBeenCalledTimes(1);
  });

  it("keeps the DOMException name from a failed open", async () => {
    const { handler, openHandle } = setup();
    openHandle.mockRejectedValue(
      new DOMException("locked", "NoModificationAllowedError"),
    );
    const out = await handler({ type: "open", id: 1, path: "a.wav" });
    expect(out).toMatchObject({
      type: "error",
      name: "NoModificationAllowedError",
    });
  });

  it("rejects a second open", async () => {
    const { handler } = setup();
    await handler({ type: "open", id: 1, path: "a.wav" });
    const out = await handler({ type: "open", id: 2, path: "b.wav" });
    expect(out.type).toBe("error");
  });
});

describe("an open file's other requests", () => {
  const open = async (content: Uint8Array) => {
    const fs = createFakeSyncOpfs();
    fs.seed("v.mp4", content);
    const handler = createSyncWriterHandler(fs.engine());
    await handler({ type: "open", id: 1, path: "v.mp4" });
    return { fs, handler };
  };

  it("answers its size and any part of it, and cuts and flushes it", async () => {
    const { fs, handler } = await open(patternBytes(10, 1));
    expect(await handler({ type: "size", id: 2 })).toEqual({
      type: "result",
      id: 2,
      value: 10,
    });
    expect(await handler({ type: "read", id: 3, start: 2, end: 6 })).toEqual({
      type: "result",
      id: 3,
      value: patternBytes(10, 1).slice(2, 6).buffer,
    });
    await handler({ type: "truncate", id: 4, byteLength: 4 });
    await handler({ type: "flush", id: 5 });
    fs.restart();
    expect(fs.bytes("v.mp4")).toEqual(patternBytes(10, 1).slice(0, 4));
  });

  it("answers a read past the end with an error, never with fewer bytes", async () => {
    const { handler } = await open(patternBytes(10, 1));
    expect(
      await handler({ type: "read", id: 2, start: 8, end: 12 }),
    ).toMatchObject({
      type: "error",
      message: expect.stringContaining("2 of 4"),
    });
  });

  it("are refused without one", async () => {
    const { handler } = setup();
    for (const msg of [
      { type: "flush", id: 1 },
      { type: "size", id: 1 },
      { type: "truncate", id: 1, byteLength: 0 },
      { type: "read", id: 1, start: 0, end: 1 },
    ] as const) {
      expect(await handler(msg)).toMatchObject({ type: "error" });
    }
  });

  it("wait out a lock that is being let go", async () => {
    const { handler, openHandle } = setup();
    openHandle.mockRejectedValueOnce(
      new DOMException("held", "NoModificationAllowedError"),
    );
    expect(await handler({ type: "open", id: 1, path: "v.mp4" })).toEqual({
      type: "result",
      id: 1,
    });
  });
});

describe("hash", () => {
  it("answers the last part with the whole file's SHA-256, then starts over", async () => {
    const { handler } = setup();
    const part = (length: number, seed: number) =>
      ({
        arrayBuffer: async () => patternBytes(length, seed).buffer,
      }) as unknown as Blob;
    for (let round = 0; round < 2; round += 1) {
      expect(
        await handler({ type: "hash", id: 1, part: part(5, 1), last: false }),
      ).toEqual({ type: "result", id: 1 });
      expect(
        await handler({ type: "hash", id: 2, part: part(3, 2), last: true }),
      ).toEqual({
        type: "result",
        id: 2,
        value: bytesToHex(
          sha256(
            new Uint8Array([...patternBytes(5, 1), ...patternBytes(3, 2)]),
          ),
        ),
      });
    }
  });
});

describe("errorReply", () => {
  it("keeps the name and message of an error-like value", () => {
    expect(
      errorReply(3, { name: "NoModificationAllowedError", message: "locked" }),
    ).toEqual({
      type: "error",
      id: 3,
      name: "NoModificationAllowedError",
      message: "locked",
    });
  });

  it("stringifies a thrown non-object", () => {
    expect(errorReply(7, "boom")).toEqual({
      type: "error",
      id: 7,
      name: "Error",
      message: "boom",
    });
  });
});

const DIR = "Sharecut Recordings/a/0/p";
const TARGET = `${DIR}/0.json`;
const JOURNAL = `${TARGET}.sharecut-next`;

const loose = (msg: Record<string, unknown>) =>
  msg as unknown as SyncWriterInMsg;

describe("a full disk", () => {
  const RESERVE = "r/.audio-reserve-1";
  const AUDIO = "r/a.wav";
  const VIDEO = "r/video-0.mp4";
  const all = patternBytes(160, 3);

  function disk(fullDisk: "throws" | "short" = "throws") {
    const fs = createFakeSyncOpfs({ capacity: 200, fullDisk });
    fs.seed(RESERVE, patternBytes(100, 9));
    const writer = (path: string, rule: "reserve" | "needs") => {
      const handler = createSyncWriterHandler(fs.engine());
      return {
        open: () =>
          handler({
            type: "open",
            id: 1,
            path,
            ...(rule === "reserve" && { reserve: RESERVE }),
          }),
        write: (from: number, to: number) =>
          handler({
            type: "write",
            id: 2,
            bytes: all.slice(from, to).buffer,
            offset: from,
            [rule]: RESERVE,
          }),
      };
    };
    return {
      fs,
      audio: writer(AUDIO, "reserve"),
      video: writer(VIDEO, "needs"),
    };
  }

  it.each(["throws", "short"] as const)(
    "gives audio the reserve and stops video when a write %s",
    async (fullDisk) => {
      const { fs, audio, video } = disk(fullDisk);
      await audio.open();
      await video.open();
      expect((await audio.write(0, 40)).type).toBe("result");
      expect((await video.write(0, 50)).type).toBe("result");
      const full = await video.write(50, 100);
      expect(full).toMatchObject({ name: "QuotaExceededError" });
      expect(fs.exists(RESERVE)).toBe(true);

      expect((await audio.write(40, 100)).type).toBe("result");
      expect(fs.exists(RESERVE)).toBe(false);
      expect((await audio.write(100, 110)).type).toBe("result");
      expect(fs.bytes(AUDIO)).toEqual(all.slice(0, 110));

      const before = fs.bytes(VIDEO);
      const refused = await video.write(50, 51);
      expect(refused).toMatchObject({ name: "QuotaExceededError" });
      expect(fs.bytes(VIDEO)).toEqual(before);
    },
  );

  const fill = (fs: FakeSyncOpfs, offset: number, byteLength: number) =>
    createSyncWriterHandler(fs.engine())({
      type: "fill",
      id: 1,
      path: RESERVE,
      block: new Uint8Array(10).fill(4),
      offset,
      byteLength,
    });

  it("lets go of a reserve that finds the disk full while audio waits for room", async () => {
    const { fs, audio } = disk();
    await audio.open();
    let sound: Promise<SyncWriterOutMsg> | undefined;
    fs.inject({
      path: RESERVE,
      op: "write",
      nth: 8,
      run: () => {
        sound = audio.write(0, 140);
      },
    });
    expect(await fill(fs, 100, 150)).toMatchObject({
      name: "QuotaExceededError",
    });
    expect((await sound)?.type).toBe("result");
    expect(fs.bytes(AUDIO)).toEqual(all.slice(0, 140));
    expect(fs.bytes(RESERVE) ?? []).toHaveLength(0);
  });

  it.each(["NoModificationAllowedError", "InvalidStateError"] as const)(
    "keeps the reserve when an audio file is only open elsewhere (%s)",
    async (lockedError) => {
      const fs = createFakeSyncOpfs({ lockedError });
      fs.seed(RESERVE, patternBytes(100, 9));
      fs.seed(AUDIO, patternBytes(10, 1));
      fs.hold(AUDIO);
      const run = createSyncWriterHandler(fs.engine());
      const at = { id: 1, path: AUDIO, reserve: RESERVE };
      const write = { type: "writeFile", bytes: bytes(4), ...at } as const;
      for (const msg of [{ type: "open", ...at } as const, write]) {
        expect(await run(msg)).toMatchObject({ name: lockedError });
      }
      expect(fs.exists(RESERVE)).toBe(true);
    },
  );

  it.each(["write", "flush"])(
    "knows a full disk by the error WebKit gives for a %s",
    async (op) => {
      const { fs, audio } = disk();
      const failed = () => {
        throw new DOMException("Failed to write to file", "InvalidStateError");
      };
      const run = createSyncWriterHandler({
        ...fs.engine(),
        now: () => Date.now() + 10_000 * fs.log.length,
      });
      await run({ type: "open", id: 1, path: VIDEO });
      fs.inject({ path: VIDEO, op, run: failed });
      const bytes = all.slice(0, 10).buffer;
      expect(
        await run({ type: "write", id: 2, bytes, offset: 0, needs: RESERVE }),
      ).toMatchObject({ name: "QuotaExceededError" });

      await audio.open();
      fs.inject({ path: AUDIO, op: "write", run: failed });
      expect((await audio.write(0, 10)).type).toBe("result");
      expect(fs.exists(RESERVE)).toBe(false);
    },
  );

  it("opens an audio file with the reserve's room", async () => {
    const { fs, audio } = disk();
    fs.inject({
      path: AUDIO,
      op: "open",
      run: () => {
        throw new DOMException("full", "QuotaExceededError");
      },
    });
    expect((await audio.open()).type).toBe("result");
    expect(fs.exists(RESERVE)).toBe(false);
  });

  it("fails as before without a reserve, or when its room is not enough", async () => {
    const { fs, audio } = disk();
    fs.setCapacity(130);
    await audio.open();
    expect(await audio.write(0, 140)).toMatchObject({
      name: "QuotaExceededError",
    });
    expect(fs.exists(RESERVE)).toBe(false);
    expect(await audio.write(0, 140)).toMatchObject({
      name: "QuotaExceededError",
    });
  });

  it("writes whole files and headers with the reserve's room", async () => {
    const { fs } = disk();
    fs.seed(VIDEO, patternBytes(95, 1));
    const file = all.slice(0, 20);
    const wrote = await createSyncWriterHandler(fs.engine())({
      type: "writeFile",
      id: 1,
      path: "r/0.json",
      bytes: file.slice().buffer,
      reserve: RESERVE,
    });
    expect(wrote.type).toBe("result");
    expect(fs.bytes("r/0.json")).toEqual(file);
    expect(fs.names("r")).toEqual(["0.json", "video-0.mp4"]);

    fs.seed(RESERVE, patternBytes(10, 9));
    fs.seed(AUDIO, patternBytes(60, 2));
    fs.inject({
      path: AUDIO,
      op: "write",
      run: () => {
        throw new DOMException("full", "QuotaExceededError");
      },
    });
    const header = all.slice(0, 8);
    const patched = await createSyncWriterHandler(fs.engine())({
      type: "rewriteHeader",
      id: 1,
      path: AUDIO,
      header: header.slice().buffer,
      byteLength: 50,
      reserve: RESERVE,
    });
    expect(patched.type).toBe("result");
    expect(fs.exists(RESERVE)).toBe(false);
    expect(fs.bytes(AUDIO)?.slice(0, 8)).toEqual(header);
  });

  it.each(["close", "rewriteHeader"] as const)(
    "takes the reserve when only the sync of a %s finds no room",
    async (type) => {
      const { fs } = disk();
      fs.seed(RESERVE, patternBytes(10, 9));
      fs.seed(AUDIO, patternBytes(60, 2));
      const handler = createSyncWriterHandler(fs.engine());
      if (type === "close") {
        await handler({ type: "open", id: 1, path: AUDIO });
      }
      fs.inject({
        path: AUDIO,
        op: "flush",
        run: () => {
          throw new DOMException("full", "QuotaExceededError");
        },
      });
      const header = new Uint8Array(8);
      const reply = await handler(
        type === "close"
          ? { type, id: 2, reserve: RESERVE }
          : {
              type,
              id: 2,
              path: AUDIO,
              header: header.buffer,
              byteLength: 50,
              reserve: RESERVE,
            },
      );
      expect(reply.type).toBe("result");
      expect(fs.exists(RESERVE)).toBe(false);
    },
  );
});

function fileOps(fs: FakeSyncOpfs, engine: SyncWriterEngine = fs.engine()) {
  const handler = createSyncWriterHandler(engine);
  let id = 100;
  return {
    probe: (path: string) => handler(loose({ type: "probe", id: id++, path })),
    writeFile: (path: string, bytes: Uint8Array) =>
      handler(
        loose({
          type: "writeFile",
          id: id++,
          path,
          bytes: bytes.slice().buffer,
        }),
      ),
    rewriteHeader: (path: string, header: Uint8Array, byteLength: number) =>
      handler(
        loose({
          type: "rewriteHeader",
          id: id++,
          path,
          header: header.slice().buffer,
          byteLength,
        }),
      ),
    handler,
  };
}

const sahOps = (fs: FakeSyncOpfs, path: string) =>
  fs.log
    .filter((entry) => entry.endsWith(` ${path}`))
    .map((entry) => entry.split(" ")[0]);

describe("createSyncWriterHandler dispatch", () => {
  it("an unknown or new op is not answered as close", async () => {
    const { handler, handle } = setup();
    await handler({ type: "open", id: 1, path: "a.wav" });
    const out = await handler(loose({ type: "bogus", id: 2 }));
    expect(out).toMatchObject({ type: "error", id: 2 });
    expect(handle.close).not.toHaveBeenCalled();
    expect(handle.flush).not.toHaveBeenCalled();
    const write = await handler({
      type: "write",
      id: 3,
      bytes: bytes(2),
      offset: 0,
    });
    expect(write).toEqual({ type: "result", id: 3 });
  });

  it("an unknown op with no open handle is an error, not a result", async () => {
    const { handler } = setup();
    const out = await handler(loose({ type: "bogus", id: 1 }));
    expect(out).toMatchObject({ type: "error", id: 1 });
  });

  it("rejects a file op while a stream handle is open", async () => {
    const fs = createFakeSyncOpfs();
    const handler = createSyncWriterHandler(fs.engine());
    await handler({ type: "open", id: 1, path: `${DIR}/0.wav` });
    const out = await handler(
      loose({
        type: "writeFile",
        id: 2,
        path: TARGET,
        bytes: new Uint8Array(3).buffer,
      }),
    );
    expect(out).toMatchObject({
      type: "error",
      id: 2,
      name: "InvalidStateError",
    });
    expect(fs.exists(TARGET)).toBe(false);
  });
});

describe("probe", () => {
  it("writes, truncates, flushes, checks size, reads, closes and always removes", async () => {
    const fs = createFakeSyncOpfs();
    const out = await fileOps(fs).probe(`${DIR}/.probe`);
    expect(out).toMatchObject({ type: "result" });
    expect(sahOps(fs, `${DIR}/.probe`)).toEqual([
      "open",
      "write",
      "truncate",
      "flush",
      "getSize",
      "read",
      "close",
      "removeEntry",
    ]);
    expect(fs.exists(`${DIR}/.probe`)).toBe(false);
  });

  it("still removes the probe file when a step fails and swallows a cleanup error", async () => {
    const fs = createFakeSyncOpfs();
    fs.inject({ path: ".probe", op: "flush", survive: true });
    fs.inject({ path: ".probe", op: "removeEntry", survive: true });
    const out = await fileOps(fs).probe(`${DIR}/.probe`);
    expect(out).toMatchObject({ type: "error" });
    expect(sahOps(fs, `${DIR}/.probe`)).toContain("close");
    expect(sahOps(fs, `${DIR}/.probe`).at(-1)).toBe("removeEntry");
  });

  it("fails when a handle method reports a short write", async () => {
    const fs = createFakeSyncOpfs();
    const engine = fs.engine();
    const out = await fileOps(fs, {
      ...engine,
      openHandle: async (path: string, opts?: { create: boolean }) => {
        const real = await (
          engine as unknown as {
            openHandle(
              p: string,
              o?: { create: boolean },
            ): Promise<SyncAccessHandleLike>;
          }
        ).openHandle(path, opts);
        return { ...real, write: () => 0 } as SyncAccessHandleLike;
      },
    } as unknown as SyncWriterEngine).probe(`${DIR}/.probe`);
    expect(out).toMatchObject({ type: "error" });
  });

  it("awaits handle methods that return promises", async () => {
    const fs = createFakeSyncOpfs({ promises: true });
    const out = await fileOps(fs).probe(`${DIR}/.probe`);
    expect(out).toMatchObject({ type: "result" });
  });
});

describe("writeFile", () => {
  it("rolls a valid journal forward, writes a new journal, the target, then removes the journal", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(TARGET, patternBytes(5, 1));
    fs.seed(JOURNAL, testJournal(patternBytes(9, 2)));
    const out = await fileOps(fs).writeFile(TARGET, patternBytes(7, 3));
    expect(out).toMatchObject({ type: "result" });
    expect(Array.from(fs.bytes(TARGET) ?? [])).toEqual(
      Array.from(patternBytes(7, 3)),
    );
    expect(fs.exists(JOURNAL)).toBe(false);
    const order = fs.log.filter((e) => /^(open|readFile|removeEntry) /.test(e));
    expect(order).toEqual([
      `readFile ${JOURNAL}`,
      `open ${TARGET}`,
      `open ${JOURNAL}`,
      `open ${TARGET}`,
      `removeEntry ${JOURNAL}`,
    ]);
  });

  it("reads the journal without holding it, backing off while it is locked", async () => {
    const fs = createFakeSyncOpfs({ lockedRead: "throws" });
    fs.seed(TARGET, patternBytes(5, 1));
    fs.seed(JOURNAL, testJournal(patternBytes(9, 2)));
    const release = fs.hold(JOURNAL);
    const out = await fileOps(fs).writeFile(TARGET, patternBytes(7, 3));
    expect(out).toMatchObject({
      type: "error",
      name: "NoModificationAllowedError",
    });
    expect(fs.sleeps).toEqual([25, 100, 250]);
    expect(fs.countOf(`readFile ${JOURNAL}`)).toBe(4);
    expect(fs.countOf(`open ${JOURNAL}`)).toBe(0);
    release();
  });

  it("skips the roll-forward when no journal exists", async () => {
    const fs = createFakeSyncOpfs();
    await fileOps(fs).writeFile(TARGET, patternBytes(7, 3));
    const order = fs.log.filter((e) => /^(open|readFile) /.test(e));
    expect(order).toEqual([
      `readFile ${JOURNAL}`,
      `open ${JOURNAL}`,
      `open ${TARGET}`,
    ]);
  });

  it("writes a journal of 48 header bytes plus the payload that decodes to the payload", async () => {
    const fs = createFakeSyncOpfs();
    fs.inject({ path: "0.json", op: "open" });
    const payload = patternBytes(33, 8);
    await fileOps(fs).writeFile(TARGET, payload);
    fs.restart();
    expect(Array.from(fs.bytes(JOURNAL) ?? [])).toEqual(
      Array.from(testJournal(payload)),
    );
  });

  it("retries contention with the backoff schedule and then succeeds", async () => {
    const fs = createFakeSyncOpfs();
    const engine = fs.engine();
    let failures = 2;
    const out = await fileOps(fs, {
      ...engine,
      openHandle: async (path: string, opts?: { create: boolean }) => {
        if (path === TARGET && failures-- > 0) {
          throw new DOMException("busy", "NoModificationAllowedError");
        }
        return (
          engine as unknown as {
            openHandle(
              p: string,
              o?: { create: boolean },
            ): Promise<SyncAccessHandleLike>;
          }
        ).openHandle(path, opts);
      },
    } as unknown as SyncWriterEngine).writeFile(TARGET, patternBytes(4, 1));
    expect(out).toMatchObject({ type: "result" });
    expect(fs.sleeps).toEqual([25, 100]);
  });

  it("rethrows the original error name once contention is exhausted", async () => {
    const fs = createFakeSyncOpfs();
    const engine = fs.engine();
    const out = await fileOps(fs, {
      ...engine,
      openHandle: async (path: string, opts?: { create: boolean }) => {
        if (path === TARGET) {
          throw new DOMException("busy", "InvalidStateError");
        }
        return (
          engine as unknown as {
            openHandle(
              p: string,
              o?: { create: boolean },
            ): Promise<SyncAccessHandleLike>;
          }
        ).openHandle(path, opts);
      },
    } as unknown as SyncWriterEngine).writeFile(TARGET, patternBytes(4, 1));
    expect(out).toMatchObject({ type: "error", name: "InvalidStateError" });
    expect(fs.sleeps).toEqual([25, 100, 250]);
  });

  it("reports a short write", async () => {
    const fs = createFakeSyncOpfs();
    const engine = fs.engine();
    const out = await fileOps(fs, {
      ...engine,
      openHandle: async (path: string, opts?: { create: boolean }) => {
        const real = await (
          engine as unknown as {
            openHandle(
              p: string,
              o?: { create: boolean },
            ): Promise<SyncAccessHandleLike>;
          }
        ).openHandle(path, opts);
        return { ...real, write: () => 1 } as SyncAccessHandleLike;
      },
    } as unknown as SyncWriterEngine).writeFile(TARGET, patternBytes(4, 1));
    expect(out).toMatchObject({ type: "error" });
  });

  it("awaits handle methods that return promises", async () => {
    const fs = createFakeSyncOpfs({ promises: true });
    const out = await fileOps(fs).writeFile(TARGET, patternBytes(6, 1));
    expect(out).toMatchObject({ type: "result" });
    expect(Array.from(fs.bytes(TARGET) ?? [])).toEqual(
      Array.from(patternBytes(6, 1)),
    );
  });
});

describe("rewriteHeader", () => {
  const WAV = `${DIR}/0.wav`;

  it("opens without create, truncates, flushes, writes the header and flushes", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(WAV, patternBytes(100, 1));
    const header = patternBytes(44, 200);
    const out = await fileOps(fs).rewriteHeader(WAV, header, 60);
    expect(out).toMatchObject({ type: "result" });
    expect(sahOps(fs, WAV)).toEqual([
      "open",
      "getSize",
      "truncate",
      "flush",
      "write",
      "flush",
      "close",
    ]);
    const file = fs.bytes(WAV);
    expect(file?.byteLength).toBe(60);
    expect(Array.from(file?.subarray(0, 44) ?? [])).toEqual(Array.from(header));
    expect(Array.from(file?.subarray(44) ?? [])).toEqual(
      Array.from(patternBytes(100, 1).subarray(44, 60)),
    );
  });

  it("never creates a missing file", async () => {
    const fs = createFakeSyncOpfs();
    const out = await fileOps(fs).rewriteHeader(WAV, patternBytes(44, 1), 60);
    expect(out).toMatchObject({ type: "error", name: "NotFoundError" });
    expect(fs.exists(WAV)).toBe(false);
  });

  it("rejects a file shorter than the kept length without touching it", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(WAV, patternBytes(50, 1));
    const out = await fileOps(fs).rewriteHeader(WAV, patternBytes(44, 1), 60);
    expect(out).toMatchObject({
      type: "error",
      message:
        "The finalized full-quality recording changed before its details were saved.",
    });
    expect(Array.from(fs.bytes(WAV) ?? [])).toEqual(
      Array.from(patternBytes(50, 1)),
    );
    expect(sahOps(fs, WAV)).toContain("close");
  });

  it("rejects a header longer than the kept length", async () => {
    const fs = createFakeSyncOpfs();
    fs.seed(WAV, patternBytes(100, 1));
    const out = await fileOps(fs).rewriteHeader(WAV, patternBytes(44, 1), 30);
    expect(out).toMatchObject({ type: "error" });
    expect(fs.bytes(WAV)?.byteLength).toBe(100);
  });

  it("awaits handle methods that return promises", async () => {
    const fs = createFakeSyncOpfs({ promises: true });
    fs.seed(WAV, patternBytes(100, 1));
    const out = await fileOps(fs).rewriteHeader(WAV, patternBytes(44, 9), 60);
    expect(out).toMatchObject({ type: "result" });
    expect(fs.bytes(WAV)?.byteLength).toBe(60);
  });
});
