import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { KEEPER_OPFS_ROOT, opfsDirHandle } from "./opfsPath";
import type {
  OpenedSegment,
  SealedSegmentDescriptor,
  VideoWriterSink,
} from "./videoKeeperRuntime";
import {
  createOpfsVideoStorageBackend,
  createVideoOpfsWriter,
  type VideoOpfsWriter,
  type VideoSegmentStorageBackend,
} from "./videoOpfsWriter";
import { createSegmentRecorder } from "./videoSegmentRecord";
import {
  planMultipartUploadParts,
  type UploadTaskHandle,
  VIDEO_UPLOAD_PART_BYTES,
  VideoUploadCancelledError,
  type VideoUploadPacer,
  type VideoUploadPartSlice,
} from "./videoUploadPacer";

export type VideoKeeperStorageMode = "opfs" | "memory" | "custom";

export type VideoSegmentUploadStats = {
  readonly uploadedCount: number;
  readonly failedCount: number;
  readonly lastUploadError: string | null;
};

export type VideoSegmentUploadHandler = (
  segment: SealedSegmentDescriptor,
  readBytes: (startBytes: number, endBytes: number) => Promise<Uint8Array>,
  part: VideoUploadPartSlice,
  signal: AbortSignal,
) => Promise<void>;

export type VideoRecoveryDescriptor = {
  readonly segmentIndex: number;
  readonly durableLenBytes: number;
};

export type SegmentRecordStore = {
  readonly openDir: () => Promise<FileSystemDirectoryHandle>;
  readonly lockName: (segmentIndex: number) => string;
};

export type OwnedOpfsWriter = {
  readonly writer: VideoOpfsWriter;
  readonly key: string;
  readonly takeIndex: number;
  readonly inFlightReads: Set<Promise<unknown>>;
  readonly records: SegmentRecordStore | null;
};

export type SegmentUploadJob = {
  readonly key: string;
  readonly segment: SealedSegmentDescriptor;
  readonly writer: VideoWriterSink;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly abortSignal: AbortSignal;
  readonly parts: readonly VideoUploadPartSlice[];
  readonly release: () => void;
  nextPart: number;
};

export const EMPTY_UPLOAD_STATS: VideoSegmentUploadStats = {
  uploadedCount: 0,
  failedCount: 0,
  lastUploadError: null,
};

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export function resolveValidStoragePart(
  value: string | undefined,
): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (
    !trimmed ||
    trimmed.includes("/") ||
    trimmed.includes("\\") ||
    trimmed === ".." ||
    trimmed === "."
  ) {
    return null;
  }
  return trimmed;
}

export function hasBrowserOpfsDirectory(): boolean {
  return (
    typeof navigator !== "undefined" &&
    typeof navigator.storage?.getDirectory === "function"
  );
}

export function createMemoryWriterSink(): VideoWriterSink {
  const pending = new Map<number, Uint8Array[]>();
  const flushed = new Map<number, Uint8Array>();

  return {
    durable: false,
    open: async (segmentIndex: number) => {
      let index = segmentIndex;
      while (pending.get(index)?.length) index += 1;
      pending.set(index, []);
      return index;
    },
    append: (segmentIndex: number, data: Uint8Array) => {
      const list = pending.get(segmentIndex) ?? [];
      list.push(new Uint8Array(data));
      pending.set(segmentIndex, list);
    },
    flush: async (segmentIndex: number) => {
      const parts = pending.get(segmentIndex) ?? [];
      const total = parts.reduce((sum, part) => sum + part.byteLength, 0);
      const merged = new Uint8Array(total);
      let offset = 0;
      for (const part of parts) {
        merged.set(part, offset);
        offset += part.byteLength;
      }
      flushed.set(segmentIndex, merged);
    },
    read: async (
      segmentIndex: number,
      startBytes: number,
      endBytes: number,
    ) => {
      const data = flushed.get(segmentIndex) ?? new Uint8Array(0);
      return data.slice(startBytes, endBytes);
    },
  };
}

export async function computeFallbackDigest(
  writer: VideoWriterSink,
  segmentIndex: number,
  durableLenBytes: number,
): Promise<string> {
  const hash = sha256.create();
  for (let start = 0; start < durableLenBytes; ) {
    const end = Math.min(durableLenBytes, start + VIDEO_UPLOAD_PART_BYTES);
    const bytes = await writer.read(segmentIndex, start, end);
    if (bytes.byteLength !== end - start) {
      throw new Error("Writer returned a short read while hashing video");
    }
    hash.update(bytes);
    start = end;
  }
  return bytesToHex(hash.digest());
}

export function retireOwnedVideoWriter(entry: OwnedOpfsWriter | null): void {
  if (!entry) return;
  const drainThenClose = async () => {
    while (entry.inFlightReads.size > 0) {
      await Promise.allSettled(Array.from(entry.inFlightReads));
    }
    await entry.writer.closeAll();
  };
  void drainThenClose().catch(() => undefined);
}

export async function openOwnedOpfsWriterEntry(params: {
  readonly writerKey: string;
  readonly storageBackend?: VideoSegmentStorageBackend;
  readonly validSessionId: string | null;
  readonly validParticipantId: string | null;
  readonly validTakeIndex: boolean;
  readonly takeIndex: number;
  readonly opfsRoot?: FileSystemDirectoryHandle;
  readonly onOpfsDenied: () => void;
}): Promise<OwnedOpfsWriter | null> {
  const {
    writerKey,
    storageBackend,
    validSessionId,
    validParticipantId,
    validTakeIndex,
    takeIndex,
    opfsRoot,
    onOpfsDenied,
  } = params;
  let backend: VideoSegmentStorageBackend;
  let records: SegmentRecordStore | null = null;
  if (storageBackend !== undefined) {
    backend = storageBackend;
  } else {
    if (!validSessionId || !validParticipantId || !validTakeIndex) {
      return null;
    }
    let resolvedRoot = opfsRoot;
    if (!resolvedRoot) {
      if (!hasBrowserOpfsDirectory()) return null;
      resolvedRoot = await navigator.storage
        .getDirectory()
        .catch(() => undefined);
      if (!resolvedRoot) {
        onOpfsDenied();
        return null;
      }
    }
    backend = createOpfsVideoStorageBackend({
      sessionId: validSessionId,
      takeIndex,
      participantId: validParticipantId,
      root: resolvedRoot,
    });
    const root = resolvedRoot;
    records = {
      openDir: () =>
        opfsDirHandle(
          root,
          [
            KEEPER_OPFS_ROOT,
            validSessionId,
            String(takeIndex),
            validParticipantId,
          ],
          true,
        ),
      lockName: (segmentIndex) =>
        `sharecut-video:${validSessionId}:${String(takeIndex)}:${validParticipantId}:${String(segmentIndex)}`,
    };
  }
  return {
    writer: createVideoOpfsWriter(backend),
    key: writerKey,
    takeIndex,
    inFlightReads: new Set(),
    records,
  };
}

function holdLock(name: string) {
  let release: () => void = () => undefined;
  const done = new Promise<void>((resolve) => {
    release = resolve;
  });
  const granted = new Promise<void>((grant) => {
    const locks = typeof navigator === "undefined" ? null : navigator.locks;
    if (!locks) {
      grant();
      return;
    }
    void locks
      .request(name, () => {
        grant();
        return done;
      })
      .catch(() => grant());
  });
  return { granted, release };
}

export function createSegmentRecordKeeper(
  store: SegmentRecordStore,
  takeIndex: number,
) {
  let recorder: ReturnType<typeof createSegmentRecorder> | null = null;
  const unsealed = new Map<
    number,
    { readonly written: Promise<void>; readonly release: () => void }
  >();
  const ensureRecorder = () => {
    recorder ??= createSegmentRecorder(store.openDir());
    return recorder;
  };
  return {
    opened: ({ segmentIndex, startSec, rung }: OpenedSegment): void => {
      const lock = holdLock(store.lockName(segmentIndex));
      const written = lock.granted.then(() =>
        ensureRecorder().opened({
          v: 1,
          take: takeIndex,
          segment: segmentIndex,
          rung,
          startSec,
        }),
      );
      unsealed.set(segmentIndex, { written, release: lock.release });
    },
    sealed: (segment: SealedSegmentDescriptor): void => {
      const open = unsealed.get(segment.segmentIndex);
      unsealed.delete(segment.segmentIndex);
      const lock = open ? null : holdLock(store.lockName(segment.segmentIndex));
      void (open?.written ?? lock?.granted ?? Promise.resolve())
        .then(() =>
          ensureRecorder().sealed(
            {
              v: 1,
              take: takeIndex,
              segment: segment.segmentIndex,
              rung: segment.rung,
              startSec: segment.segmentStartedSec,
            },
            {
              bytes: segment.durableLenBytes,
              durationSec: segment.durationSec,
              sha256: segment.sha256,
            },
          ),
        )
        .then(() => (open ?? lock)?.release());
    },
    close: (): void => {
      for (const lock of unsealed.values()) {
        void lock.written.then(lock.release);
      }
      unsealed.clear();
    },
  };
}

export function createSegmentUploadJob(params: {
  readonly segment: SealedSegmentDescriptor;
  readonly writer: VideoWriterSink;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly signal: AbortSignal;
}): SegmentUploadJob {
  const { segment, writer, inFlightReads, signal } = params;
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
    signal.addEventListener("abort", () => resolve(), { once: true });
  });
  inFlightReads?.add(held);
  void held.then(() => inFlightReads?.delete(held));
  return {
    key: `${String(segment.takeIndex)}:${String(segment.segmentIndex)}`,
    segment,
    writer,
    inFlightReads,
    abortSignal: signal,
    parts: planMultipartUploadParts(segment.durableLenBytes),
    release,
    nextPart: 0,
  };
}

export function scheduleSegmentUploadPart(params: {
  readonly job: SegmentUploadJob;
  readonly pacer: VideoUploadPacer;
  readonly handler: VideoSegmentUploadHandler;
  readonly isActive: () => boolean;
  readonly activeTasks: Set<UploadTaskHandle<void>>;
  readonly onSuccess: (key: string) => void;
  readonly onFailure: (job: SegmentUploadJob, err: unknown) => void;
}): void {
  const { job, pacer, handler, isActive, activeTasks, onSuccess, onFailure } =
    params;
  const { key, segment, writer, inFlightReads, abortSignal } = job;
  const part = job.parts[job.nextPart];
  if (!part || !isActive() || abortSignal.aborted) {
    return;
  }
  const taskId = `video-segment-${key}-part-${String(part.partNumber)}`;
  const assertLive = () => {
    if (abortSignal.aborted || !isActive()) {
      throw new VideoUploadCancelledError(taskId, "video", "retired");
    }
  };
  const readBytes = async (
    startBytes: number,
    endBytes: number,
  ): Promise<Uint8Array> => {
    assertLive();
    const start = Math.max(0, Math.min(startBytes, segment.durableLenBytes));
    const end = Math.max(start, Math.min(endBytes, segment.durableLenBytes));
    if (end <= start) return new Uint8Array(0);
    const readPromise = writer.read(segment.segmentIndex, start, end);
    inFlightReads?.add(readPromise);
    try {
      return await readPromise;
    } finally {
      inFlightReads?.delete(readPromise);
    }
  };
  const task = pacer.enqueue({
    lane: "video",
    id: taskId,
    tag: "video-segment",
    byteLength: part.byteLength,
    signal: abortSignal,
    run: async (signal) => {
      assertLive();
      await handler(segment, readBytes, part, signal);
    },
  });
  activeTasks.add(task);
  void task.promise.then(
    () => {
      activeTasks.delete(task);
      if (!isActive()) return;
      job.nextPart += 1;
      if (job.nextPart < job.parts.length) {
        scheduleSegmentUploadPart(params);
        return;
      }
      job.release();
      onSuccess(key);
    },
    (err: unknown) => {
      activeTasks.delete(task);
      if (err instanceof VideoUploadCancelledError || !isActive()) {
        job.release();
        return;
      }
      onFailure(job, err);
    },
  );
}
