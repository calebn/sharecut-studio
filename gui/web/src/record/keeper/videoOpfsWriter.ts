/**
 * Durable segment `VideoWriterSink` over OPFS / injectable file handles
 * (`#6040` / `#6310`).
 *
 * Isolation guarantee:
 * - `append()` writes bytes to the segment file handle without advancing
 *   `durableBytes`.
 * - `flush()` syncs the underlying handle and commits `durableBytes`.
 * - `read()` serves strictly `[0, durableBytes)`, keeping uncommitted tail bytes
 *   invisible to upload readers.
 * - `recoverDurableSegment()` truncates any unflushed trailing bytes past
 *   `durableLenBytes` so recovered segments have zero corrupt trailing bytes.
 */

import { assertSafePart, KEEPER_OPFS_ROOT, opfsFileHandle } from "./opfsPath";
import type { VideoWriterSink } from "./videoKeeperRuntime";
import type { SegmentClaims } from "./videoSegmentClaims";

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

export type VideoSegmentStorageBackend = {
  readonly openSegmentFile: (
    segmentIndex: number,
  ) => Promise<VideoSegmentFileHandle>;
};

export type VideoSegmentRecoveryReport = {
  readonly segmentIndex: number;
  readonly observedBytes: number;
  readonly truncatedToBytes: number;
  readonly discardedTrailingBytes: number;
};

export type VideoOpfsWriter = VideoWriterSink & {
  readonly durableSizeBytes: (segmentIndex: number) => number;
  readonly observedSizeBytes: (segmentIndex: number) => Promise<number>;
  readonly recoverDurableSegment: (
    segmentIndex: number,
    durableLenBytes: number,
  ) => Promise<VideoSegmentRecoveryReport>;
  readonly closeAll: () => Promise<void>;
};

export type OpfsVideoStorageOptions = {
  readonly sessionId: string;
  readonly takeIndex: number;
  readonly participantId: string;
  readonly root?: FileSystemDirectoryHandle;
};

type SegmentState = {
  handle: VideoSegmentFileHandle;
  writtenBytes: number;
  durableBytes: number;
  queue: Promise<void>;
};

type SyncAccessHandleLike = {
  getSize(): number;
  write(buffer: BufferSource, options?: { at?: number }): number;
  flush(): void;
  truncate(newSize: number): void;
  read(buffer: BufferSource, options?: { at?: number }): number;
  close(): void;
};

type WritableFileHandleLike = FileSystemFileHandle & {
  createSyncAccessHandle?: () => Promise<SyncAccessHandleLike>;
};

function assertSegmentIndex(segmentIndex: number): number {
  if (!Number.isSafeInteger(segmentIndex) || segmentIndex < 0) {
    throw new RangeError(
      `segmentIndex must be a non-negative safe integer (got ${String(segmentIndex)})`,
    );
  }
  return segmentIndex;
}

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(bytes.byteLength);
  new Uint8Array(copy).set(bytes);
  return copy;
}

function buildVideoSegmentPath(
  opts: Pick<
    OpfsVideoStorageOptions,
    "sessionId" | "takeIndex" | "participantId"
  >,
  segmentIndex: number,
): string {
  const takePart = assertSafePart(String(assertSegmentIndex(opts.takeIndex)));
  const segPart = assertSafePart(
    `video-${String(assertSegmentIndex(segmentIndex))}.mp4`,
  );
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(opts.sessionId),
    takePart,
    assertSafePart(opts.participantId),
    segPart,
  ].join("/");
}

function createSyncAccessFileHandle(
  syncHandle: SyncAccessHandleLike,
): VideoSegmentFileHandle {
  let closed = false;
  return {
    writeAt: async (offsetBytes, bytes) => {
      if (closed) throw new Error("SyncAccessHandle is closed");
      let written = 0;
      while (written < bytes.byteLength) {
        const chunk = new Uint8Array(toArrayBuffer(bytes.subarray(written)));
        const count = syncHandle.write(chunk, { at: offsetBytes + written });
        if (count <= 0) {
          throw new Error("Short write on OPFS SyncAccessHandle");
        }
        written += count;
      }
    },
    flush: async () => {
      if (closed) throw new Error("SyncAccessHandle is closed");
      syncHandle.flush();
    },
    truncate: async (byteLength) => {
      if (closed) throw new Error("SyncAccessHandle is closed");
      syncHandle.truncate(byteLength);
    },
    readRange: async (startBytes, endBytes) => {
      if (closed) throw new Error("SyncAccessHandle is closed");
      const length = Math.max(0, endBytes - startBytes);
      if (length === 0) return new Uint8Array(0);
      const out = new Uint8Array(length);
      const readBytes = syncHandle.read(out, { at: startBytes });
      return readBytes === length ? out : out.subarray(0, readBytes);
    },
    size: async () => {
      if (closed) throw new Error("SyncAccessHandle is closed");
      return syncHandle.getSize();
    },
    close: async () => {
      if (closed) return;
      closed = true;
      syncHandle.close();
    },
  };
}

function createWritableFallbackFileHandle(
  fileHandle: FileSystemFileHandle,
): VideoSegmentFileHandle {
  return {
    writeAt: async (offsetBytes, bytes) => {
      const writable = await fileHandle.createWritable({
        keepExistingData: true,
      });
      try {
        await writable.seek(offsetBytes);
        await writable.write(toArrayBuffer(bytes));
        await writable.close();
      } catch (err) {
        await writable.abort().catch(() => undefined);
        throw err;
      }
    },
    flush: async () => undefined,
    truncate: async (byteLength) => {
      const writable = await fileHandle.createWritable({
        keepExistingData: true,
      });
      try {
        await writable.truncate(byteLength);
        await writable.close();
      } catch (err) {
        await writable.abort().catch(() => undefined);
        throw err;
      }
    },
    readRange: async (startBytes, endBytes) => {
      const file = await fileHandle.getFile();
      const slice = file.slice(startBytes, endBytes);
      return new Uint8Array(await slice.arrayBuffer());
    },
    size: async () => (await fileHandle.getFile()).size,
    close: async () => undefined,
  };
}

export function createOpfsVideoStorageBackend(
  options: OpfsVideoStorageOptions,
): VideoSegmentStorageBackend {
  assertSafePart(options.sessionId);
  assertSegmentIndex(options.takeIndex);
  assertSafePart(options.participantId);

  return {
    openSegmentFile: async (segmentIndex) => {
      const root = options.root ?? (await navigator.storage.getDirectory());
      const path = buildVideoSegmentPath(options, segmentIndex);
      const handle = (await opfsFileHandle(
        root,
        path,
        true,
      )) as WritableFileHandleLike;
      if (typeof handle.createSyncAccessHandle === "function") {
        try {
          const sync = await handle.createSyncAccessHandle();
          return createSyncAccessFileHandle(sync);
        } catch {
          // Fall back to createWritable() if sync handle is unavailable here.
        }
      }
      return createWritableFallbackFileHandle(handle);
    },
  };
}

export type CrashableVideoStorage = VideoSegmentStorageBackend & {
  readonly simulateCrashWrite: (
    segmentIndex: number,
    trailingBytes: Uint8Array,
  ) => void;
  readonly inspectRawFile: (segmentIndex: number) => Uint8Array;
};

/**
 * Deterministic in-memory storage backend supporting simulated mid-write
 * crashes so recovery & truncation tests run identically across runs.
 */
export function createCrashableVideoStorage(): CrashableVideoStorage {
  const files = new Map<number, Uint8Array>();

  const ensureFile = (segmentIndex: number): Uint8Array => {
    const idx = assertSegmentIndex(segmentIndex);
    let existing = files.get(idx);
    if (!existing) {
      existing = new Uint8Array(0);
      files.set(idx, existing);
    }
    return existing;
  };

  return {
    openSegmentFile: async (segmentIndex) => {
      const idx = assertSegmentIndex(segmentIndex);
      ensureFile(idx);
      let closed = false;
      return {
        writeAt: async (offsetBytes, bytes) => {
          if (closed) throw new Error("Handle closed");
          if (offsetBytes < 0) {
            throw new RangeError("offsetBytes must be >= 0");
          }
          const current = ensureFile(idx);
          const needed = offsetBytes + bytes.byteLength;
          const target =
            needed <= current.byteLength ? current : new Uint8Array(needed);
          if (target !== current) {
            target.set(current, 0);
            files.set(idx, target);
          }
          target.set(bytes, offsetBytes);
        },
        flush: async () => {
          if (closed) throw new Error("Handle closed");
        },
        truncate: async (byteLength) => {
          if (closed) throw new Error("Handle closed");
          const safeLen = Math.max(0, Math.floor(byteLength));
          const current = ensureFile(idx);
          if (safeLen <= current.byteLength) {
            files.set(idx, current.slice(0, safeLen));
          } else {
            const grown = new Uint8Array(safeLen);
            grown.set(current, 0);
            files.set(idx, grown);
          }
        },
        readRange: async (startBytes, endBytes) => {
          if (closed) throw new Error("Handle closed");
          const current = ensureFile(idx);
          const start = Math.max(0, Math.min(startBytes, current.byteLength));
          const end = Math.max(start, Math.min(endBytes, current.byteLength));
          return current.slice(start, end);
        },
        size: async () => ensureFile(idx).byteLength,
        close: async () => {
          closed = true;
        },
      };
    },
    simulateCrashWrite: (segmentIndex, trailingBytes) => {
      const idx = assertSegmentIndex(segmentIndex);
      const current = ensureFile(idx);
      const next = new Uint8Array(
        current.byteLength + trailingBytes.byteLength,
      );
      next.set(current, 0);
      next.set(trailingBytes, current.byteLength);
      files.set(idx, next);
    },
    inspectRawFile: (segmentIndex) => {
      return ensureFile(segmentIndex).slice();
    },
  };
}

export function createVideoOpfsWriter(
  backend: VideoSegmentStorageBackend,
  claims?: SegmentClaims,
): VideoOpfsWriter {
  const segments = new Map<number, SegmentState>();

  function serialize<T>(state: SegmentState, fn: () => Promise<T>): Promise<T> {
    const run = state.queue.then(fn);
    state.queue = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }

  const requireSegment = (segmentIndex: number): SegmentState => {
    const state = segments.get(assertSegmentIndex(segmentIndex));
    if (!state) {
      throw new Error(`Segment ${String(segmentIndex)} is not open`);
    }
    return state;
  };

  const openEmpty = async (idx: number): Promise<boolean> => {
    const prev = segments.get(idx);
    if (prev) {
      await prev.queue;
      if ((await prev.handle.size()) > 0) return false;
      await prev.handle.close();
      segments.delete(idx);
    }
    const handle = await backend.openSegmentFile(idx);
    if ((await handle.size()) > 0) {
      await handle.close();
      return false;
    }
    segments.set(idx, {
      handle,
      writtenBytes: 0,
      durableBytes: 0,
      queue: Promise.resolve(),
    });
    return true;
  };

  return {
    open: async (segmentIndex) => {
      for (let idx = assertSegmentIndex(segmentIndex); ; idx += 1) {
        if (claims && !(await claims.claim(idx))) continue;
        try {
          if (await openEmpty(idx)) return idx;
        } catch (error) {
          claims?.release(idx);
          throw error;
        }
        claims?.release(idx);
      }
    },
    append: async (segmentIndex, data) => {
      if (!(data instanceof Uint8Array)) {
        throw new TypeError("append data must be a Uint8Array");
      }
      const state = requireSegment(segmentIndex);
      const copy = data.slice();
      await serialize(state, async () => {
        if (copy.byteLength === 0) return;
        await state.handle.writeAt(state.writtenBytes, copy);
        state.writtenBytes += copy.byteLength;
      });
    },
    flush: async (segmentIndex) => {
      const state = requireSegment(segmentIndex);
      await serialize(state, async () => {
        await state.handle.flush();
        state.durableBytes = state.writtenBytes;
      });
    },
    read: async (segmentIndex, startBytes, endBytes) => {
      const state = requireSegment(segmentIndex);
      return serialize(state, async () => {
        const start = Math.max(0, Math.min(startBytes, state.durableBytes));
        const end = Math.max(start, Math.min(endBytes, state.durableBytes));
        if (end <= start) return new Uint8Array(0);
        return state.handle.readRange(start, end);
      });
    },
    durableSizeBytes: (segmentIndex) => {
      return segments.get(assertSegmentIndex(segmentIndex))?.durableBytes ?? 0;
    },
    observedSizeBytes: async (segmentIndex) => {
      const idx = assertSegmentIndex(segmentIndex);
      const openState = segments.get(idx);
      if (openState) {
        return serialize(openState, () => openState.handle.size());
      }
      const handle = await backend.openSegmentFile(idx);
      try {
        return await handle.size();
      } finally {
        await handle.close();
      }
    },
    recoverDurableSegment: async (segmentIndex, durableLenBytes) => {
      const idx = assertSegmentIndex(segmentIndex);
      if (!Number.isSafeInteger(durableLenBytes) || durableLenBytes < 0) {
        throw new RangeError(
          `durableLenBytes must be non-negative (got ${String(durableLenBytes)})`,
        );
      }
      const existing = segments.get(idx);
      const handle = existing?.handle ?? (await backend.openSegmentFile(idx));
      const runRecovery = async (): Promise<VideoSegmentRecoveryReport> => {
        const observedBytes = await handle.size();
        const truncatedToBytes = Math.min(observedBytes, durableLenBytes);
        if (observedBytes > durableLenBytes) {
          await handle.truncate(durableLenBytes);
          await handle.flush();
        }
        if (existing) {
          existing.writtenBytes = truncatedToBytes;
          existing.durableBytes = truncatedToBytes;
        }
        return {
          segmentIndex: idx,
          observedBytes,
          truncatedToBytes,
          discardedTrailingBytes: observedBytes - truncatedToBytes,
        };
      };
      if (existing) {
        return serialize(existing, runRecovery);
      }
      try {
        const report = await runRecovery();
        segments.set(idx, {
          handle,
          writtenBytes: report.truncatedToBytes,
          durableBytes: report.truncatedToBytes,
          queue: Promise.resolve(),
        });
        return report;
      } catch (err) {
        await handle.close().catch(() => undefined);
        throw err;
      }
    },
    closeAll: async () => {
      for (const state of segments.values()) {
        await state.queue;
        await state.handle.close();
      }
      segments.clear();
      claims?.releaseAll();
    },
  };
}
