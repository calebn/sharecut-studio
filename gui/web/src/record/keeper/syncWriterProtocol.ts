/** Messages between keeper `syncWriterClient` and `syncWriter.worker` (one worker per open segment). */
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import {
  decodeJournal,
  encodeJournal,
  journalPath,
  type KeeperDigest,
} from "./journal";
import { isFileLocked } from "./opfsPath";

export const KEEPER_FLUSH_INTERVAL_MS = 2_000;
export { KEEPER_JOURNAL_HEADER_BYTES } from "./journal";
export { KEEPER_JOURNAL_SUFFIX } from "./opfsPath";

const SYNC_WRITER_CONTENTION_BACKOFF_MS = [25, 100, 250] as const;
/** Longer, as audio is lost without that room and a slow disk may be syncing it. */
const RESERVE_RELEASE_WAITS_MS = [25, 100, 250, 1_000] as const;

const KEEPER_REWRITE_CHANGED_MESSAGE =
  "The finalized full-quality recording changed before its details were saved.";

/** For audio: a file whose room a write takes when it has none (`audioReserve.ts`). */
type MayTake = { reserve?: string };

export type SyncWriterInMsg =
  | ({ type: "open"; id: number; path: string } & MayTake)
  | ({
      type: "write";
      id: number;
      bytes: ArrayBuffer;
      offset: number;
      /** For video: the write is refused once this file is gone. */
      needs?: string;
    } & MayTake)
  | { type: "flush"; id: number }
  | { type: "truncate"; id: number; byteLength: number }
  | { type: "size"; id: number }
  | { type: "read"; id: number; start: number; end: number }
  | ({ type: "close"; id: number } & MayTake)
  /** One file's parts in order; the last one is answered with the SHA-256. */
  | { type: "hash"; id: number; part: Blob; last: boolean }
  | { type: "probe"; id: number; path: string }
  /** The next bytes of a file that only holds room; answers how long it took, in ms. */
  | {
      type: "fill";
      id: number;
      path: string;
      /** Written again and again. */
      block: Uint8Array<ArrayBuffer>;
      offset: number;
      byteLength: number;
    }
  | ({
      type: "writeFile";
      id: number;
      path: string;
      bytes: ArrayBuffer;
    } & MayTake)
  | ({
      type: "rewriteHeader";
      id: number;
      path: string;
      header: ArrayBuffer;
      byteLength: number;
    } & MayTake);

export type SyncWriterOutMsg =
  | { type: "ready"; supported: boolean }
  | { type: "result"; id: number; value?: number | string | ArrayBuffer }
  | { type: "error"; id: number; name: string; message: string };

/** Structural subset of FileSystemSyncAccessHandle; methods may return promises on Safari < 16.4. */
export type SyncAccessHandleLike = {
  read(buffer: Uint8Array, options: { at: number }): number | Promise<number>;
  write(buffer: Uint8Array, options: { at: number }): number | Promise<number>;
  truncate(size: number): void | Promise<void>;
  getSize(): number | Promise<number>;
  flush(): void | Promise<void>;
  close(): void | Promise<void>;
};

export type SyncWriterEngine = {
  supported: boolean;
  openHandle(
    path: string,
    options?: { create: boolean },
  ): Promise<SyncAccessHandleLike>;
  removeEntry(path: string): Promise<void>;
  exists(path: string): Promise<boolean>;
  readFile(path: string): Promise<Uint8Array | null>;
  digest: KeeperDigest;
  sleep(ms: number): Promise<void>;
  now(): number;
};

/** Thrown by the client when in-place writes are unavailable; the sink falls back to createWritable. */
export class SyncWriterUnavailableError extends Error {
  readonly reason: "unsupported" | "failed";

  constructor(reason: "unsupported" | "failed", options?: ErrorOptions) {
    super("In-place OPFS writes are unavailable.", options);
    this.name = "SyncWriterUnavailableError";
    this.reason = reason;
  }
}

export function createSyncWriterHandler(
  engine: SyncWriterEngine,
): (msg: SyncWriterInMsg) => Promise<SyncWriterOutMsg> {
  let handle: SyncAccessHandleLike | null = null;
  let flushedAt = 0;
  let hash: ReturnType<typeof sha256.create> | null = null;
  const fileOps = createFileOpsHandler(engine);
  const opened = (): SyncAccessHandleLike => {
    if (!handle) {
      throw new Error("The full-quality recording writer is not open");
    }
    return handle;
  };
  const flush = async () => {
    await sync(opened());
    flushedAt = engine.now();
  };
  return async (msg) => {
    try {
      switch (msg.type) {
        case "open": {
          if (handle) {
            throw new Error(
              "The full-quality recording writer is already open",
            );
          }
          handle = await takingReserve(engine, msg.reserve, () =>
            contended(engine, () => engine.openHandle(msg.path)),
          );
          flushedAt = engine.now();
          break;
        }
        case "write": {
          const file = opened();
          if (msg.needs && !(await engine.exists(msg.needs))) {
            throw noRoom("The audio recording took the room it had kept");
          }
          await takingReserve(engine, msg.reserve, async () => {
            await writeExactly(file, new Uint8Array(msg.bytes), msg.offset);
            if (engine.now() - flushedAt >= KEEPER_FLUSH_INTERVAL_MS) {
              await flush();
            }
          });
          break;
        }
        case "flush": {
          await flush();
          break;
        }
        case "truncate": {
          await opened().truncate(msg.byteLength);
          break;
        }
        case "size": {
          const value = await opened().getSize();
          return { type: "result", id: msg.id, value };
        }
        case "read": {
          const value = new ArrayBuffer(msg.end - msg.start);
          await readExactly(opened(), new Uint8Array(value), msg.start);
          return { type: "result", id: msg.id, value };
        }
        case "hash": {
          hash ??= sha256.create();
          hash.update(new Uint8Array(await msg.part.arrayBuffer()));
          if (!msg.last) {
            break;
          }
          const value = bytesToHex(hash.digest());
          hash = null;
          return { type: "result", id: msg.id, value };
        }
        case "close": {
          if (handle) {
            const open = handle;
            handle = null;
            try {
              await takingReserve(engine, msg.reserve, () => sync(open));
            } finally {
              await open.close();
            }
          }
          break;
        }
        case "probe":
        case "fill":
        case "writeFile":
        case "rewriteHeader": {
          if (handle) {
            throw new DOMException(
              "The full-quality recording writer is open for a segment",
              "InvalidStateError",
            );
          }
          return { type: "result", id: msg.id, value: await fileOps(msg) };
        }
        default: {
          const unknown: { type?: unknown } = msg;
          throw new Error(
            `unknown full-quality recording writer message ${String(unknown.type)}`,
          );
        }
      }
      return { type: "result", id: msg.id };
    } catch (error) {
      return errorReply(msg.id, error);
    }
  };
}

/** Waits out a lock that another handle on the file is about to let go. */
export async function contended<T>(
  engine: Pick<SyncWriterEngine, "sleep">,
  op: () => Promise<T>,
  waits: readonly number[] = SYNC_WRITER_CONTENTION_BACKOFF_MS,
): Promise<T> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await op();
    } catch (error) {
      const wait = waits[attempt];
      if (wait === undefined || !isFileLocked(error)) {
        throw error;
      }
      await engine.sleep(wait);
    }
  }
}

/** Whether a write failed for want of room, also as a worker's answer. */
export function isOutOfRoom(error: unknown): boolean {
  return errorField(error, "name") === "QuotaExceededError";
}

function noRoom(message: string): DOMException {
  return new DOMException(message, "QuotaExceededError");
}

/**
 * A step for audio that fails gets the reserve's room and is done once more.
 * Any failure counts, because browsers don't agree on what a full disk is
 * called, but not a file that something else has open.
 */
async function takingReserve<T>(
  engine: SyncWriterEngine,
  reserve: string | undefined,
  step: () => Promise<T>,
): Promise<T> {
  try {
    return await step();
  } catch (error) {
    if (!reserve || isFileLocked(error)) throw error;
    await contended(
      engine,
      () => engine.removeEntry(reserve),
      RESERVE_RELEASE_WAITS_MS,
    ).catch(() => undefined);
    return step();
  }
}

type FileOpMsg = Extract<
  SyncWriterInMsg,
  { type: "probe" | "fill" | "writeFile" | "rewriteHeader" }
>;

function createFileOpsHandler(
  engine: SyncWriterEngine,
): (msg: FileOpMsg) => Promise<number | undefined> {
  const open = (path: string, create: boolean): Promise<SyncAccessHandleLike> =>
    contended(engine, () => engine.openHandle(path, { create }));

  const commit = async (path: string, bytes: Uint8Array): Promise<void> => {
    const handle = await open(path, true);
    try {
      await writeExactly(handle, bytes, 0);
      await handle.truncate(bytes.byteLength);
      await sync(handle);
    } finally {
      await handle.close();
    }
  };

  const rollForward = async (path: string, journal: string): Promise<void> => {
    const raw = await contended(engine, () => engine.readFile(journal));
    if (!raw) {
      return;
    }
    const payload = await decodeJournal(raw, engine.digest);
    if (payload) {
      await commit(path, payload);
    }
  };

  const writeFile = async (path: string, bytes: Uint8Array): Promise<void> => {
    const journal = journalPath(path);
    // An abandoned write may have left the target torn, so finish it before replacing the journal.
    await rollForward(path, journal);
    const record = await encodeJournal(bytes, engine.digest);
    const handle = await open(journal, true);
    try {
      await handle.truncate(0);
      await writeExactly(handle, record, 0);
      await handle.truncate(record.byteLength);
      await sync(handle);
    } finally {
      await handle.close();
    }
    await commit(path, bytes);
    await engine.removeEntry(journal);
  };

  const rewriteHeader = async (
    path: string,
    header: Uint8Array,
    byteLength: number,
    reserve: string | undefined,
  ): Promise<void> => {
    const handle = await open(path, false);
    try {
      const size = await handle.getSize();
      if (size < byteLength || header.byteLength > byteLength) {
        throw new Error(KEEPER_REWRITE_CHANGED_MESSAGE);
      }
      await takingReserve(engine, reserve, async () => {
        // Truncate first: recovery sizes PCM from the file length, so a crash with the
        // header written first would bring back audio from after the pause cutoff.
        await handle.truncate(byteLength);
        await sync(handle);
        await writeExactly(handle, header, 0);
        await sync(handle);
      });
    } finally {
      await handle.close();
    }
  };

  const probe = async (path: string): Promise<void> => {
    try {
      const handle = await open(path, true);
      try {
        await writeExactly(handle, new Uint8Array([0, 1]), 0);
        await handle.truncate(1);
        await sync(handle);
        const size = await handle.getSize();
        if (size !== 1) {
          throw new Error(
            `The full-quality recording writer kept ${size} of 1 byte`,
          );
        }
        const back = new Uint8Array(1);
        await readExactly(handle, back, 0);
        if (back[0] !== 0) {
          throw new Error("The full-quality recording writer read back a hole");
        }
      } finally {
        await handle.close();
      }
    } finally {
      await engine.removeEntry(path).catch(() => undefined);
    }
  };

  /**
   * The file is open only while it is written, so audio can remove it between
   * two steps; the next step then fails, as it makes no new file.
   */
  const fill = async (
    msg: Extract<FileOpMsg, { type: "fill" }>,
  ): Promise<number> => {
    const { path, block, offset, byteLength } = msg;
    const startedAt = engine.now();
    const handle = await open(path, offset === 0);
    try {
      for (let at = 0; at < byteLength; at += block.byteLength) {
        const part = block.subarray(0, byteLength - at);
        await writeExactly(handle, part, offset + at);
      }
      await sync(handle);
    } catch (error) {
      // At once, and here: audio may be waiting for this room.
      await handle.truncate(0);
      throw error;
    } finally {
      await handle.close();
    }
    return engine.now() - startedAt;
  };

  return async (msg) => {
    if (msg.type === "probe") {
      await probe(msg.path);
      return;
    }
    if (msg.type === "fill") return fill(msg);
    if (msg.type === "writeFile") {
      await takingReserve(engine, msg.reserve, () =>
        writeFile(msg.path, new Uint8Array(msg.bytes)),
      );
      return;
    }
    await rewriteHeader(
      msg.path,
      new Uint8Array(msg.header),
      msg.byteLength,
      msg.reserve,
    );
  };
}

/** WebKit says InvalidStateError when the disk doesn't take what was written. */
async function storing<T>(step: () => T | Promise<T>): Promise<T> {
  try {
    return await step();
  } catch (error) {
    if (errorField(error, "name") !== "InvalidStateError") throw error;
    throw noRoom(errorField(error, "message") ?? "");
  }
}

function sync(handle: SyncAccessHandleLike): Promise<void> {
  return storing(() => handle.flush());
}

async function writeExactly(
  handle: SyncAccessHandleLike,
  bytes: Uint8Array,
  at: number,
): Promise<void> {
  const written = await storing(() => handle.write(bytes, { at }));
  if (written !== bytes.byteLength) {
    throw noRoom(
      `The full-quality recording writer wrote ${written} of ${bytes.byteLength} bytes`,
    );
  }
}

async function readExactly(
  handle: SyncAccessHandleLike,
  into: Uint8Array,
  at: number,
): Promise<void> {
  const read = await handle.read(into, { at });
  if (read !== into.byteLength) {
    throw new Error(
      `The full-quality recording writer read ${read} of ${into.byteLength} bytes`,
    );
  }
}

/** Serialize any thrown value as an error reply for request `id`. */
export function errorReply(id: number, error: unknown): SyncWriterOutMsg {
  return {
    type: "error",
    id,
    name: errorField(error, "name") ?? "Error",
    message: errorField(error, "message") ?? String(error),
  };
}

/** Duck-typed so a DOMException from another realm keeps its name. */
function errorField(error: unknown, key: "name" | "message"): string | null {
  if (typeof error !== "object" || error === null) {
    return null;
  }
  const value = (error as Record<string, unknown>)[key];
  return typeof value === "string" ? value : null;
}
