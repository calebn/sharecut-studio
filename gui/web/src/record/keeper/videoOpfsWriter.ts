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
 * - `close()` lets go of the file, so it can be read, hashed and removed; the
 *   next `append()` opens it again.
 * - `recoverDurableSegment()` truncates any unflushed trailing bytes past
 *   `durableLenBytes` so recovered segments have zero corrupt trailing bytes.
 */

import { audioReserveHeld } from "./audioReserve";
import { isFileLocked, opfsFileHandle } from "./opfsPath";
import { keeperDirPrefix } from "./store";
import { isOutOfRoom, SyncWriterUnavailableError } from "./syncWriterProtocol";
import {
  sharedVideoFiles,
  type VideoFiles,
  type VideoSegmentFileHandle,
} from "./videoFiles";
import type { VideoWriterSink } from "./videoKeeperRuntime";
import type { SegmentClaims } from "./videoSegmentClaims";

export type VideoSegmentStorageBackend = {
  readonly openSegmentFile: (
    segmentIndex: number,
  ) => Promise<VideoSegmentFileHandle>;
  /** The file as it is on disk, for a segment that nothing has open. */
  readonly segmentFile: (segmentIndex: number) => Promise<Blob>;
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
  readonly index: number;
  handle: VideoSegmentFileHandle | null;
  writtenBytes: number;
  durableBytes: number;
  /** What was written since the last flush, kept until a flush has it on disk. */
  unflushed: { readonly at: number; readonly bytes: Uint8Array }[];
  queue: Promise<void>;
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

function createWritableFallbackFileHandle(
  fileHandle: FileSystemFileHandle,
): VideoSegmentFileHandle {
  return {
    writeAt: async (offsetBytes, bytes) => {
      if (!(await audioReserveHeld())) {
        throw new DOMException("Audio has the room now", "QuotaExceededError");
      }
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
  files: VideoFiles = sharedVideoFiles(),
): VideoSegmentStorageBackend {
  const dir = keeperDirPrefix(
    options.sessionId,
    options.takeIndex,
    options.participantId,
  );
  const pathOf = (segmentIndex: number) =>
    `${dir}/video-${String(assertSegmentIndex(segmentIndex))}.mp4`;
  const onPage = async (segmentIndex: number, create: boolean) =>
    opfsFileHandle(
      options.root ?? (await navigator.storage.getDirectory()),
      pathOf(segmentIndex),
      create,
    );

  return {
    openSegmentFile: async (segmentIndex) => {
      try {
        return await files.open(pathOf(segmentIndex));
      } catch (error) {
        if (!(error instanceof SyncWriterUnavailableError)) throw error;
        const file = await onPage(segmentIndex, true);
        if (typeof file.createWritable !== "function") throw error;
        return createWritableFallbackFileHandle(file);
      }
    },
    segmentFile: async (segmentIndex) =>
      (await onPage(segmentIndex, false)).getFile(),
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
    segmentFile: async (segmentIndex) =>
      new Blob([toArrayBuffer(ensureFile(segmentIndex))]),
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

const ignore = () => undefined;

/** As many segments as the host takes from one person in a session. */
const SEGMENT_NUMBERS_TRIED = 512;
/** Each file that is held costs a worker and a wait: a device that answers so for all of them is broken. */
const SEGMENT_SEARCH_MS = 10_000;

export function createVideoOpfsWriter(
  backend: VideoSegmentStorageBackend,
  claims?: SegmentClaims,
  digest: VideoFiles["digest"] = sharedVideoFiles().digest,
  /**
   * Frees some room on the device and says whether it did. Asked when a write
   * found none, which is then done again.
   */
  makeRoom: () => Promise<boolean> = async () => false,
): VideoOpfsWriter {
  const segments = new Map<number, SegmentState>();

  function serialize<T>(state: SegmentState, fn: () => Promise<T>): Promise<T> {
    const run = state.queue.then(fn);
    state.queue = run.then(ignore, ignore);
    return run;
  }

  const requireSegment = (segmentIndex: number): SegmentState => {
    const state = segments.get(assertSegmentIndex(segmentIndex));
    if (!state) {
      throw new Error(`Segment ${String(segmentIndex)} is not open`);
    }
    return state;
  };

  const newState = (
    index: number,
    handle: VideoSegmentFileHandle | null,
  ): SegmentState => ({
    index,
    handle,
    writtenBytes: 0,
    durableBytes: 0,
    unflushed: [],
    queue: Promise.resolve(),
  });

  const letGo = async (state: SegmentState): Promise<void> => {
    const { handle } = state;
    state.handle = null;
    await handle?.close().catch(ignore);
  };

  const fileOf = async (
    state: SegmentState,
    atLeast = state.writtenBytes,
  ): Promise<VideoSegmentFileHandle> => {
    if (state.handle) return state.handle;
    const handle = await backend.openSegmentFile(state.index);
    state.handle = handle;
    if ((await handle.size()) < atLeast) {
      await letGo(state);
      throw new Error("The video file is shorter than what was written to it");
    }
    return handle;
  };

  /** Makes room for as long as `step` finds none and there is some to make. */
  const withRoom = async (
    step: () => Promise<void>,
    again: () => Promise<void> = step,
  ): Promise<void> => {
    try {
      await step();
    } catch (error) {
      let failed = error;
      while (isOutOfRoom(failed) && (await makeRoom())) {
        try {
          await again();
          return;
        } catch (next) {
          failed = next;
        }
      }
      throw failed;
    }
  };

  /** A step that fails is done once more on the file opened anew. */
  const onFile = (
    state: SegmentState,
    step: (handle: VideoSegmentFileHandle) => Promise<void>,
  ): Promise<void> =>
    withRoom(
      async () => {
        try {
          await step(await fileOf(state));
        } catch (first) {
          await letGo(state);
          try {
            await step(await fileOf(state));
          } catch (second) {
            // A file that a full disk left short is still a want of room.
            throw isOutOfRoom(first) ? first : second;
          }
        }
      },
      async () => {
        await letGo(state);
        // A flush that failed may have lost what it did not put on disk.
        const handle = await fileOf(state, state.durableBytes);
        for (const { at, bytes } of state.unflushed) {
          await handle.writeAt(at, bytes);
        }
        await step(handle);
      },
    );

  const openEmpty = async (idx: number): Promise<boolean> => {
    const prev = segments.get(idx);
    if (prev) {
      await prev.queue;
      if (prev.writtenBytes > 0) return false;
      await letGo(prev);
      segments.delete(idx);
    }
    let handle: VideoSegmentFileHandle;
    try {
      handle = await backend.openSegmentFile(idx);
    } catch (error) {
      if (isFileLocked(error)) return false;
      throw error;
    }
    if ((await handle.size()) > 0) {
      await handle.close();
      return false;
    }
    segments.set(idx, newState(idx, handle));
    return true;
  };

  const recoverDurableSegment: VideoOpfsWriter["recoverDurableSegment"] =
    async (segmentIndex, durableLenBytes) => {
      const idx = assertSegmentIndex(segmentIndex);
      if (!Number.isSafeInteger(durableLenBytes) || durableLenBytes < 0) {
        throw new RangeError(
          `durableLenBytes must be non-negative (got ${String(durableLenBytes)})`,
        );
      }
      const state = segments.get(idx) ?? newState(idx, null);
      return serialize(state, async () => {
        try {
          const handle = await fileOf(state);
          const observedBytes = await handle.size();
          const truncatedToBytes = Math.min(observedBytes, durableLenBytes);
          if (observedBytes > durableLenBytes) {
            await handle.truncate(durableLenBytes);
            await handle.flush();
          }
          state.writtenBytes = truncatedToBytes;
          state.durableBytes = truncatedToBytes;
          state.unflushed = [];
          segments.set(idx, state);
          return {
            segmentIndex: idx,
            observedBytes,
            truncatedToBytes,
            discardedTrailingBytes: observedBytes - truncatedToBytes,
          };
        } finally {
          await letGo(state);
        }
      });
    };

  return {
    open: async (segmentIndex) => {
      const first = assertSegmentIndex(segmentIndex);
      const until = performance.now() + SEGMENT_SEARCH_MS;
      for (
        let idx = first;
        idx < first + SEGMENT_NUMBERS_TRIED && performance.now() < until;
        idx += 1
      ) {
        if (claims && !(await claims.claim(idx))) continue;
        try {
          let empty = false;
          await withRoom(async () => {
            empty = await openEmpty(idx);
          });
          if (empty) return idx;
        } catch (error) {
          claims?.release(idx);
          throw error;
        }
        claims?.release(idx);
      }
      throw new Error("No free number for a video segment");
    },
    append: async (segmentIndex, data) => {
      if (!(data instanceof Uint8Array)) {
        throw new TypeError("append data must be a Uint8Array");
      }
      const state = requireSegment(segmentIndex);
      const copy = data.slice();
      await serialize(state, async () => {
        if (copy.byteLength === 0) return;
        await onFile(state, (handle) =>
          handle.writeAt(state.writtenBytes, copy),
        );
        state.unflushed.push({ at: state.writtenBytes, bytes: copy });
        state.writtenBytes += copy.byteLength;
      });
    },
    flush: async (segmentIndex) => {
      const state = requireSegment(segmentIndex);
      await serialize(state, async () => {
        await onFile(state, (handle) => handle.flush());
        state.durableBytes = state.writtenBytes;
        state.unflushed = [];
      });
    },
    read: async (segmentIndex, startBytes, endBytes) => {
      const state = requireSegment(segmentIndex);
      return serialize(state, async () => {
        const start = Math.max(0, Math.min(startBytes, state.durableBytes));
        const end = Math.max(start, Math.min(endBytes, state.durableBytes));
        if (end <= start) return new Uint8Array(0);
        if (state.handle) return state.handle.readRange(start, end);
        const file = await backend.segmentFile(state.index);
        return new Uint8Array(await file.slice(start, end).arrayBuffer());
      });
    },
    close: async (segmentIndex) => {
      const state = requireSegment(segmentIndex);
      await serialize(state, async () => {
        const { handle } = state;
        if (handle && (await handle.size()) > state.writtenBytes) {
          // What a failed write left behind.
          await handle.truncate(state.writtenBytes);
        }
      }).catch(ignore);
      await serialize(state, () => letGo(state));
    },
    digest: async (segmentIndex, durableLenBytes) => {
      const state = requireSegment(segmentIndex);
      return serialize(state, async () => {
        await letGo(state);
        const file = await backend.segmentFile(state.index);
        if (
          durableLenBytes > state.durableBytes ||
          file.size < durableLenBytes
        ) {
          throw new Error("The video file is shorter than its segment");
        }
        return digest(file.slice(0, durableLenBytes));
      });
    },
    durableSizeBytes: (segmentIndex) => {
      return segments.get(assertSegmentIndex(segmentIndex))?.durableBytes ?? 0;
    },
    observedSizeBytes: async (segmentIndex) => {
      const idx = assertSegmentIndex(segmentIndex);
      const state = segments.get(idx) ?? newState(idx, null);
      return serialize(state, async () =>
        state.handle
          ? state.handle.size()
          : (await backend.segmentFile(idx)).size,
      );
    },
    recoverDurableSegment,
    truncate: async (segmentIndex, bytes) => {
      await recoverDurableSegment(segmentIndex, bytes);
    },
    closeAll: async () => {
      for (const state of segments.values()) {
        await serialize(state, () => letGo(state));
      }
      segments.clear();
      claims?.releaseAll();
    },
  };
}
