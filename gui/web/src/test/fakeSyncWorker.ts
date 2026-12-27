import { vi } from "vitest";
import {
  type SyncWriterScope,
  startSyncWriterWorker,
} from "../record/keeper/syncWriter.worker";
import type { SyncWriterWorker } from "../record/keeper/syncWriterConn";
import type {
  SyncAccessHandleLike,
  SyncWriterEngine,
} from "../record/keeper/syncWriterProtocol";
import type { FakeSyncOpfs } from "./fakeSyncOpfs";

export type FakeSyncWorker = SyncWriterWorker & {
  /** The worker breaks down, as on a crash of its process. */
  crash(): void;
  readonly types: string[];
};

/** The real writer worker over `fs`, on this thread. */
export function fakeSyncWorker(
  fs: FakeSyncOpfs,
  options: {
    supported?: boolean;
    engine?: Partial<SyncWriterEngine>;
  } = {},
): FakeSyncWorker {
  const held = new Set<string>();
  const types: string[] = [];
  let dead = false;
  const base = { ...fs.engine(), ...options.engine };
  const engine: SyncWriterEngine = {
    ...base,
    supported: options.supported ?? true,
    openHandle: async (path, how): Promise<SyncAccessHandleLike> => {
      const handle = await base.openHandle(path, how);
      held.add(path);
      return {
        ...handle,
        close: () => {
          held.delete(path);
          return handle.close();
        },
      };
    },
  };
  const scope: SyncWriterScope = {
    postMessage: (data) =>
      queueMicrotask(() => {
        if (!dead) worker.onmessage?.({ data } as MessageEvent);
      }),
    onmessage: null,
  };
  const worker: FakeSyncWorker = {
    types,
    onmessage: null,
    onerror: null,
    onmessageerror: null,
    postMessage: (data) => {
      types.push(data.type);
      queueMicrotask(() => {
        if (!dead) scope.onmessage?.({ data } as MessageEvent);
      });
    },
    terminate: () => {
      dead = true;
      for (const path of held) fs.unlock(path);
      held.clear();
    },
    crash: () => {
      worker.onerror?.(new Event("error"));
    },
  };
  queueMicrotask(() => startSyncWriterWorker(scope, engine));
  return worker;
}

/** Gives the page a `Worker` that runs over `fs`, and lists what it started. */
export function stubSyncWorkers(
  fs: FakeSyncOpfs,
  options?: Parameters<typeof fakeSyncWorker>[1],
) {
  const started: { name: string; worker: FakeSyncWorker }[] = [];
  vi.stubGlobal(
    "Worker",
    class {
      constructor(_url: URL, { name }: { name: string }) {
        const worker = fakeSyncWorker(fs, options);
        started.push({ name, worker });
        return worker as never;
      }
    },
  );
  return started;
}
