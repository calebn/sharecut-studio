/** One writer worker as its page sees it: ready, requests, and its end. */
import type { SyncWriterInMsg, SyncWriterOutMsg } from "./syncWriterProtocol";

/** What one request may take, besides the time for its bytes. */
export const WRITER_REQUEST_BASE_MS = 10_000;
const SLOWEST_BYTES_PER_MS = 5_000;
const KEEPER_STORAGE_TIMEOUT_NAME = "KeeperStorageTimeoutError";

export type ReadyState = "supported" | "unsupported" | "failed";

export type SyncWriterWorker = {
  postMessage(msg: SyncWriterInMsg, transfer?: Transferable[]): void;
  terminate(): void;
  onmessage: ((ev: MessageEvent<SyncWriterOutMsg>) => void) | null;
  onerror: ((ev: Event) => void) | null;
  onmessageerror: ((ev: MessageEvent) => void) | null;
};

export type SyncWriterConn = {
  worker: SyncWriterWorker;
  ready: Promise<ReadyState>;
  /** Resolves with what the worker answered, undefined for most requests. */
  request<T = void>(
    build: (id: number) => SyncWriterInMsg,
    transfer?: Transferable[],
  ): Promise<T>;
  fail(error: Error): void;
  dead(): boolean;
};

type Pending = {
  resolve: (value: unknown) => void;
  reject: (error: Error) => void;
};

export function timedOut(): Error {
  return Object.assign(
    new Error("The full-quality recording file operation timed out."),
    { name: KEEPER_STORAGE_TIMEOUT_NAME },
  );
}

export function connectSyncWriter(
  spawn: () => SyncWriterWorker | null,
  readyTimeoutMs: number,
  onDead?: () => void,
): SyncWriterConn | null {
  let spawned: SyncWriterWorker | null;
  try {
    spawned = spawn();
  } catch {
    spawned = null;
  }
  if (!spawned) {
    return null;
  }
  const worker = spawned;
  const pending = new Map<number, Pending>();
  let nextId = 1;
  let isReady = false;
  /** Set once the worker is gone; every later request rejects with it at once. */
  let failure: Error | null = null;
  let resolveReady: (state: ReadyState) => void = () => undefined;
  const ready = new Promise<ReadyState>((resolve) => {
    resolveReady = resolve;
  });
  const timer = setTimeout(() => resolveReady("failed"), readyTimeoutMs);
  const settleReady = (state: ReadyState) => {
    clearTimeout(timer);
    resolveReady(state);
  };
  /** Terminate the worker (releasing its sync access handle) and reject everything outstanding. */
  const fail = (error: Error) => {
    failure ??= error;
    for (const p of pending.values()) {
      p.reject(failure);
    }
    pending.clear();
    worker.terminate();
  };
  const onFailure = () => {
    if (!isReady) {
      settleReady("failed");
      return;
    }
    fail(new Error("The full-quality recording writer stopped unexpectedly."));
    onDead?.();
  };
  worker.onerror = onFailure;
  worker.onmessageerror = onFailure;
  worker.onmessage = (ev) => {
    const msg = ev.data;
    if (msg.type === "ready") {
      isReady = true;
      settleReady(msg.supported ? "supported" : "unsupported");
      return;
    }
    const p = pending.get(msg.id);
    if (!p) {
      return;
    }
    pending.delete(msg.id);
    if (msg.type === "error") {
      p.reject(Object.assign(new Error(msg.message), { name: msg.name }));
    } else {
      p.resolve(msg.value);
    }
  };
  return {
    worker,
    ready,
    request<T>(
      build: (id: number) => SyncWriterInMsg,
      transfer?: Transferable[],
    ) {
      return new Promise<T>((resolve, reject) => {
        if (failure) {
          reject(failure);
          return;
        }
        const id = nextId++;
        pending.set(id, {
          resolve: (value) => resolve(value as T),
          reject,
        });
        worker.postMessage(build(id), transfer);
      });
    },
    fail,
    dead: () => failure !== null,
  };
}

/** Ends a worker that does not answer in time, which also frees its file. */
export async function inTime<T>(
  conn: SyncWriterConn,
  bytes: number,
  request: Promise<T>,
): Promise<T> {
  const limit = WRITER_REQUEST_BASE_MS + bytes / SLOWEST_BYTES_PER_MS;
  const timer = setTimeout(() => conn.fail(timedOut()), limit);
  try {
    return await request;
  } finally {
    clearTimeout(timer);
  }
}
