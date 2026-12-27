/**
 * A guest's camera files in OPFS (#6040): written, read and hashed off the
 * page, in workers of their own, so a slow video write never holds up audio.
 */
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import {
  createSyncWriterClient,
  type SyncWriterClient,
  type SyncWriterClientOptions,
} from "./syncWriterClient";
import {
  connectSyncWriter,
  type SyncWriterConn,
  type SyncWriterWorker,
  timedOut,
} from "./syncWriterConn";
import { VIDEO_UPLOAD_PART_BYTES } from "./videoUploadPacer";

/** Longer than audio's: nothing is lost while a segment waits to open. */
const VIDEO_WORKER_START_MS = 5_000;
const VIDEO_REQUEST_BASE_MS = 10_000;
const SLOWEST_BYTES_PER_MS = 5_000;

export type VideoSegmentFileHandle = {
  readonly writeAt: (offsetBytes: number, bytes: Uint8Array) => Promise<void>;
  readonly flush: () => Promise<void>;
  readonly truncate: (byteLength: number) => Promise<void>;
  readonly readRange: (
    startBytes: number,
    endBytes: number,
  ) => Promise<Uint8Array>;
  readonly size: () => Promise<number>;
  readonly close: () => Promise<void>;
};

export type VideoFiles = Pick<SyncWriterClient, "writeFile"> & {
  /** Rejects with `SyncWriterUnavailableError` where no worker can write. */
  open(path: string): Promise<VideoSegmentFileHandle>;
  /** The file's SHA-256. `check` runs before each part and throws to stop. */
  digest(file: Blob, check?: () => void): Promise<string>;
};

type HashPart = (part: Blob, last: boolean) => Promise<string | undefined>;

async function hashParts(
  file: Blob,
  check: () => void,
  hashPart: HashPart,
): Promise<string> {
  for (let at = 0; ; at += VIDEO_UPLOAD_PART_BYTES) {
    check();
    const last = at + VIDEO_UPLOAD_PART_BYTES >= file.size;
    const part = file.slice(at, at + VIDEO_UPLOAD_PART_BYTES);
    const digest = await hashPart(part, last);
    if (digest === undefined) continue;
    check();
    return digest;
  }
}

function hashOnPage(): HashPart {
  const hash = sha256.create();
  return async (part, last) => {
    hash.update(new Uint8Array(await part.arrayBuffer()));
    return last ? bytesToHex(hash.digest()) : undefined;
  };
}

/** Ends a worker that does not answer in time, which also frees its file. */
async function inTime<T>(
  conn: SyncWriterConn,
  bytes: number,
  request: Promise<T>,
): Promise<T> {
  const limit = VIDEO_REQUEST_BASE_MS + bytes / SLOWEST_BYTES_PER_MS;
  const timer = setTimeout(() => conn.fail(timedOut()), limit);
  try {
    return await request;
  } finally {
    clearTimeout(timer);
  }
}

function fileHandle(conn: SyncWriterConn): VideoSegmentFileHandle {
  return {
    writeAt: (offset, data) => {
      const bytes = data.slice().buffer as ArrayBuffer;
      return inTime(
        conn,
        bytes.byteLength,
        conn.request((id) => ({ type: "write", id, bytes, offset }), [bytes]),
      );
    },
    flush: () =>
      inTime(
        conn,
        0,
        conn.request((id) => ({ type: "flush", id })),
      ),
    truncate: (byteLength) =>
      inTime(
        conn,
        0,
        conn.request((id) => ({ type: "truncate", id, byteLength })),
      ),
    readRange: async (start, end) =>
      new Uint8Array(
        await inTime(
          conn,
          end - start,
          conn.request<ArrayBuffer>((id) => ({ type: "read", id, start, end })),
        ),
      ),
    size: () =>
      inTime(
        conn,
        0,
        conn.request<number>((id) => ({ type: "size", id })),
      ),
    close: async () => {
      try {
        await inTime(
          conn,
          0,
          conn.request((id) => ({ type: "close", id })),
        );
      } finally {
        conn.worker.terminate();
      }
    },
  };
}

export function createVideoFiles(
  spawn: () => SyncWriterWorker | null,
  options: SyncWriterClientOptions = {},
): VideoFiles {
  const client = createSyncWriterClient(spawn, {
    readyTimeoutMs: VIDEO_WORKER_START_MS,
    openTimeoutMs: VIDEO_WORKER_START_MS,
    fileOpBaseMs: VIDEO_WORKER_START_MS + VIDEO_REQUEST_BASE_MS,
    ...options,
  });

  const digestInWorker = async (
    file: Blob,
    check: () => void,
  ): Promise<string | null> => {
    const conn = connectSyncWriter(spawn, VIDEO_WORKER_START_MS);
    if (!conn) return null;
    try {
      if ((await conn.ready) === "failed") return null;
      return await hashParts(file, check, (part, last) =>
        inTime(
          conn,
          part.size,
          conn.request<string | undefined>((id) => ({
            type: "hash",
            id,
            part,
            last,
          })),
        ),
      );
    } catch {
      return null;
    } finally {
      conn.worker.terminate();
    }
  };

  return {
    writeFile: client.writeFile,
    open: async (path) => fileHandle(await client.openConn(path)),
    digest: async (file, check = () => undefined) =>
      (await digestInWorker(file, check)) ??
      hashParts(file, check, hashOnPage()),
  };
}

function spawnVideoSyncWorker(): SyncWriterWorker | null {
  if (typeof Worker === "undefined") {
    return null;
  }
  return new Worker(new URL("./syncWriter.worker.ts", import.meta.url), {
    type: "module",
    name: "sharecut-video-writer",
  }) as unknown as SyncWriterWorker;
}

let shared: VideoFiles | null = null;

export function sharedVideoFiles(): VideoFiles {
  shared ??= createVideoFiles(spawnVideoSyncWorker);
  return shared;
}
