import { sha256 } from "@noble/hashes/sha2.js";
import { vi } from "vitest";
import { KEEPER_OPFS_ROOT } from "../record/keeper/opfsPath";
import type { ByteStream } from "../record/keeper/store";
import {
  createSyncWriterHandler,
  type SyncWriterEngine,
  type SyncWriterInMsg,
  type SyncWriterOutMsg,
} from "../record/keeper/syncWriterProtocol";

export class FakeCrash extends Error {
  constructor(label: string) {
    super(`fake crash at ${label}`);
    this.name = "FakeCrash";
  }
}

export type FakeFault = {
  path: string;
  op: string;
  nth?: number;
  tear?: boolean;
  survive?: boolean;
  run?: () => void;
};

type ActiveFault = FakeFault & { seen: number; fired: boolean };

type FileRec = {
  durable: Uint8Array;
  volatile: Uint8Array;
  modified: number;
  locked: boolean;
};

export type FakeSyncOpfsOptions = {
  promises?: boolean;
  writable?: boolean;
  /** As in browsers: a page's file handle has no `createSyncAccessHandle`. */
  workerOnly?: boolean;
  lockedRead?: "ok" | "throws";
  staleRead?: "ok" | "throws";
  /** What a held file answers: Safari says InvalidStateError. */
  lockedError?: "NoModificationAllowedError" | "InvalidStateError";
  /** Bytes that all files together have room for; `setCapacity` changes it. */
  capacity?: number;
  /** What a write without room does: throw, or write what fits. */
  fullDisk?: "throws" | "short";
};

const SCJRNL_MAGIC = "SCJRNL01";

export const JOURNAL_SUFFIX = ".sharecut-next";

function copy(bytes: Uint8Array): Uint8Array {
  const out = new Uint8Array(bytes.byteLength);
  out.set(bytes);
  return out;
}

function notFound(name: string): DOMException {
  return new DOMException(`${name} not found`, "NotFoundError");
}

export function testJournal(payload: Uint8Array): Uint8Array {
  const out = new Uint8Array(48 + payload.byteLength);
  out.set(new TextEncoder().encode(SCJRNL_MAGIC), 0);
  new DataView(out.buffer).setBigUint64(8, BigInt(payload.byteLength), true);
  out.set(sha256(payload), 16);
  out.set(payload, 48);
  return out;
}

export function patternBytes(length: number, seed: number): Uint8Array {
  return Uint8Array.from({ length }, (_, i) => (seed + i * 7) % 251);
}

export class FakeFile {
  readonly size: number;
  readonly lastModified: number;
  readonly name = "fake";
  readonly type: string;
  private readonly data: Uint8Array;
  private readonly check: () => void;
  constructor(
    data: Uint8Array,
    lastModified: number,
    check: () => void = () => undefined,
    type = "",
  ) {
    this.type = type;
    this.data = copy(data);
    this.size = data.byteLength;
    this.lastModified = lastModified;
    this.check = check;
  }
  async arrayBuffer(): Promise<ArrayBuffer> {
    this.check();
    return copy(this.data).buffer as ArrayBuffer;
  }
  slice(start?: number, end?: number, type?: string): FakeFile {
    return new FakeFile(
      this.data.slice(start, end),
      this.lastModified,
      this.check,
      type,
    );
  }
}

type FakeDirRec = {
  dirs: Map<string, FakeDirRec>;
  files: Map<string, FileRec>;
};

export function createFakeSyncOpfs(options: FakeSyncOpfsOptions = {}) {
  const { lockedError = "NoModificationAllowedError" } = options;
  const busy = (name: string) =>
    new DOMException(`${name} is locked`, lockedError);
  const top: FakeDirRec = { dirs: new Map(), files: new Map() };
  const faults: ActiveFault[] = [];
  const log: string[] = [];
  const sleeps: number[] = [];
  let dead = false;
  let clock = 1_000;
  let diskBytes = 0;
  let capacity = options.capacity ?? Number.POSITIVE_INFINITY;

  const ret = <T>(value: T): T | Promise<T> =>
    options.promises ? Promise.resolve(value) : value;

  const hit = (op: string, path: string) => {
    if (dead) {
      throw new FakeCrash(`${op} ${path} after death`);
    }
    log.push(`${op} ${path}`);
    for (const fault of faults) {
      if (fault.op !== op || !path.endsWith(fault.path) || fault.fired) {
        continue;
      }
      fault.seen += 1;
      if (fault.seen !== (fault.nth ?? 1)) {
        continue;
      }
      fault.fired = true;
      if (fault.run) {
        fault.run();
        continue;
      }
      return fault;
    }
    return null;
  };

  const fire = (fault: ActiveFault, op: string, path: string) => {
    if (fault.survive !== true) {
      dead = true;
    }
    throw new FakeCrash(`${op} ${path}`);
  };

  const walk = (parts: string[], create: boolean): FakeDirRec => {
    let dir = top;
    for (const part of parts) {
      let next = dir.dirs.get(part);
      if (!next) {
        if (!create) {
          throw notFound(part);
        }
        next = { dirs: new Map(), files: new Map() };
        dir.dirs.set(part, next);
      }
      dir = next;
    }
    return dir;
  };

  const split = (path: string) => {
    const parts = path.split("/").filter(Boolean);
    const name = parts.pop() ?? "";
    return { parts, name };
  };

  const fileRec = (path: string, create: boolean): FileRec => {
    const { parts, name } = split(path);
    const dir = walk(parts, create);
    let rec = dir.files.get(name);
    if (!rec) {
      if (!create) {
        throw notFound(name);
      }
      rec = {
        durable: new Uint8Array(),
        volatile: new Uint8Array(),
        modified: clock++,
        locked: false,
      };
      dir.files.set(name, rec);
    }
    return rec;
  };

  const removeAt = (path: string) => {
    const { parts, name } = split(path);
    let dir: FakeDirRec;
    try {
      dir = walk(parts, false);
    } catch {
      throw notFound(name);
    }
    const rec = dir.files.get(name);
    if (!rec) {
      if (dir.dirs.delete(name)) {
        return;
      }
      throw notFound(name);
    }
    if (rec.locked) {
      throw busy(name);
    }
    dir.files.delete(name);
  };

  const resize = (rec: FileRec, size: number) => {
    const next = new Uint8Array(size);
    next.set(rec.volatile.subarray(0, size));
    rec.volatile = next;
  };

  const putVolatile = (
    rec: FileRec,
    bytes: Uint8Array,
    at: number,
    count = bytes.byteLength,
  ) => {
    if (at + count > rec.volatile.byteLength) {
      resize(rec, at + count);
    }
    rec.volatile.set(bytes.subarray(0, count), at);
    rec.modified = clock++;
  };

  const usedBytes = (dir: FakeDirRec = top): number =>
    [...dir.files.values()].reduce((n, rec) => n + rec.volatile.length, 0) +
    [...dir.dirs.values()].reduce((n, child) => n + usedBytes(child), 0);

  /** How much of a write that ends at `end` has room. */
  const fitting = (rec: FileRec, end: number, count: number): number => {
    if (!Number.isFinite(capacity)) return count;
    const over = end - rec.volatile.length - (capacity - usedBytes());
    if (over <= 0 || end <= rec.volatile.length) return count;
    if (options.fullDisk === "short") return Math.max(0, count - over);
    throw new DOMException("The disk is full", "QuotaExceededError");
  };

  const sah = (path: string, rec: FileRec) => {
    let closed = false;
    const guard = (op: string) => {
      if (closed) {
        throw new DOMException("closed", "InvalidStateError");
      }
      return hit(op, path);
    };
    return {
      read(buffer: Uint8Array, opts: { at: number }) {
        const fault = guard("read");
        if (fault) {
          fire(fault, "read", path);
        }
        const part = rec.volatile.subarray(
          opts.at,
          opts.at + buffer.byteLength,
        );
        buffer.set(part);
        return ret(part.byteLength) as number;
      },
      write(buffer: Uint8Array, opts: { at: number }) {
        const fault = guard("write");
        if (fault) {
          if (fault.tear) {
            const half = Math.floor(buffer.byteLength / 2);
            putVolatile(rec, buffer, opts.at, half);
            rec.durable = copy(rec.volatile);
          }
          fire(fault, "write", path);
        }
        const count = fitting(
          rec,
          opts.at + buffer.byteLength,
          buffer.byteLength,
        );
        putVolatile(rec, buffer, opts.at, count);
        diskBytes += count;
        return ret(count) as number;
      },
      truncate(size: number) {
        const fault = guard("truncate");
        if (fault) {
          fire(fault, "truncate", path);
        }
        resize(rec, size);
        return ret(undefined);
      },
      getSize() {
        const fault = guard("getSize");
        if (fault) {
          fire(fault, "getSize", path);
        }
        return ret(rec.volatile.byteLength) as number;
      },
      flush() {
        const fault = guard("flush");
        if (fault) {
          fire(fault, "flush", path);
        }
        rec.durable = copy(rec.volatile);
        return ret(undefined);
      },
      close() {
        const fault = guard("close");
        if (fault) {
          fire(fault, "close", path);
        }
        rec.durable = copy(rec.volatile);
        rec.locked = false;
        closed = true;
        return ret(undefined);
      },
    };
  };

  const openSah = async (path: string, opts: { create: boolean }) => {
    const fault = hit("open", path);
    if (fault) {
      fire(fault, "open", path);
    }
    const rec = fileRec(path, opts.create);
    if (rec.locked) {
      throw busy(path);
    }
    rec.locked = true;
    return sah(path, rec);
  };

  const fileHandle = (path: string): FileSystemFileHandle => {
    const handle = {
      kind: "file" as const,
      name: split(path).name,
      async getFile() {
        const fault = hit("getFile", path);
        if (fault) {
          fire(fault, "getFile", path);
        }
        const rec = fileRec(path, false);
        if (rec.locked && options.lockedRead === "throws") {
          throw busy(path);
        }
        const seen = rec.modified;
        return new FakeFile(rec.volatile, rec.modified, () => {
          const fault = hit("file.read", path);
          if (fault) {
            fire(fault, "file.read", path);
          }
          if (options.staleRead !== "throws") {
            return;
          }
          let current: FileRec | null;
          try {
            current = fileRec(path, false);
          } catch {
            current = null;
          }
          if (current !== rec || rec.modified !== seen) {
            throw new DOMException(
              `${path} changed after its snapshot`,
              "NotReadableError",
            );
          }
        });
      },
      async createSyncAccessHandle() {
        return openSah(path, { create: false });
      },
    } as unknown as Record<string, unknown>;
    if (options.workerOnly) {
      delete handle.createSyncAccessHandle;
    }
    if (options.writable) {
      handle.createWritable = async (opts?: { keepExistingData?: boolean }) => {
        const rec = fileRec(path, false);
        let staged = opts?.keepExistingData
          ? copy(rec.volatile)
          : new Uint8Array();
        diskBytes += staged.byteLength;
        let cursor = 0;
        const stage = (bytes: Uint8Array, at: number) => {
          if (at + bytes.byteLength > staged.byteLength) {
            const next = new Uint8Array(at + bytes.byteLength);
            next.set(staged);
            staged = next;
          }
          staged.set(bytes, at);
        };
        return {
          async write(data: Uint8Array | ArrayBuffer) {
            const fault = hit("writable.write", path);
            if (fault) {
              fire(fault, "writable.write", path);
            }
            const bytes = ArrayBuffer.isView(data)
              ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
              : new Uint8Array(data);
            stage(bytes, cursor);
            diskBytes += bytes.byteLength;
            cursor += bytes.byteLength;
          },
          async seek(offset: number) {
            cursor = offset;
          },
          async truncate(size: number) {
            const next = new Uint8Array(size);
            next.set(staged.subarray(0, size));
            staged = next;
          },
          async close() {
            const fault = hit("writable.close", path);
            if (fault) {
              fire(fault, "writable.close", path);
            }
            rec.volatile = copy(staged);
            rec.durable = copy(staged);
            rec.modified = clock++;
          },
          async abort() {
            staged = new Uint8Array();
          },
        };
      };
    }
    return handle as unknown as FileSystemFileHandle;
  };

  const dirHandle = (prefix: string): FileSystemDirectoryHandle => {
    const join = (name: string) => (prefix ? `${prefix}/${name}` : name);
    const handle = {
      kind: "directory" as const,
      name: split(prefix).name,
      async getDirectoryHandle(name: string, opts?: { create?: boolean }) {
        walk(
          [...prefix.split("/").filter(Boolean), name],
          opts?.create === true,
        );
        return dirHandle(join(name));
      },
      async getFileHandle(name: string, opts?: { create?: boolean }) {
        const path = join(name);
        const fault = hit("getFileHandle", path);
        if (fault) {
          fire(fault, "getFileHandle", path);
        }
        fileRec(path, opts?.create === true);
        return fileHandle(path);
      },
      async removeEntry(name: string) {
        const path = join(name);
        const fault = hit("removeEntry", path);
        if (fault) {
          fire(fault, "removeEntry", path);
        }
        removeAt(path);
      },
      async *entries() {
        const dir = walk(prefix.split("/").filter(Boolean), false);
        for (const name of [...dir.dirs.keys()]) {
          yield [name, dirHandle(join(name))] as const;
        }
        for (const name of [...dir.files.keys()]) {
          yield [name, fileHandle(join(name))] as const;
        }
      },
    };
    return handle as unknown as FileSystemDirectoryHandle;
  };

  const engine = (): SyncWriterEngine =>
    ({
      supported: true,
      openHandle: (path: string, opts?: { create: boolean }) =>
        openSah(path, opts ?? { create: true }),
      async removeEntry(path: string) {
        const fault = hit("removeEntry", path);
        if (fault) {
          fire(fault, "removeEntry", path);
        }
        try {
          removeAt(path);
        } catch (error) {
          if (error instanceof DOMException && error.name === "NotFoundError") {
            return;
          }
          throw error;
        }
      },
      exists: async (path: string) => bytes(path) !== null,
      async readFile(path: string) {
        const fault = hit("readFile", path);
        if (fault) {
          fire(fault, "readFile", path);
        }
        let rec: FileRec;
        try {
          rec = fileRec(path, false);
        } catch (error) {
          if (error instanceof DOMException && error.name === "NotFoundError") {
            return null;
          }
          throw error;
        }
        if (rec.locked && options.lockedRead === "throws") {
          throw busy(path);
        }
        return copy(rec.volatile);
      },
      async digest(bytes: Uint8Array) {
        return sha256(bytes);
      },
      async sleep(ms: number) {
        sleeps.push(ms);
      },
      now: () => 0,
    }) as unknown as SyncWriterEngine;

  const seed = (path: string, bytes: Uint8Array) => {
    const rec = fileRec(path, true);
    rec.durable = copy(bytes);
    rec.volatile = copy(bytes);
    rec.modified = clock++;
  };

  const bytes = (path: string): Uint8Array | null => {
    try {
      return copy(fileRec(path, false).volatile);
    } catch {
      return null;
    }
  };

  const files = (): Map<string, Uint8Array> => {
    const out = new Map<string, Uint8Array>();
    const sweep = (dir: FakeDirRec, prefix: string) => {
      for (const [name, rec] of dir.files) {
        out.set(prefix ? `${prefix}/${name}` : name, copy(rec.volatile));
      }
      for (const [name, child] of dir.dirs) {
        sweep(child, prefix ? `${prefix}/${name}` : name);
      }
    };
    sweep(top, "");
    return out;
  };

  const countOf = (needle: string) =>
    log.filter((entry) => entry === needle).length;

  return {
    root: dirHandle(""),
    engine,
    log,
    sleeps,
    seed,
    bytes,
    files,
    countOf,
    /** Written so far, counting the copy a `createWritable` starts with. */
    diskBytes: () => diskBytes,
    exists: (path: string) => bytes(path) !== null,
    usedBytes: () => usedBytes(),
    setCapacity(next: number) {
      capacity = next;
    },
    inject(fault: FakeFault): ActiveFault {
      const active = { ...fault, seen: 0, fired: false };
      faults.push(active);
      return active;
    },
    hold(path: string): () => void {
      const rec = fileRec(path, false);
      rec.locked = true;
      return () => {
        rec.locked = false;
      };
    },
    restart() {
      dead = false;
      const sweep = (dir: FakeDirRec) => {
        for (const rec of dir.files.values()) {
          rec.volatile = copy(rec.durable);
          rec.locked = false;
        }
        for (const child of dir.dirs.values()) {
          sweep(child);
        }
      };
      sweep(top);
    },
    /** What ending a worker does to a handle it still held. */
    unlock(path: string): void {
      const { parts, name } = split(path);
      const rec = walk(parts, false).files.get(name);
      if (rec) rec.locked = false;
    },
    releaseAll() {
      const sweep = (dir: FakeDirRec) => {
        for (const rec of dir.files.values()) {
          rec.locked = false;
        }
        for (const child of dir.dirs.values()) {
          sweep(child);
        }
      };
      sweep(top);
    },
    names(dirPath: string): string[] {
      try {
        const dir = walk(dirPath.split("/").filter(Boolean), false);
        return [...dir.files.keys()].sort();
      } catch {
        return [];
      }
    },
    storage: { getDirectory: async () => dirHandle("") },
    install() {
      vi.stubGlobal("navigator", {
        storage: { getDirectory: async () => dirHandle("") },
      });
    },
  };
}

export function unreadableTake(
  root: FileSystemDirectoryHandle,
  take: string,
  broken: () => boolean = () => true,
): FileSystemDirectoryHandle {
  const wrap = (dir: FileSystemDirectoryHandle): FileSystemDirectoryHandle =>
    Object.assign(Object.create(dir), {
      getDirectoryHandle: async (
        name: string,
        opts?: FileSystemGetDirectoryOptions,
      ) => {
        if (name === take && broken()) {
          throw new DOMException("disk", "UnknownError");
        }
        return wrap(await dir.getDirectoryHandle(name, opts));
      },
    });
  return wrap(root);
}

export type FakeSyncOpfs = ReturnType<typeof createFakeSyncOpfs>;

export type LoopbackSyncWriter = {
  open(path: string): Promise<ByteStream>;
  probe(path: string): Promise<void>;
  writeFile(path: string, bytes: Uint8Array): Promise<void>;
  rewriteHeader(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void>;
};

let nextId = 1;

async function call(
  handler: (msg: SyncWriterInMsg) => Promise<SyncWriterOutMsg>,
  msg: Record<string, unknown>,
): Promise<void> {
  const reply = await handler({
    ...msg,
    id: nextId++,
  } as unknown as SyncWriterInMsg);
  if (reply.type === "error") {
    throw Object.assign(new Error(reply.message), { name: reply.name });
  }
}

export function loopbackSyncWriter(fs: FakeSyncOpfs): LoopbackSyncWriter {
  const fileOp = (msg: Record<string, unknown>) =>
    call(createSyncWriterHandler(fs.engine()), msg);
  return {
    async open(path) {
      const handler = createSyncWriterHandler(fs.engine());
      await call(handler, { type: "open", path });
      return {
        async write(bytes, offset) {
          await call(handler, {
            type: "write",
            bytes: copy(bytes).buffer,
            offset: offset ?? 0,
          });
        },
        async close() {
          await call(handler, { type: "close" });
        },
        abort() {
          fs.releaseAll();
        },
      };
    },
    probe: (path) => fileOp({ type: "probe", path }),
    writeFile: (path, bytes) =>
      fileOp({ type: "writeFile", path, bytes: copy(bytes).buffer }),
    rewriteHeader: (path, header, byteLength) =>
      fileOp({
        type: "rewriteHeader",
        path,
        header: copy(header).buffer,
        byteLength,
      }),
  };
}

export const FAKE_KEEPER_DIR = `${KEEPER_OPFS_ROOT}/a/0/p`;
