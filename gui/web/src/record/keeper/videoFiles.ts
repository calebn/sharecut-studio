/**
 * A guest's camera files in OPFS (#6040): written, read and hashed off the
 * page, in workers of their own, so a slow video write never holds up audio.
 */
import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { audioReservePath } from "./audioReserve";
import {
  createSyncWriterClient,
  type SyncWriterClient,
  type SyncWriterClientOptions,
} from "./syncWriterClient";
import {
  connectSyncWriter,
  inTime,
  type SyncWriterConn,
  type SyncWriterWorker,
  WRITER_REQUEST_BASE_MS,
} from "./syncWriterConn";
import { VIDEO_UPLOAD_PART_BYTES } from "./videoUploadPacer";

/** Longer than audio's: nothing is lost while a segment waits to open. */
const VIDEO_WORKER_START_MS = 5_000;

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

/** A file, or one that is only read a part at a time: each part can be read again. */
export type Hashable = {
  readonly size: number;
  slice(start: number, end: number): Blob | Promise<Blob>;
};

export type VideoFiles = Pick<SyncWriterClient, "writeFile"> & {
  /** Rejects with `SyncWriterUnavailableError` where no worker can write. */
  open(path: string): Promise<VideoSegmentFileHandle>;
  /** The file's SHA-256. `check` runs before each part and throws to stop. */
  digest(file: Hashable, check?: () => void): Promise<string>;
};

type HashPart = (part: Blob, last: boolean) => Promise<string | undefined>;

async function hashParts(
  file: Hashable,
  check: () => void,
  hashPart: HashPart,
): Promise<string> {
  for (let at = 0; ; at += VIDEO_UPLOAD_PART_BYTES) {
    check();
    const last = at + VIDEO_UPLOAD_PART_BYTES >= file.size;
    const part = await file.slice(at, at + VIDEO_UPLOAD_PART_BYTES);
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

function fileHandle(
  conn: SyncWriterConn,
  needs: () => string | undefined,
): VideoSegmentFileHandle {
  return {
    writeAt: (offset, data) => {
      const bytes = data.slice().buffer as ArrayBuffer;
      return inTime(
        conn,
        bytes.byteLength,
        conn.request(
          (id) => ({ type: "write", id, bytes, offset, needs: needs() }),
          [bytes],
        ),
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
  /** A file without which no video is written: the audio's reserve. */
  needs: () => string | undefined = () => undefined,
): VideoFiles {
  const client = createSyncWriterClient(spawn, {
    readyTimeoutMs: VIDEO_WORKER_START_MS,
    openTimeoutMs: VIDEO_WORKER_START_MS,
    fileOpBaseMs: VIDEO_WORKER_START_MS + WRITER_REQUEST_BASE_MS,
    ...options,
  });

  const digestInWorker = async (
    file: Hashable,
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
    open: async (path) => fileHandle(await client.openConn(path), needs),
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
  shared ??= createVideoFiles(spawnVideoSyncWorker, {}, audioReservePath);
  return shared;
}
