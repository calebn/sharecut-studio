import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it, vi } from "vitest";
import { deferred } from "../../test/deferred";
import { createFakeSyncOpfs, patternBytes } from "../../test/fakeSyncOpfs";
import {
  createOpfsSyncEngine,
  type SyncWriterScope,
  startSyncWriterWorker,
} from "./syncWriter.worker";
import type {
  SyncAccessHandleLike,
  SyncWriterEngine,
  SyncWriterOutMsg,
} from "./syncWriterProtocol";

function scope() {
  const out: SyncWriterOutMsg[] = [];
  const s: SyncWriterScope = {
    postMessage: (m) => {
      out.push(m);
    },
    onmessage: null,
  };
  return { s, out };
}

describe("startSyncWriterWorker", () => {
  it("announces readiness first", () => {
    const { s, out } = scope();
    startSyncWriterWorker(s, {
      supported: true,
      openHandle: vi.fn(),
      removeEntry: vi.fn(async () => undefined),
      exists: async () => true,
      readFile: vi.fn(async () => null),
      digest: vi.fn(async () => new Uint8Array(32)),
      sleep: vi.fn(async () => undefined),
      now: () => 0,
    });
    expect(out[0]).toEqual({ type: "ready", supported: true });
  });

  it("handles messages in order", async () => {
    const { s, out } = scope();
    const gate = deferred<SyncAccessHandleLike>();
    startSyncWriterWorker(s, {
      supported: true,
      openHandle: () => gate.promise,
      removeEntry: vi.fn(async () => undefined),
      exists: async () => true,
      readFile: vi.fn(async () => null),
      digest: vi.fn(async () => new Uint8Array(32)),
      sleep: vi.fn(async () => undefined),
      now: () => 0,
    });
    s.onmessage?.({
      data: { type: "open", id: 1, path: "a.wav" },
    } as MessageEvent);
    s.onmessage?.({
      data: { type: "write", id: 2, bytes: new ArrayBuffer(2), offset: 0 },
    } as MessageEvent);
    await Promise.resolve();
    expect(out).toHaveLength(1);
    gate.resolve({
      read: (b) => b.byteLength,
      write: (b) => b.byteLength,
      truncate: () => undefined,
      getSize: () => 0,
      flush: () => undefined,
      close: () => undefined,
    });
    await vi.waitFor(() => expect(out).toHaveLength(3));
    expect(out.slice(1)).toEqual([
      { type: "result", id: 1 },
      { type: "result", id: 2 },
    ]);
  });

  it("answers a request whose reply fails to post and keeps handling messages", async () => {
    const out: SyncWriterOutMsg[] = [];
    let calls = 0;
    const s: SyncWriterScope = {
      postMessage: (m) => {
        calls += 1;
        if (calls === 2) {
          throw new Error("DataCloneError");
        }
        out.push(m);
      },
      onmessage: null,
    };
    startSyncWriterWorker(s, {
      supported: true,
      openHandle: async () => ({
        read: (b) => b.byteLength,
        write: (b) => b.byteLength,
        truncate: () => undefined,
        getSize: () => 0,
        flush: () => undefined,
        close: () => undefined,
      }),
      removeEntry: vi.fn(async () => undefined),
      exists: async () => true,
      readFile: vi.fn(async () => null),
      digest: vi.fn(async () => new Uint8Array(32)),
      sleep: vi.fn(async () => undefined),
      now: () => 0,
    });
    s.onmessage?.({
      data: { type: "open", id: 1, path: "a.wav" },
    } as MessageEvent);
    s.onmessage?.({
      data: { type: "write", id: 2, bytes: new ArrayBuffer(2), offset: 0 },
    } as MessageEvent);
    await vi.waitFor(() =>
      expect(out).toContainEqual({ type: "result", id: 2 }),
    );
    expect(out).toContainEqual({
      type: "error",
      id: 1,
      name: "Error",
      message: "DataCloneError",
    });
  });

  it("keeps handling messages when the error reply also fails", async () => {
    const out: SyncWriterOutMsg[] = [];
    let calls = 0;
    const s: SyncWriterScope = {
      postMessage: (m) => {
        calls += 1;
        if (calls === 2 || calls === 3) {
          throw new Error("DataCloneError");
        }
        out.push(m);
      },
      onmessage: null,
    };
    startSyncWriterWorker(s, {
      supported: true,
      openHandle: async () => ({
        read: (b) => b.byteLength,
        write: (b) => b.byteLength,
        truncate: () => undefined,
        getSize: () => 0,
        flush: () => undefined,
        close: () => undefined,
      }),
      removeEntry: vi.fn(async () => undefined),
      exists: async () => true,
      readFile: vi.fn(async () => null),
      digest: vi.fn(async () => new Uint8Array(32)),
      sleep: vi.fn(async () => undefined),
      now: () => 0,
    });
    s.onmessage?.({
      data: { type: "open", id: 1, path: "a.wav" },
    } as MessageEvent);
    s.onmessage?.({
      data: { type: "write", id: 2, bytes: new ArrayBuffer(2), offset: 0 },
    } as MessageEvent);
    await vi.waitFor(() =>
      expect(out).toContainEqual({ type: "result", id: 2 }),
    );
    expect(out.some((m) => m.type === "error")).toBe(false);
  });

  it("reports sync access handles unsupported under jsdom", () => {
    expect(createOpfsSyncEngine().supported).toBe(false);
  });

  it("answers an unknown message with an error and keeps the open handle", async () => {
    const { s, out } = scope();
    const close = vi.fn();
    startSyncWriterWorker(s, {
      supported: true,
      openHandle: async () => ({
        read: (b) => b.byteLength,
        write: (b) => b.byteLength,
        truncate: () => undefined,
        getSize: () => 0,
        flush: () => undefined,
        close,
      }),
      removeEntry: vi.fn(async () => undefined),
      exists: async () => true,
      readFile: vi.fn(async () => null),
      digest: vi.fn(async () => new Uint8Array(32)),
      sleep: vi.fn(async () => undefined),
      now: () => 0,
    });
    s.onmessage?.({
      data: { type: "open", id: 1, path: "a.wav" },
    } as MessageEvent);
    s.onmessage?.({ data: { type: "bogus", id: 2 } } as MessageEvent);
    s.onmessage?.({
      data: { type: "write", id: 3, bytes: new ArrayBuffer(2), offset: 0 },
    } as MessageEvent);
    await vi.waitFor(() => expect(out).toHaveLength(4));
    expect(out.slice(1)).toEqual([
      { type: "result", id: 1 },
      expect.objectContaining({ type: "error", id: 2 }),
      { type: "result", id: 3 },
    ]);
    expect(close).not.toHaveBeenCalled();
  });

  it("serves file operations through the worker scope in order", async () => {
    const { s, out } = scope();
    const fs = createFakeSyncOpfs();
    startSyncWriterWorker(s, fs.engine() as SyncWriterEngine);
    const path = "Sharecut Recordings/a/0/p/0.json";
    const bytes = patternBytes(9, 4);
    s.onmessage?.({
      data: { type: "writeFile", id: 1, path, bytes: bytes.slice().buffer },
    } as MessageEvent);
    s.onmessage?.({
      data: { type: "probe", id: 2, path: "Sharecut Recordings/.probe" },
    } as MessageEvent);
    await vi.waitFor(() => expect(out).toHaveLength(3));
    expect(out.slice(1)).toEqual([
      { type: "result", id: 1 },
      { type: "result", id: 2 },
    ]);
    expect(Array.from(fs.bytes(path) ?? [])).toEqual(Array.from(bytes));
  });

  it("never touches createWritable or FileSystemWritableFileStream in the worker graph", () => {
    const dir = dirname(fileURLToPath(import.meta.url));
    const files = [
      "syncWriter.worker.ts",
      "syncWriterProtocol.ts",
      "journal.ts",
      "opfsPath.ts",
    ]
      .map((name) => join(dir, name))
      .filter((file) => existsSync(file));
    expect(files.length).toBeGreaterThanOrEqual(3);
    for (const file of files) {
      const code = readFileSync(file, "utf8")
        .replace(/\/\*[\s\S]*?\*\//g, "")
        .replace(/^\s*\/\/.*$/gm, "");
      expect(code, file).not.toMatch(
        /createWritable|FileSystemWritableFileStream/,
      );
    }
  });
});
