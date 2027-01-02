import { randomUuid } from "../../utils/randomUuid";
import { giveUpAudioReserve } from "./audioReserve";
import { openGuardedKeeperStream } from "./deletionGuard";
import { decodeJournal, keeperDigest } from "./journal";
import {
  isFileLocked,
  isKeeperJournalName,
  KEEPER_JOURNAL_SUFFIX,
  KEEPER_OPFS_ROOT,
  opfsDirHandle,
  opfsFileHandle,
  splitOpfsPath,
} from "./opfsPath";
import { logicalName, provisionalFiles } from "./provisional";
import {
  type ByteSink,
  type ByteStream,
  copyBuffer,
  keeperDirPrefix,
  maxWavIndex,
  OpfsUnavailableError,
} from "./store";
import {
  type SyncWriterClient,
  sharedKeeperSyncWriter,
} from "./syncWriterClient";
import { SyncWriterUnavailableError } from "./syncWriterProtocol";

const KEEPER_STORAGE_RETRY_MESSAGE =
  "This device could not store your full-quality recording just now.";
const KEEPER_JOURNAL_READ_BACKOFF_MS = [20, 60, 150] as const;

type KeeperStat =
  | { kind: "absent" }
  | { kind: "busy"; error: unknown }
  | { kind: "file"; file: File; version: string };

type ResolvedKeeperFile = {
  lastModified: number;
  blob: Blob;
  bytes?: Uint8Array;
};

function hasWritable(file: FileSystemFileHandle): boolean {
  return (
    typeof (file as { createWritable?: unknown }).createWritable === "function"
  );
}

/** For writes that can't take the audio's reserve when they fail. */
async function openWritable(
  file: FileSystemFileHandle,
  ...options: FileSystemCreateWritableOptions[]
): Promise<FileSystemWritableFileStream> {
  await giveUpAudioReserve();
  return file.createWritable(...options);
}

function isNotFound(error: unknown): boolean {
  return error instanceof DOMException && error.name === "NotFoundError";
}

function isUnreadable(error: unknown): boolean {
  return (
    isFileLocked(error) ||
    (error instanceof DOMException && error.name === "NotReadableError")
  );
}

function statVersion(stat: KeeperStat): string {
  return stat.kind === "file" ? stat.version : stat.kind;
}

function sleep(ms: number): Promise<void> {
  return new Promise<void>((resolve) => {
    setTimeout(resolve, ms);
  });
}

function keeperStorageError(
  syncWriter: SyncWriterClient | null,
  unavailable: SyncWriterUnavailableError | null,
): Error {
  if (!syncWriter || unavailable?.reason === "unsupported") {
    return new OpfsUnavailableError(
      unavailable ? { cause: unavailable } : undefined,
    );
  }
  return new Error(KEEPER_STORAGE_RETRY_MESSAGE, {
    cause: unavailable ?? undefined,
  });
}

async function routeKeeperWrite<T>(
  syncWriter: SyncWriterClient | null,
  viaWorker: (client: SyncWriterClient) => Promise<T>,
  viaWritable: (noFallback: () => Error) => Promise<T>,
): Promise<T> {
  let unavailable: SyncWriterUnavailableError | null = null;
  if (syncWriter) {
    try {
      return await viaWorker(syncWriter);
    } catch (error) {
      if (!(error instanceof SyncWriterUnavailableError)) {
        throw error;
      }
      unavailable = error;
    }
  }
  return viaWritable(() => keeperStorageError(syncWriter, unavailable));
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
    await assertOpfsWritable(root, syncWriter);
  }
  const statOf = async (path: string): Promise<KeeperStat> => {
    try {
      const file = await (await opfsFileHandle(root, path, false)).getFile();
      return {
        kind: "file",
        file,
        version: `${file.size}:${file.lastModified}`,
      };
    } catch (error) {
      if (isNotFound(error)) {
        return { kind: "absent" };
      }
      if (isFileLocked(error)) {
        return { kind: "busy", error };
      }
      throw error;
    }
  };
  // Readers never write. The target is torn only while a whole journal exists, so take the
  // journal's payload then, and read again when a write overlapped the read.
  const resolveKeeper = async (
    path: string,
    lazy: boolean,
  ): Promise<ResolvedKeeperFile | null> => {
    const journal = `${path}${KEEPER_JOURNAL_SUFFIX}`;
    for (
      let attempt = 0;
      attempt <= KEEPER_JOURNAL_READ_BACKOFF_MS.length;
      attempt += 1
    ) {
      if (attempt > 0) {
        await sleep(KEEPER_JOURNAL_READ_BACKOFF_MS[attempt - 1] ?? 0);
      }
      try {
        const before = await statOf(journal);
        if (before.kind === "file") {
          const payload = await decodeJournal(
            new Uint8Array(await before.file.arrayBuffer()),
            keeperDigest,
          );
          if (payload) {
            return {
              lastModified: before.file.lastModified,
              blob: new Blob([copyBuffer(payload)]),
              bytes: payload,
            };
          }
        }
        const target = await statOf(path);
        if (target.kind === "absent") {
          return null;
        }
        if (target.kind === "busy") {
          continue;
        }
        if (lazy && before.kind === "absent") {
          if ((await statOf(journal)).kind === "absent") {
            return {
              lastModified: target.file.lastModified,
              blob: target.file,
            };
          }
          continue;
        }
        const bytes = new Uint8Array(await target.file.arrayBuffer());
        const after = await statOf(journal);
        const steady =
          before.kind === "busy"
            ? after.kind === "busy" || after.kind === "absent"
            : statVersion(after) === statVersion(before);
        if (steady) {
          return {
            lastModified: target.file.lastModified,
            blob: new Blob([copyBuffer(bytes)]),
            bytes,
          };
        }
      } catch (error) {
        if (!isUnreadable(error)) {
          throw error;
        }
      }
    }
    throw new DOMException(
      "The full-quality recording file stayed locked",
      "NoModificationAllowedError",
    );
  };
  const removeIn = async (
    dirParts: readonly string[],
    fileName: string,
  ): Promise<void> => {
    try {
      const dir = await opfsDirHandle(root, dirParts, false);
      await dir.removeEntry(fileName);
    } catch (error) {
      if (isNotFound(error)) {
        return;
      }
      throw error;
    }
  };
  const writableFallbackHandle = async (
    path: string,
    noFallback: () => Error,
  ): Promise<FileSystemFileHandle> => {
    let existing: FileSystemFileHandle | null;
    try {
      existing = await opfsFileHandle(root, path, false);
    } catch (error) {
      if (!isNotFound(error)) {
        throw error;
      }
      existing = null;
    }
    const file = existing ?? (await opfsFileHandle(root, path, true));
    if (!hasWritable(file)) {
      if (!existing) {
        const { dirParts, fileName } = splitOpfsPath(path);
        await removeIn(dirParts, fileName);
      }
      throw noFallback();
    }
    return file;
  };
  const { pathFor, publish, hasKeeperJournal } = provisionalFiles(root);
  const sink: ByteSink = {
    publishConfirmed: publish,
    hasKeeperJournal,
    isProvisional: async (path) => (await pathFor(path)) !== path,
    deletionLockName: "sharecut-keeper-deletion",
    async *entries(path) {
      let dir: FileSystemDirectoryHandle;
      try {
        dir = await opfsDirHandle(root, path.split("/"), false);
      } catch (error) {
        if (isNotFound(error)) return;
        throw error;
      }
      for await (const [name, handle] of dir.entries()) {
        if (isKeeperJournalName(name)) continue;
        yield {
          name: handle.kind === "file" ? logicalName(name) : name,
          kind: handle.kind,
        };
      }
    },
    async write(logical: string, bytes: Uint8Array) {
      const path = await pathFor(logical);
      return routeKeeperWrite(
        syncWriter,
        (client) => client.writeFile(path, bytes),
        async (noFallback) => {
          const file = await writableFallbackHandle(path, noFallback);
          const { dirParts, fileName } = splitOpfsPath(path);
          const writable = await openWritable(file);
          try {
            await writable.write(copyBuffer(bytes));
          } catch (error) {
            // Abort discards the swap file so a failed write never commits a
            // truncated file over the previous contents.
            await writable.abort().catch(() => undefined);
            throw error;
          }
          await writable.close();
          await removeIn(dirParts, `${fileName}${KEEPER_JOURNAL_SUFFIX}`);
        },
      );
    },
    async rewriteHeader(
      logical: string,
      header: Uint8Array,
      byteLength: number,
    ) {
      const path = await pathFor(logical);
      return routeKeeperWrite(
        syncWriter,
        (client) => client.rewriteHeader(path, header, byteLength),
        async (noFallback) => {
          const file = await opfsFileHandle(root, path, false);
          if (!hasWritable(file)) {
            throw noFallback();
          }
          const writable = await openWritable(file, {
            keepExistingData: true,
          });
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
      );
    },
    async read(path: string) {
      const resolved = await resolveKeeper(await pathFor(path), false);
      if (!resolved) {
        return null;
      }
      return (
        resolved.bytes ?? new Uint8Array(await resolved.blob.arrayBuffer())
      );
    },
    async readBlob(path: string) {
      return (await resolveKeeper(await pathFor(path), true))?.blob ?? null;
    },
    async modifiedAt(path: string) {
      return (
        (await resolveKeeper(await pathFor(path), true))?.lastModified ?? null
      );
    },
    async remove(logical: string) {
      const path = await pathFor(logical);
      const { dirParts, fileName } = splitOpfsPath(path);
      await removeIn(dirParts, `${fileName}${KEEPER_JOURNAL_SUFFIX}`);
      await removeIn(dirParts, fileName);
    },
    async open(logical: string, provisional = false) {
      const path = provisional ? await pathFor(logical, true) : logical;
      return openGuardedKeeperStream(sink, async () =>
        routeKeeperWrite(
          syncWriter,
          (client) => client.open(path),
          async (noFallback): Promise<ByteStream> => {
            // Fallback: createWritable() stages writes in a swap file committed only
            // on close, so a hard kill loses the open segment (#242).
            const file = await writableFallbackHandle(path, noFallback);
            const writable = await openWritable(file);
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
          },
        ),
      );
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
        if (isNotFound(error)) {
          return 0;
        }
        throw error;
      }
      const names: string[] = [];
      for await (const [name, handle] of dir.entries()) {
        if (handle.kind === "file" && !isKeeperJournalName(name)) {
          names.push(logicalName(name));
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
  syncWriter: SyncWriterClient | null,
): Promise<void> {
  const name = probeFileName();
  const keeperRoot = await root.getDirectoryHandle(KEEPER_OPFS_ROOT, {
    create: true,
  });
  try {
    const file = await keeperRoot.getFileHandle(name, { create: true });
    await routeKeeperWrite(
      syncWriter,
      (client) => client.probe(`${KEEPER_OPFS_ROOT}/${name}`),
      async (noFallback) => {
        if (!hasWritable(file)) {
          throw noFallback();
        }
        await assertWritableProbe(file);
      },
    );
  } finally {
    try {
      await keeperRoot.removeEntry(name);
    } catch {
      // A cleanup failure must not hide a readiness failure.
    }
  }
}

async function assertWritableProbe(file: FileSystemFileHandle): Promise<void> {
  let writable: FileSystemWritableFileStream | undefined;
  try {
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
  }
}
