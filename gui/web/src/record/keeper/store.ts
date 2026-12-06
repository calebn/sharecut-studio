import { randomUuid } from "../../utils/randomUuid";
import { type KeeperClipRegion, parseClipRegions } from "./clipRegions";
import { openGuardedKeeperStream } from "./deletionGuard";
import {
  assertSafePart,
  KEEPER_OPFS_ROOT,
  keeperSegmentIndex,
  opfsDirHandle,
  opfsFileHandle,
  splitOpfsPath,
} from "./opfsPath";
import { KEEPER_SAMPLE_RATE } from "./pcm";
import {
  type SyncWriterClient,
  sharedKeeperSyncWriter,
} from "./syncWriterClient";
import { SyncWriterUnavailableError } from "./syncWriterProtocol";

type KeeperFields = {
  sessionId: string;
  takeIndex: number;
  participantId: string;
  segmentIndex: number;
  sampleRate: number;
  joinOffsetMs: number;
  samplesWritten: number;
  /** Fingerprint of the closed WAV, present on newly finalized segments. */
  fileSha256?: string;
  byteLength?: number;
  clippingRegions?: KeeperClipRegion[];
  /** The segment hit the clip-region cap; later clipping was dropped. */
  clippingTruncated?: boolean;
};

export type PendingKeeperMeta = KeeperFields & { complete: false };
export type FinalizedKeeperMeta = KeeperFields & { complete: true };
export type KeeperMeta = PendingKeeperMeta | FinalizedKeeperMeta;

/** Upper bounds for OPFS keeper enumeration; guards stray or hostile names. */
export const MAX_KEEPER_TAKES = 1000;
export const MAX_KEEPER_SEGMENTS = 1000;
/** Incomplete WAVs without metadata remain available for manual export. */
export const ORPHAN_KEEPER_RETENTION_MS = 7 * 24 * 60 * 60_000;

export type ByteStream = {
  write(bytes: Uint8Array, offset?: number): Promise<void>;
  close(): Promise<void>;
  /**
   * Best-effort release after an open/close deadline passes, e.g. synchronous
   * writer-worker termination or asynchronous swap-file abort. The deletion
   * lease remains held until cleanup finishes. Later writes reject.
   */
  abort?(): void | Promise<void>;
};

export type ByteSink = {
  /** Origin-wide Web Lock name for OPFS deletion versus recovery export. */
  deletionLockName?: string;
  write(path: string, bytes: Uint8Array): Promise<void>;
  read(path: string): Promise<Uint8Array | null>;
  /** Return the native file when available so recovery need not copy large WAVs. */
  readBlob?(path: string): Promise<Blob | null>;
  /** Modification time for bounded-age cleanup, without loading PCM. */
  modifiedAt?(path: string): Promise<number | null>;
  /** Lazy direct children only; maintenance never loads a full inventory. */
  entries?(path: string): AsyncIterable<KeeperDirectoryEntry>;
  /**
   * Atomically replace the leading bytes of an existing file and truncate it
   * to `byteLength`, keeping the remaining bytes without copying them.
   */
  rewriteHeader?(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void>;
  /**
   * Delete `path`. A missing entry resolves; any other failure (a locked
   * entry, `NoModificationAllowedError`, `InvalidStateError`) rejects so
   * keeper reclaim can tell whether bytes were really freed. Callers doing
   * best-effort cleanup use {@link removeBestEffort}.
   */
  remove(path: string): Promise<void>;
  /**
   * Prefer a stream whose writes are durable as they land (in-place OPFS sync
   * access handle) so a hard tab kill keeps committed PCM; `createWritable()`
   * is the fallback.
   */
  open(path: string): Promise<ByteStream>;
  nextSegmentIndex(
    sessionId: string,
    takeIndex: number,
    participantId: string,
  ): Promise<number>;
};

export type KeeperDirectoryEntry = {
  name: string;
  kind: "file" | "directory";
};

export { pruneExpiredKeeperWavs } from "./maintenance";

export class OpfsUnavailableError extends Error {
  constructor() {
    super(
      "This device can't store your full-quality recording because this browser or app does not support private file storage.",
    );
    this.name = "OpfsUnavailableError";
  }
}

function assertIndex(n: number): string {
  if (!Number.isInteger(n) || !Number.isFinite(n)) {
    throw new Error("invalid keeper path part");
  }
  return assertSafePart(String(n));
}

export function copyBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(bytes.byteLength);
  new Uint8Array(copy).set(bytes);
  return copy;
}

export function keeperWavPath(
  meta: Omit<
    KeeperMeta,
    "sampleRate" | "joinOffsetMs" | "samplesWritten" | "complete"
  >,
): string {
  const segment = assertIndex(meta.segmentIndex);
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(meta.sessionId),
    assertIndex(meta.takeIndex),
    assertSafePart(meta.participantId),
    `${segment}.wav`,
  ].join("/");
}

export function keeperMetaPath(wavPath: string): string {
  return wavPath.replace(/\.wav$/i, ".json");
}

type PrunedKeeperMarker = {
  pruned: true;
  sessionId: string;
  takeIndex: number;
  participantId: string;
  segmentIndex: number;
};

/** A marker reserves the segment identity after its expired WAV is removed. */
export function prunedKeeperMarker(
  bytes: Uint8Array | null,
  wavPath: string,
): boolean {
  if (!bytes) return false;
  try {
    const value: unknown = JSON.parse(new TextDecoder().decode(bytes));
    if (!value || typeof value !== "object") return false;
    const marker = value as Partial<PrunedKeeperMarker>;
    return (
      marker.pruned === true &&
      typeof marker.sessionId === "string" &&
      typeof marker.participantId === "string" &&
      isIndex(marker.takeIndex) &&
      isIndex(marker.segmentIndex) &&
      keeperWavPath(marker as PrunedKeeperMarker) === wavPath
    );
  } catch {
    return false;
  }
}

/** True when `meta` names exactly the keeper file at `wavPath`. */
export function keeperMetaMatchesPath(
  meta: Pick<
    KeeperMeta,
    "sessionId" | "takeIndex" | "participantId" | "segmentIndex"
  >,
  wavPath: string,
): boolean {
  try {
    return keeperWavPath(meta) === wavPath;
  } catch {
    return false;
  }
}

/** Best-effort delete for disposable files (room tone, probes). */
export async function removeBestEffort(
  sink: ByteSink,
  path: string,
): Promise<boolean> {
  try {
    await sink.remove(path);
    return true;
  } catch {
    return false;
  }
}

function isIndex(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

/** Parse and type-check keeper metadata; returns null for anything malformed. */
export function parseKeeperMeta(bytes: Uint8Array | null): KeeperMeta | null {
  if (!bytes) return null;
  let value: unknown;
  try {
    value = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return null;
  }
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  if (
    typeof raw.sessionId !== "string" ||
    typeof raw.participantId !== "string" ||
    !isIndex(raw.takeIndex) ||
    !isIndex(raw.segmentIndex) ||
    !isIndex(raw.samplesWritten) ||
    raw.sampleRate !== KEEPER_SAMPLE_RATE ||
    typeof raw.joinOffsetMs !== "number" ||
    !Number.isFinite(raw.joinOffsetMs) ||
    raw.joinOffsetMs < 0 ||
    typeof raw.complete !== "boolean" ||
    (raw.clippingTruncated !== undefined &&
      typeof raw.clippingTruncated !== "boolean") ||
    (raw.fileSha256 !== undefined &&
      (typeof raw.fileSha256 !== "string" ||
        !/^[0-9a-f]{64}$/.test(raw.fileSha256))) ||
    (raw.byteLength !== undefined && !isIndex(raw.byteLength))
  ) {
    return null;
  }
  const clippingRegions =
    raw.clippingRegions === undefined
      ? undefined
      : parseClipRegions(raw.clippingRegions);
  if (clippingRegions === null) return null;
  return {
    sessionId: raw.sessionId,
    takeIndex: raw.takeIndex,
    participantId: raw.participantId,
    segmentIndex: raw.segmentIndex,
    sampleRate: raw.sampleRate,
    joinOffsetMs: raw.joinOffsetMs,
    samplesWritten: raw.samplesWritten,
    complete: raw.complete,
    ...(raw.fileSha256 === undefined
      ? {}
      : { fileSha256: raw.fileSha256 as string }),
    ...(raw.byteLength === undefined
      ? {}
      : { byteLength: raw.byteLength as number }),
    ...(clippingRegions === undefined ? {} : { clippingRegions }),
    ...(raw.clippingTruncated === undefined
      ? {}
      : { clippingTruncated: raw.clippingTruncated as boolean }),
  };
}

/** The single writer for keeper metadata JSON next to `wavPath`. */
export async function writeKeeperMeta(
  sink: ByteSink,
  wavPath: string,
  meta: KeeperMeta,
): Promise<void> {
  await sink.write(
    keeperMetaPath(wavPath),
    new TextEncoder().encode(`${JSON.stringify(meta, null, 2)}\n`),
  );
}

/** Rewrite the WAV header and truncate `wavPath` to `byteLength` bytes. */
export async function truncateKeeperWav(
  sink: ByteSink,
  wavPath: string,
  header: Uint8Array,
  byteLength: number,
  bounded: <T>(op: Promise<T>, label: string, timeoutMs?: number) => Promise<T>,
  readTimeoutMs: number,
  writeTimeoutMs: number,
): Promise<void> {
  if (sink.rewriteHeader) {
    await bounded(
      sink.rewriteHeader(wavPath, header, byteLength),
      "pause truncate",
      writeTimeoutMs,
    );
    return;
  }
  const existing = await bounded(
    sink.read(wavPath),
    "pause truncate read",
    readTimeoutMs,
  );
  if (!existing || existing.byteLength < byteLength) {
    throw new Error(
      "The finalized full-quality recording changed before its details were saved.",
    );
  }
  const trimmed = new Uint8Array(byteLength);
  trimmed.set(existing.subarray(0, byteLength));
  trimmed.set(header, 0);
  await bounded(
    sink.write(wavPath, trimmed),
    "pause truncate write",
    writeTimeoutMs,
  );
}

export type KeeperSegmentRef = {
  takeIndex: number;
  segmentIndex: number;
  wavPath: string;
};

/** All take indices present in OPFS for a session, unioned with `0..minLastTakeIndex`. */
export async function keeperSessionTakeIndices(
  sink: ByteSink,
  sessionId: string,
  minLastTakeIndex = -1,
): Promise<number[]> {
  const takes = new Set<number>();
  const boundedMin = Math.min(minLastTakeIndex, MAX_KEEPER_TAKES - 1);
  for (let takeIndex = 0; takeIndex <= boundedMin; takeIndex += 1) {
    takes.add(takeIndex);
  }
  if (sink.entries) {
    const sessionPrefix = `${KEEPER_OPFS_ROOT}/${assertSafePart(sessionId)}`;
    for await (const entry of sink.entries(sessionPrefix)) {
      if (entry.kind !== "directory" || !/^\d+$/.test(entry.name)) continue;
      const takeIndex = Number(entry.name);
      if (
        Number.isInteger(takeIndex) &&
        takeIndex >= 0 &&
        takeIndex < MAX_KEEPER_TAKES
      ) {
        takes.add(takeIndex);
      }
    }
  }
  return [...takes].sort((a, b) => a - b);
}

/** Every keeper segment path for one participant, bounded by the MAX_* caps. */
export async function* keeperSegmentPaths(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  lastTakeIndex: number,
): AsyncGenerator<KeeperSegmentRef> {
  const lastTake = Math.min(lastTakeIndex, MAX_KEEPER_TAKES - 1);
  for (let takeIndex = 0; takeIndex <= lastTake; takeIndex += 1) {
    const count = Math.min(
      await sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      MAX_KEEPER_SEGMENTS,
    );
    for (let segmentIndex = 0; segmentIndex < count; segmentIndex += 1) {
      yield {
        takeIndex,
        segmentIndex,
        wavPath: keeperWavPath({
          sessionId,
          takeIndex,
          participantId,
          segmentIndex,
        }),
      };
    }
  }
}

export function keeperMetaComplete(bytes: Uint8Array | null): boolean {
  const meta = parseKeeperMeta(bytes);
  return meta?.complete === true;
}

/**
 * Single source of truth for why a keeper segment has no local WAV. Callers
 * probe the WAV themselves (upload reads bytes, recovery a `Blob`) and ask
 * here only when it is absent:
 * - `reclaimed`: deleted after confirmed landing; its completion marker
 *   remains. Not lost audio, so recovery and upload skip it.
 * - `missing`: no WAV and no completion marker, i.e. genuinely lost.
 */
export async function missingKeeperWavState(
  sink: ByteSink,
  wavPath: string,
): Promise<"reclaimed" | "pruned" | "missing"> {
  const meta = await sink.read(keeperMetaPath(wavPath));
  if (prunedKeeperMarker(meta, wavPath)) return "pruned";
  return keeperMetaComplete(meta) ? "reclaimed" : "missing";
}

export function keeperDirPrefix(
  sessionId: string,
  takeIndex: number,
  participantId: string,
): string {
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(sessionId),
    assertIndex(takeIndex),
    assertSafePart(participantId),
  ].join("/");
}

export function roomToneWavPath(
  sessionId: string,
  participantId: string,
): string {
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(sessionId),
    "room-tone",
    `${assertSafePart(participantId)}.wav`,
  ].join("/");
}

function maxWavIndex(names: string[]): number {
  let max = -1;
  for (const name of names) {
    // Metadata (pending or complete) can outlive its WAV, e.g. after a landed
    // WAV is reclaimed. Count it so a later take never reuses an identity.
    const index = keeperSegmentIndex(name);
    if (index !== null) {
      max = Math.max(max, index);
    }
  }
  return max + 1;
}

export class MemorySink implements ByteSink {
  readonly files = new Map<string, Uint8Array>();
  readonly modified = new Map<string, number>();

  async *entries(path: string): AsyncGenerator<KeeperDirectoryEntry> {
    const prefix = `${path}/`;
    const yielded = new Set<string>();
    for (const key of this.files.keys()) {
      if (!key.startsWith(prefix)) continue;
      const rest = key.slice(prefix.length);
      const name = rest.split("/")[0];
      if (!name || yielded.has(name)) continue;
      yielded.add(name);
      yield { name, kind: rest.includes("/") ? "directory" : "file" };
    }
  }

  async write(path: string, bytes: Uint8Array): Promise<void> {
    this.files.set(path, bytes);
    this.modified.set(path, Date.now());
  }

  async modifiedAt(path: string): Promise<number | null> {
    return this.modified.get(path) ?? null;
  }

  async read(path: string): Promise<Uint8Array | null> {
    return this.files.get(path) ?? null;
  }

  async readBlob(path: string): Promise<Blob | null> {
    const bytes = this.files.get(path);
    return bytes ? new Blob([copyBuffer(bytes)]) : null;
  }

  async rewriteHeader(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void> {
    const current = this.files.get(path);
    if (!current)
      throw new Error("The full-quality recording file was not found");
    const next = new Uint8Array(byteLength);
    next.set(current.subarray(0, byteLength));
    next.set(header.subarray(0, byteLength), 0);
    this.files.set(path, next);
  }

  async remove(path: string): Promise<void> {
    this.files.delete(path);
    this.modified.delete(path);
  }

  async open(path: string): Promise<ByteStream> {
    return openGuardedKeeperStream(this, async () => this.openUnguarded(path));
  }

  private openUnguarded(path: string): ByteStream {
    let data = this.files.get(path) ?? new Uint8Array(0);
    return {
      write: async (bytes: Uint8Array, offset = data.length) => {
        const end = offset + bytes.length;
        if (end > data.length) {
          const next = new Uint8Array(end);
          next.set(data);
          data = next;
        }
        data.set(bytes, offset);
        this.files.set(path, data);
        this.modified.set(path, Date.now());
      },
      close: async () => {
        this.files.set(path, data);
        this.modified.set(path, Date.now());
      },
      abort: () => undefined,
    };
  }

  async nextSegmentIndex(
    sessionId: string,
    takeIndex: number,
    participantId: string,
  ): Promise<number> {
    const prefix = `${keeperDirPrefix(sessionId, takeIndex, participantId)}/`;
    const names: string[] = [];
    for (const path of this.files.keys()) {
      if (path.startsWith(prefix)) {
        names.push(path.slice(prefix.length));
      }
    }
    return maxWavIndex(names);
  }
}

export async function createOpfsSink(
  options: {
    syncWriter?: SyncWriterClient | null;
    verifyWritable?: boolean;
  } = {},
): Promise<ByteSink> {
  const syncWriter =
    options.syncWriter === undefined
      ? sharedKeeperSyncWriter()
      : options.syncWriter;
  const storage = navigator.storage;
  if (!storage?.getDirectory) {
    throw new OpfsUnavailableError();
  }
  const root = await storage.getDirectory();
  if (options.verifyWritable !== false) {
    await assertOpfsWritable(root);
  }
  const sink: ByteSink = {
    deletionLockName: "sharecut-keeper-deletion",
    async *entries(path) {
      let dir: FileSystemDirectoryHandle;
      try {
        dir = await opfsDirHandle(root, path.split("/"), false);
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError")
          return;
        throw error;
      }
      for await (const [name, handle] of dir.entries()) {
        yield { name, kind: handle.kind };
      }
    },
    async write(path: string, bytes: Uint8Array) {
      const file = await opfsFileHandle(root, path, true);
      const writable = await file.createWritable();
      try {
        await writable.write(copyBuffer(bytes));
      } catch (error) {
        // Abort discards the swap file so a failed write never commits a
        // truncated file over the previous contents.
        await writable.abort().catch(() => undefined);
        throw error;
      }
      await writable.close();
    },
    async rewriteHeader(path: string, header: Uint8Array, byteLength: number) {
      const file = await opfsFileHandle(root, path, false);
      const writable = await file.createWritable({ keepExistingData: true });
      try {
        await writable.truncate(byteLength);
        await writable.seek(0);
        await writable.write(copyBuffer(header));
      } catch (error) {
        await writable.abort().catch(() => undefined);
        throw error;
      }
      await writable.close();
    },
    async read(path: string) {
      try {
        const file = await opfsFileHandle(root, path, false);
        const blob = await file.getFile();
        return new Uint8Array(await blob.arrayBuffer());
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return null;
        }
        throw error;
      }
    },
    async readBlob(path: string) {
      try {
        const file = await opfsFileHandle(root, path, false);
        return await file.getFile();
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return null;
        }
        throw error;
      }
    },
    async modifiedAt(path: string) {
      try {
        const file = await opfsFileHandle(root, path, false);
        return (await file.getFile()).lastModified;
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return null;
        }
        throw error;
      }
    },
    async remove(path: string) {
      const { dirParts, fileName } = splitOpfsPath(path);
      try {
        const dir = await opfsDirHandle(root, dirParts, false);
        await dir.removeEntry(fileName);
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return;
        }
        throw error;
      }
    },
    async open(path: string) {
      return openGuardedKeeperStream(sink, async () => {
        if (syncWriter) {
          try {
            return await syncWriter.open(path);
          } catch (error) {
            if (!(error instanceof SyncWriterUnavailableError)) throw error;
          }
        }
        // Fallback: createWritable() stages writes in a swap file committed only
        // on close, so a hard kill loses the open segment (#242).
        const file = await opfsFileHandle(root, path, true);
        const writable = await file.createWritable();
        return {
          async write(bytes: Uint8Array, offset?: number) {
            if (offset !== undefined) {
              await writable.seek(offset);
            }
            await writable.write(copyBuffer(bytes));
          },
          async close() {
            await writable.close();
          },
          async abort() {
            await writable.abort();
          },
        };
      });
    },
    async nextSegmentIndex(
      sessionId: string,
      takeIndex: number,
      participantId: string,
    ) {
      let dir: FileSystemDirectoryHandle;
      try {
        dir = await opfsDirHandle(
          root,
          keeperDirPrefix(sessionId, takeIndex, participantId).split("/"),
          false,
        );
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return 0;
        }
        throw error;
      }
      const names: string[] = [];
      for await (const [name, handle] of dir.entries()) {
        if (handle.kind === "file") {
          names.push(name);
        }
      }
      return maxWavIndex(names);
    },
  };
  return sink;
}

function probeFileName(): string {
  return `.sharecut-opfs-probe-${randomUuid()}`;
}

async function assertOpfsWritable(
  root: FileSystemDirectoryHandle,
): Promise<void> {
  const name = probeFileName();
  const keeperRoot = await root.getDirectoryHandle(KEEPER_OPFS_ROOT, {
    create: true,
  });
  let writable: FileSystemWritableFileStream | undefined;
  try {
    const file = await keeperRoot.getFileHandle(name, { create: true });
    writable = await file.createWritable();
    await writable.write(new Uint8Array([0]));
    await writable.close();
    writable = undefined;
  } catch (error) {
    if (writable) {
      try {
        await writable.close();
      } catch {
        // Preserve the original OPFS readiness failure.
      }
    }
    throw error;
  } finally {
    try {
      await keeperRoot.removeEntry(name);
    } catch {
      // A cleanup failure must not hide a readiness failure.
    }
  }
}
