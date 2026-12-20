import type {
  SealedSegmentDescriptor,
  VideoWriterSink,
} from "./videoKeeperRuntime";
import {
  createOpfsVideoStorageBackend,
  createVideoOpfsWriter,
  type VideoOpfsWriter,
  type VideoSegmentStorageBackend,
} from "./videoOpfsWriter";
import {
  type UploadTaskHandle,
  VideoUploadCancelledError,
  type VideoUploadPacer,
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
) => Promise<void>;

export type VideoRecoveryDescriptor = {
  readonly segmentIndex: number;
  readonly durableLenBytes: number;
};

export type OwnedOpfsWriter = {
  readonly writer: VideoOpfsWriter;
  readonly key: string;
  readonly takeIndex: number;
  readonly inFlightReads: Set<Promise<unknown>>;
};

export type FailedSegmentUpload = {
  readonly segment: SealedSegmentDescriptor;
  readonly writer: VideoWriterSink;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly takeEpoch: number;
  readonly abortSignal: AbortSignal;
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
    open: async (segmentIndex: number) => {
      pending.set(segmentIndex, []);
      flushed.delete(segmentIndex);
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
  const bytes = await writer.read(segmentIndex, 0, durableLenBytes);
  const cryptoSubtle =
    typeof crypto !== "undefined" ? crypto.subtle : undefined;
  if (cryptoSubtle && typeof cryptoSubtle.digest === "function") {
    const hashInput = new Uint8Array(bytes.byteLength);
    hashInput.set(bytes);
    const digest = await cryptoSubtle.digest("SHA-256", hashInput.buffer);
    return Array.from(new Uint8Array(digest), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("");
  }
  return segmentIndex.toString(16).padStart(64, "0");
}

export function retireOwnedVideoWriter(entry: OwnedOpfsWriter | null): void {
  if (!entry) return;
  const reads = Array.from(entry.inFlightReads);
  void Promise.allSettled(reads)
    .then(() => entry.writer.closeAll())
    .catch(() => undefined);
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
  }
  return {
    writer: createVideoOpfsWriter(backend),
    key: writerKey,
    takeIndex,
    inFlightReads: new Set(),
  };
}

export function scheduleSealedSegmentUpload(params: {
  readonly pacer: VideoUploadPacer;
  readonly handler: VideoSegmentUploadHandler;
  readonly segment: SealedSegmentDescriptor;
  readonly writer: VideoWriterSink;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly takeEpoch: number;
  readonly signal: AbortSignal;
  readonly isActiveEpoch: () => boolean;
  readonly activeTasks: Set<UploadTaskHandle<void>>;
  readonly onSuccess: (key: string) => void;
  readonly onFailure: (
    entry: FailedSegmentUpload,
    key: string,
    err: unknown,
  ) => void;
}): void {
  const {
    pacer,
    handler,
    segment,
    writer,
    inFlightReads,
    takeEpoch,
    signal,
    isActiveEpoch,
    activeTasks,
    onSuccess,
    onFailure,
  } = params;
  if (!isActiveEpoch() || signal.aborted) {
    return;
  }
  const key = `${String(takeEpoch)}:${String(segment.segmentIndex)}`;
  const readBytes = async (
    startBytes: number,
    endBytes: number,
  ): Promise<Uint8Array> => {
    if (signal.aborted || !isActiveEpoch()) {
      throw new VideoUploadCancelledError(
        `video-segment-${key}`,
        "video",
        "retired",
      );
    }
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
    id: `video-segment-${String(segment.segmentIndex)}`,
    tag: "video-segment",
    byteLength: segment.durableLenBytes,
    signal,
    run: async () => {
      if (signal.aborted || !isActiveEpoch()) {
        throw new VideoUploadCancelledError(
          `video-segment-${key}`,
          "video",
          "retired",
        );
      }
      await handler(segment, readBytes);
    },
  });
  activeTasks.add(task);
  void task.promise.then(
    () => {
      activeTasks.delete(task);
      if (isActiveEpoch()) onSuccess(key);
    },
    (err: unknown) => {
      activeTasks.delete(task);
      if (err instanceof VideoUploadCancelledError || !isActiveEpoch()) return;
      onFailure(
        {
          segment,
          writer,
          inFlightReads,
          takeEpoch,
          abortSignal: signal,
        },
        key,
        err,
      );
    },
  );
}
