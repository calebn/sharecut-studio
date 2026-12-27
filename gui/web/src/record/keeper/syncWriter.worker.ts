import { keeperDigest } from "./journal";
import { opfsDirHandle, opfsFileHandle, splitOpfsPath } from "./opfsPath";
import {
  createSyncWriterHandler,
  errorReply,
  type SyncAccessHandleLike,
  type SyncWriterEngine,
  type SyncWriterInMsg,
  type SyncWriterOutMsg,
} from "./syncWriterProtocol";

export type SyncWriterScope = {
  postMessage(msg: SyncWriterOutMsg, transfer: Transferable[]): void;
  onmessage: ((ev: MessageEvent<SyncWriterInMsg>) => void) | null;
};

export function createOpfsSyncEngine(): SyncWriterEngine {
  return {
    supported:
      typeof navigator.storage?.getDirectory === "function" &&
      typeof FileSystemFileHandle !== "undefined" &&
      typeof (
        FileSystemFileHandle.prototype as unknown as {
          createSyncAccessHandle?: unknown;
        }
      ).createSyncAccessHandle === "function",
    async openHandle(path: string, options = { create: true }) {
      const root = await navigator.storage.getDirectory();
      const file = await opfsFileHandle(root, path, options.create);
      return (
        file as unknown as {
          createSyncAccessHandle(): Promise<SyncAccessHandleLike>;
        }
      ).createSyncAccessHandle();
    },
    async removeEntry(path: string) {
      const { dirParts, fileName } = splitOpfsPath(path);
      try {
        const dir = await opfsDirHandle(
          await navigator.storage.getDirectory(),
          dirParts,
          false,
        );
        await dir.removeEntry(fileName);
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return;
        }
        throw error;
      }
    },
    async exists(path: string) {
      try {
        const root = await navigator.storage.getDirectory();
        await opfsFileHandle(root, path, false);
        return true;
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return false;
        }
        throw error;
      }
    },
    async readFile(path: string) {
      try {
        const root = await navigator.storage.getDirectory();
        const file = await (await opfsFileHandle(root, path, false)).getFile();
        return new Uint8Array(await file.arrayBuffer());
      } catch (error) {
        if (error instanceof DOMException && error.name === "NotFoundError") {
          return null;
        }
        throw error;
      }
    },
    digest: keeperDigest,
    sleep: (ms: number) =>
      new Promise<void>((resolve) => {
        setTimeout(resolve, ms);
      }),
    now: () => performance.now(),
  };
}

export function startSyncWriterWorker(
  scope: SyncWriterScope,
  engine: SyncWriterEngine = createOpfsSyncEngine(),
): void {
  const handle = createSyncWriterHandler(engine);
  scope.postMessage({ type: "ready", supported: engine.supported }, []);
  let chain: Promise<void> = Promise.resolve();
  scope.onmessage = (ev) => {
    const { id } = ev.data;
    // A reply that cannot be posted (e.g. DataCloneError) must not wedge later
    // requests; answer this one with an error so the client need not time out.
    chain = chain
      .then(async () => {
        const reply = await handle(ev.data);
        const bytes = reply.type === "result" ? reply.value : null;
        scope.postMessage(reply, bytes instanceof ArrayBuffer ? [bytes] : []);
      })
      .catch((error: unknown) => {
        try {
          scope.postMessage(errorReply(id, error), []);
        } catch {
          // Worker is tearing down; the client's deadline covers this request.
        }
      });
  };
}

// Started only inside a real worker; tests call startSyncWriterWorker().
if (
  typeof (globalThis as { WorkerGlobalScope?: unknown }).WorkerGlobalScope !==
  "undefined"
) {
  startSyncWriterWorker(globalThis as unknown as SyncWriterScope);
}
