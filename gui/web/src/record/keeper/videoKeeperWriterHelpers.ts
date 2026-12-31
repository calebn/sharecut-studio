import {
  type SegmentStepOutcome,
  type SegmentUpload,
  type UploadSegmentState,
  type UploadSource,
  VIDEO_STEP_RETRY,
  type VideoSegmentUploadHandler,
  VideoUploadFaultError,
} from "../upload/videoSegmentUpload";
import { opfsDirHandle } from "./opfsPath";
import { keeperDirPrefix } from "./store";
import { sharedVideoFiles } from "./videoFiles";
import type {
  DurableSegmentProgress,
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
import { createSegmentClaims, type SegmentClaims } from "./videoSegmentClaims";
import {
  type ReclaimOutcome,
  reclaimVideoSegment,
} from "./videoSegmentReclaim";
import {
  createSegmentRecorder,
  readVideoSegmentRecord,
  type SegmentFacts,
  type SegmentIdentity,
} from "./videoSegmentRecord";
import {
  type UploadTaskHandle,
  VideoUploadCancelledError,
  type VideoUploadPacer,
} from "./videoUploadPacer";

export type { VideoSegmentUploadHandler };

export type VideoKeeperStorageMode = "opfs" | "memory" | "custom";

export type VideoRecoveryDescriptor = {
  readonly segmentIndex: number;
  readonly durableLenBytes: number;
};

export type SegmentRecordStore = {
  readonly path: string;
  readonly openDir: () => Promise<FileSystemDirectoryHandle>;
  readonly lockName: (segmentIndex: number) => string;
  readonly claims?: Pick<SegmentClaims, "take">;
};

export type OwnedOpfsWriter = {
  readonly writer: VideoOpfsWriter;
  readonly key: string;
  readonly takeIndex: number;
  readonly inFlightReads: Set<Promise<unknown>>;
  readonly records: SegmentRecordStore | null;
};

export type SegmentOutcomeRecord = {
  sent(): Promise<void>;
  unplaced(unplaced: boolean): Promise<void>;
  stopped(code: string): Promise<void>;
  sealed(): Promise<void>;
  reopen(signal: AbortSignal): Promise<UploadSource | null>;
  reclaim(deps: {
    readonly confirm: () => Promise<boolean>;
    readonly mayRun: () => boolean;
    readonly signal: AbortSignal;
    readonly freeing?: boolean;
  }): Promise<ReclaimOutcome>;
};

export type SegmentStep = "more" | "wait" | VideoUploadFaultError;

export type SegmentUploadJob = {
  readonly key: string;
  readonly upload: SegmentUpload;
  record: SegmentOutcomeRecord | null;
  readonly abortSignal: AbortSignal;
  byteLength: number;
  readonly release: () => void;
  seq?: number;
  steps: number;
  stopped: boolean;
  active: boolean;
  waiting: boolean;
  wakeRequested: boolean;
  currentTask: UploadTaskHandle<void> | null;
};

export type OpenSegmentSourceController = {
  readonly source: UploadSource;
  readonly updateOpened: (segment: OpenedSegment) => void;
  readonly updateDurable: (progress: DurableSegmentProgress) => void;
  readonly seal: (segment: SealedSegmentDescriptor) => void;
  readonly durableBytes: () => number;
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

export async function openOpfsRoot(
  given?: FileSystemDirectoryHandle,
): Promise<FileSystemDirectoryHandle | null> {
  if (given) return given;
  if (!hasBrowserOpfsDirectory()) return null;
  return navigator.storage.getDirectory().catch((error: unknown) => {
    if (error instanceof DOMException && error.name === "SecurityError") {
      return null;
    }
    throw error;
  });
}

export function createMemoryWriterSink(): VideoWriterSink {
  const chunks = new Map<number, Uint8Array[]>();
  const durableLengths = new Map<number, number>();

  return {
    durable: false,
    open: async (segmentIndex: number) => {
      let index = segmentIndex;
      while (chunks.get(index)?.length) index += 1;
      chunks.set(index, []);
      return index;
    },
    append: (segmentIndex: number, data: Uint8Array) => {
      const list = chunks.get(segmentIndex) ?? [];
      list.push(new Uint8Array(data));
      chunks.set(segmentIndex, list);
    },
    flush: async (segmentIndex: number) => {
      const parts = chunks.get(segmentIndex) ?? [];
      const total = parts.reduce((sum, part) => sum + part.byteLength, 0);
      durableLengths.set(segmentIndex, total);
    },
    read: async (
      segmentIndex: number,
      startBytes: number,
      endBytes: number,
    ) => {
      const length = durableLengths.get(segmentIndex) ?? 0;
      const clamp = (at: number) =>
        at < 0 ? Math.max(length + at, 0) : Math.min(at, length);
      const start = clamp(startBytes);
      const end = Math.max(start, clamp(endBytes));
      const data = new Uint8Array(end - start);
      let offset = 0;
      for (const part of chunks.get(segmentIndex) ?? []) {
        if (offset >= end) break;
        const next = offset + part.byteLength;
        if (next > start) {
          data.set(
            part.subarray(Math.max(start - offset, 0), end - offset),
            Math.max(offset - start, 0),
          );
        }
        offset = next;
      }
      return data;
    },
  };
}

export async function computeFallbackDigest(
  writer: VideoWriterSink,
  segmentIndex: number,
  durableLenBytes: number,
): Promise<string> {
  return sharedVideoFiles().digest({
    size: durableLenBytes,
    slice: async (start, end) => {
      const upTo = Math.min(durableLenBytes, end);
      const bytes = await writer.read(segmentIndex, start, upTo);
      if (bytes.byteLength !== upTo - start) {
        throw new Error("Writer returned a short read while hashing video");
      }
      return new Blob([bytes as Uint8Array<ArrayBuffer>]);
    },
  });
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
  readonly makeRoom?: () => Promise<boolean>;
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
    makeRoom,
  } = params;
  let backend: VideoSegmentStorageBackend;
  let records: SegmentRecordStore | null = null;
  let claims: SegmentClaims | undefined;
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
    const path = keeperDirPrefix(validSessionId, takeIndex, validParticipantId);
    const store = {
      path,
      openDir: () => opfsDirHandle(root, path.split("/"), true),
      lockName: (segmentIndex: number) =>
        videoSegmentLockName(
          validSessionId,
          takeIndex,
          validParticipantId,
          segmentIndex,
        ),
    };
    claims = createSegmentClaims(store);
    records = { ...store, claims };
  }
  return {
    writer: createVideoOpfsWriter(backend, claims, undefined, makeRoom),
    key: writerKey,
    takeIndex,
    inFlightReads: new Set(),
    records,
  };
}

export function videoSegmentLockName(
  sessionId: string,
  takeIndex: number,
  participantId: string,
  segmentIndex: number,
): string {
  return `sharecut-video:${sessionId}:${String(takeIndex)}:${participantId}:${String(segmentIndex)}`;
}

export function videoSegmentFileName(segment: number): string {
  return `video-${String(segment)}.mp4`;
}

export async function openSegmentFileSource(
  openDir: SegmentRecordStore["openDir"],
  segment: SegmentIdentity & SegmentFacts,
  signal: AbortSignal,
): Promise<UploadSource | null> {
  const fileNow = async () => {
    const dir = await openDir();
    const handle = await dir.getFileHandle(
      videoSegmentFileName(segment.segment),
    );
    return handle.getFile();
  };
  const size = await fileNow().then(
    (file) => file.size,
    () => 0,
  );
  if (size < segment.bytes) return null;
  return {
    segment,
    durable: true,
    read: async (start, end) => {
      if (signal.aborted) {
        throw new VideoUploadCancelledError(
          `video-segment-${String(segment.take)}:${String(segment.segment)}`,
          "video",
          "retired",
        );
      }
      const file = await fileNow();
      const slice = file.slice(start, Math.min(end, segment.bytes));
      return new Uint8Array(await slice.arrayBuffer());
    },
  };
}

export function createSegmentOutcomeRecord(params: {
  readonly recorder: () => ReturnType<typeof createSegmentRecorder>;
  readonly openDir: SegmentRecordStore["openDir"];
  readonly lockName: string;
  readonly identity: SegmentIdentity;
  readonly facts: SegmentFacts;
  readonly written?: Promise<void>;
}): SegmentOutcomeRecord {
  const { recorder, openDir, lockName, identity, facts } = params;
  const written = params.written ?? Promise.resolve();
  return {
    sent: () => written.then(() => recorder().sent(identity, facts)),
    unplaced: (unplaced) =>
      written.then(() => recorder().sent(identity, facts, unplaced)),
    stopped: (code) =>
      written.then(() => recorder().stopped(identity, facts, code)),
    sealed: () => written.then(() => recorder().sealed(identity, facts)),
    reopen: (signal) =>
      openSegmentFileSource(openDir, { ...identity, ...facts }, signal),
    reclaim: (deps) =>
      written.then(() =>
        reclaimVideoSegment({
          ...deps,
          openDir,
          lockName,
          locks: navigator.locks ?? null,
          identity,
          facts,
          recorder: recorder(),
        }),
      ),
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
    recorder ??= createSegmentRecorder({
      path: store.path,
      dir: store.openDir(),
    });
    return recorder;
  };
  const lockSegment = (segmentIndex: number) => {
    const release = store.claims?.take(segmentIndex);
    return release
      ? { granted: Promise.resolve(), release }
      : holdLock(store.lockName(segmentIndex));
  };
  const isOpen = async (segmentIndex: number): Promise<boolean> => {
    const dir = await store.openDir();
    const stored = await readVideoSegmentRecord(dir, segmentIndex);
    return stored.kind !== "record" || stored.record.state === "open";
  };
  /** While the segment's lock was free, resume may have sealed and even sent it. */
  const sealUnlocked = async (
    segmentIndex: number,
    seal: () => Promise<void>,
  ): Promise<void> => {
    const { granted, release } = lockSegment(segmentIndex);
    await granted;
    if (await isOpen(segmentIndex).catch(() => true)) await seal();
    release();
  };
  return {
    opened: ({
      segmentIndex,
      startSec,
      clockSec,
      atSec,
      rung,
    }: OpenedSegment): void => {
      const before = unsealed.get(segmentIndex);
      const lock = before
        ? { granted: before.written, release: before.release }
        : lockSegment(segmentIndex);
      const written = lock.granted.then(() =>
        ensureRecorder().opened({
          v: 1,
          take: takeIndex,
          segment: segmentIndex,
          rung,
          startSec,
          clockSec,
          atSec,
        }),
      );
      unsealed.set(segmentIndex, { written, release: lock.release });
    },
    sealed: (segment: SealedSegmentDescriptor): SegmentOutcomeRecord => {
      const { segmentIndex } = segment;
      const open = unsealed.get(segmentIndex);
      unsealed.delete(segmentIndex);
      const identity = {
        v: 1,
        take: takeIndex,
        segment: segmentIndex,
        rung: segment.rung,
        startSec: segment.segmentStartedSec,
      } as const;
      const facts = {
        bytes: segment.durableLenBytes,
        durationSec: segment.durationSec,
        sha256: segment.sha256,
      };
      const seal = () => ensureRecorder().sealed(identity, facts);
      const written = open
        ? open.written.then(seal).then(open.release)
        : sealUnlocked(segmentIndex, seal);
      return createSegmentOutcomeRecord({
        recorder: ensureRecorder,
        openDir: store.openDir,
        lockName: store.lockName(segmentIndex),
        identity,
        facts,
        written,
      });
    },
    close: (): void => {
      for (const lock of unsealed.values()) {
        void lock.written.then(lock.release);
      }
      unsealed.clear();
    },
  };
}

export function createOpenSegmentSource(params: {
  readonly takeIndex: number;
  readonly opened: OpenedSegment;
  readonly writer: VideoWriterSink;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly signal: AbortSignal;
}): OpenSegmentSourceController {
  const { takeIndex, writer, inFlightReads, signal } = params;
  const { segmentIndex } = params.opened;
  let open = true;
  let rung = params.opened.rung;
  let startSec = params.opened.startSec;
  let durableBytes = 0;
  let durableDurationSec = 0;
  let finalBytes = 0;
  let finalDurationSec = 0;
  let finalSha256 = "";

  const availableBytes = (): number => (open ? durableBytes : finalBytes);

  const read = async (
    startBytes: number,
    endBytes: number,
  ): Promise<Uint8Array> => {
    if (signal.aborted) {
      throw new VideoUploadCancelledError(
        `video-segment-${String(takeIndex)}:${String(segmentIndex)}`,
        "video",
        "retired",
      );
    }
    const available = availableBytes();
    const start = Math.max(0, Math.min(startBytes, available));
    const end = Math.max(start, Math.min(endBytes, available));
    if (end <= start) return new Uint8Array(0);
    const readPromise = writer.read(segmentIndex, start, end);
    inFlightReads?.add(readPromise);
    try {
      return await readPromise;
    } finally {
      inFlightReads?.delete(readPromise);
    }
  };

  const progress = (): UploadSegmentState =>
    open
      ? {
          open: true,
          durableBytes,
          durableDurationSec,
          startSec,
          rung,
        }
      : {
          open: false,
          bytes: finalBytes,
          durationSec: finalDurationSec,
          sha256: finalSha256,
          startSec,
          rung,
        };

  const segment: SegmentIdentity & SegmentFacts = {
    v: 1,
    take: takeIndex,
    segment: segmentIndex,
    get rung() {
      return rung;
    },
    get startSec() {
      return startSec;
    },
    get bytes() {
      return open ? durableBytes : finalBytes;
    },
    get durationSec() {
      return open ? durableDurationSec : finalDurationSec;
    },
    get sha256() {
      return finalSha256;
    },
  };

  return {
    source: {
      segment,
      read,
      durable: writer.durable !== false,
      progress,
    },
    updateOpened(next) {
      if (!open) return;
      startSec = next.startSec;
      rung = next.rung;
    },
    updateDurable(next) {
      if (!open) return;
      startSec = next.segmentStartedSec;
      rung = next.rung;
      durableBytes = next.durableLenBytes;
      durableDurationSec = next.durableDurationSec;
    },
    seal(next) {
      open = false;
      rung = next.rung;
      startSec = next.segmentStartedSec;
      finalBytes = next.durableLenBytes;
      finalDurationSec = next.durationSec;
      finalSha256 = next.sha256;
    },
    durableBytes: () => durableBytes,
  };
}

export function createSegmentSource(params: {
  readonly segment: SealedSegmentDescriptor;
  readonly writer: VideoWriterSink;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly signal: AbortSignal;
}): UploadSource {
  const { segment, writer, inFlightReads, signal } = params;
  const read = async (
    startBytes: number,
    endBytes: number,
  ): Promise<Uint8Array> => {
    if (signal.aborted) {
      throw new VideoUploadCancelledError(
        `video-segment-${String(segment.takeIndex)}:${String(segment.segmentIndex)}`,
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
  return {
    segment: {
      v: 1,
      take: segment.takeIndex,
      segment: segment.segmentIndex,
      rung: segment.rung,
      startSec: segment.segmentStartedSec,
      bytes: segment.durableLenBytes,
      durationSec: segment.durationSec,
      sha256: segment.sha256,
    },
    read,
    durable: writer.durable !== false,
  };
}

export function createSegmentUploadJob(params: {
  readonly source: UploadSource;
  readonly inFlightReads: Set<Promise<unknown>> | null;
  readonly signal: AbortSignal;
  readonly handler: VideoSegmentUploadHandler;
  readonly record: SegmentOutcomeRecord | null;
}): SegmentUploadJob {
  const { source, inFlightReads, signal, handler, record } = params;
  const key = `${String(source.segment.take)}:${String(source.segment.segment)}`;
  const upload = handler(source);
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => {
    release = resolve;
    signal.addEventListener("abort", () => resolve(), { once: true });
  });
  inFlightReads?.add(held);
  void held.then(() => inFlightReads?.delete(held));
  return {
    key,
    upload,
    record,
    abortSignal: signal,
    byteLength: source.segment.bytes,
    release,
    steps: 0,
    stopped: false,
    active: false,
    waiting: false,
    wakeRequested: false,
    currentTask: null,
  };
}

export function scheduleSegmentUploadStep(params: {
  readonly job: SegmentUploadJob;
  readonly pacer: VideoUploadPacer;
  readonly isActive: () => boolean;
  readonly activeTasks: Set<UploadTaskHandle<void>>;
  readonly onStep?: (job: SegmentUploadJob, step: SegmentStep) => void;
  readonly onSuccess: (key: string) => void;
  readonly onFailure: (job: SegmentUploadJob, err: unknown) => void;
}): void {
  const { job, pacer, isActive, activeTasks, onStep, onSuccess, onFailure } =
    params;
  const { key, abortSignal } = job;
  if (!isActive() || abortSignal.aborted) {
    return;
  }
  job.steps += 1;
  job.active = true;
  job.waiting = false;
  const taskId = `video-segment-${key}-step-${String(job.steps)}`;
  let outcome: SegmentStepOutcome = "more";
  let sentBytes = 0;
  let written: Promise<void> | undefined;
  const task = pacer.enqueue<void>({
    lane: "video",
    id: taskId,
    tag: "video-segment",
    seq: job.seq,
    byteLength: job.byteLength,
    pacingBytes: () => sentBytes,
    signal: abortSignal,
    retry: VIDEO_STEP_RETRY,
    run: async (signal) => {
      if (abortSignal.aborted || !isActive()) {
        throw new VideoUploadCancelledError(taskId, "video", "retired");
      }
      job.wakeRequested = false;
      const beforeStored = job.upload.storedBytes();
      try {
        outcome = await job.upload.step(signal);
      } catch (error) {
        if (error instanceof VideoUploadFaultError && !signal.aborted) {
          onStep?.(job, error);
        }
        if (
          error instanceof VideoUploadFaultError &&
          error.fault.kind === "stop"
        ) {
          job.stopped = true;
          written = job.record?.stopped(error.fault.code);
        }
        throw error;
      }
      sentBytes = Math.max(0, job.upload.storedBytes() - beforeStored);
      if (outcome === "wait") {
        if (job.wakeRequested) {
          job.wakeRequested = false;
          if (!signal.aborted) onStep?.(job, "wait");
          scheduleSegmentUploadStep(params);
        } else {
          job.active = false;
          job.waiting = true;
          if (!signal.aborted) onStep?.(job, "wait");
        }
        return;
      }
      if (!signal.aborted) onStep?.(job, "more");
      if (outcome === "done") {
        written = job.record?.sent();
      } else {
        scheduleSegmentUploadStep(params);
      }
    },
  });
  job.seq ??= task.seq;
  job.currentTask = task;
  activeTasks.add(task);
  void task.promise.then(
    async () => {
      activeTasks.delete(task);
      if (job.currentTask === task) job.currentTask = null;
      if (outcome !== "done") return;
      job.active = false;
      job.waiting = false;
      job.release();
      await written;
      if (isActive()) onSuccess(key);
    },
    async (err: unknown) => {
      activeTasks.delete(task);
      if (job.currentTask === task) job.currentTask = null;
      job.active = false;
      job.waiting = false;
      if (err instanceof VideoUploadCancelledError || !isActive()) {
        job.release();
        return;
      }
      if (job.stopped) {
        job.release();
        await written;
      }
      if (isActive()) onFailure(job, err);
    },
  );
}
