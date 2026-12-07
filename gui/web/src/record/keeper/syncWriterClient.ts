import type { ByteStream } from "./store";
import {
  type SyncWriterInMsg,
  type SyncWriterOutMsg,
  SyncWriterUnavailableError,
} from "./syncWriterProtocol";

export const SYNC_WRITER_READY_TIMEOUT_MS = 2_000;
/** Bounds the worker's createSyncAccessHandle(); on timeout the worker is terminated (so it cannot take the exclusive handle late) and the segment falls back to createWritable(). */
export const SYNC_WRITER_OPEN_TIMEOUT_MS = 2_500;
const SYNC_WRITER_FILE_OP_BASE_MS = 4_000;
const SYNC_WRITER_FILE_OP_BYTES_PER_MS = 5_000;
const SYNC_WRITER_FILE_IDLE_MS = 60_000;
/** Consecutive slow or crashed worker starts before in-place writes stay off for this tab. */
export const SYNC_WRITER_MAX_START_FAILURES = 2;
const KEEPER_STORAGE_TIMEOUT_NAME = "KeeperStorageTimeoutError";

export type SyncWriterClientOptions = {
  readyTimeoutMs?: number;
  openTimeoutMs?: number;
  fileOpBaseMs?: number;
  fileIdleMs?: number;
  canFallBack?: () => boolean;
  now?: () => number;
};

type ReadyState = "supported" | "unsupported" | "failed";

export type SyncWriterWorker = {
  postMessage(msg: SyncWriterInMsg, transfer?: Transferable[]): void;
  terminate(): void;
  onmessage: ((ev: MessageEvent<SyncWriterOutMsg>) => void) | null;
  onerror: ((ev: Event) => void) | null;
  onmessageerror: ((ev: MessageEvent) => void) | null;
};

export type SyncWriterClient = {
  open(path: string): Promise<ByteStream>;
  probe(path: string): Promise<void>;
  writeFile(path: string, bytes: Uint8Array): Promise<void>;
  rewriteHeader(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void>;
};

type Pending = { resolve: () => void; reject: (error: Error) => void };

type Conn = {
  worker: SyncWriterWorker;
  ready: Promise<ReadyState>;
  request(
    build: (id: number) => SyncWriterInMsg,
    transfer?: Transferable[],
  ): Promise<void>;
  fail(error: Error): void;
  dead(): boolean;
};

type FileOp = {
  build: (id: number) => SyncWriterInMsg;
  transfer: Transferable[];
  deadline: number;
  settled: boolean;
  posted: boolean;
  timer: ReturnType<typeof setTimeout> | null;
  resolve: () => void;
  reject: (error: Error) => void;
};

function defaultCanFallBack(): boolean {
  const handle = (
    globalThis as unknown as {
      FileSystemFileHandle?: { prototype?: { createWritable?: unknown } };
    }
  ).FileSystemFileHandle;
  return typeof handle?.prototype?.createWritable === "function";
}

function timedOut(): Error {
  return Object.assign(
    new Error("The full-quality recording file operation timed out."),
    { name: KEEPER_STORAGE_TIMEOUT_NAME },
  );
}

export function createSyncWriterClient(
  spawn: () => SyncWriterWorker | null,
  {
    readyTimeoutMs = SYNC_WRITER_READY_TIMEOUT_MS,
    openTimeoutMs = SYNC_WRITER_OPEN_TIMEOUT_MS,
    fileOpBaseMs = SYNC_WRITER_FILE_OP_BASE_MS,
    fileIdleMs = SYNC_WRITER_FILE_IDLE_MS,
    canFallBack = defaultCanFallBack,
    now = () => Date.now(),
  }: SyncWriterClientOptions = {},
): SyncWriterClient {
  let latched: "unsupported" | "failed" | null = null;
  let startFailures = 0;
  let spare: Conn | null = null;
  let spareTimer: ReturnType<typeof setTimeout> | null = null;
  let fileConn: Conn | null = null;
  let idleTimer: ReturnType<typeof setTimeout> | null = null;
  let pumping = false;
  const queue: FileOp[] = [];

  /** Count a slow or crashed start; enough in a row turn in-place writes off for the tab. */
  const noteStartFailure = () => {
    startFailures += 1;
    if (startFailures >= SYNC_WRITER_MAX_START_FAILURES && canFallBack()) {
      latched = "failed";
    }
  };

  const connect = (onDead?: () => void): Conn | null => {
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
      fail(
        new Error("The full-quality recording writer stopped unexpectedly."),
      );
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
        p.resolve();
      }
    };
    return {
      worker,
      ready,
      request: (build, transfer) =>
        new Promise<void>((resolve, reject) => {
          if (failure) {
            reject(failure);
            return;
          }
          const id = nextId++;
          pending.set(id, { resolve, reject });
          worker.postMessage(build(id), transfer);
        }),
      fail,
      dead: () => failure !== null,
    };
  };

  const dropSpare = (conn: Conn) => {
    if (spare === conn) {
      spare = null;
    }
    conn.worker.terminate();
  };

  const scheduleSpare = () => {
    if (latched || spare || spareTimer !== null) {
      return;
    }
    spareTimer = setTimeout(() => {
      spareTimer = null;
      const conn = connect();
      if (!conn) {
        return;
      }
      spare = conn;
      void conn.ready.then(
        (state) => {
          if (state !== "supported") {
            dropSpare(conn);
          }
        },
        () => dropSpare(conn),
      );
    }, 0);
  };

  const takeSpare = (): Conn | null => {
    const conn = spare;
    spare = null;
    if (!conn) {
      return null;
    }
    if (conn.dead()) {
      conn.worker.terminate();
      return null;
    }
    return conn;
  };

  const unavailableFor = (state: ReadyState): SyncWriterUnavailableError => {
    // Only an explicit "unsupported" latches at once; a slow or crashed
    // start falls back for this segment and counts toward the latch.
    if (state === "unsupported") {
      latched = "unsupported";
      return new SyncWriterUnavailableError("unsupported");
    }
    noteStartFailure();
    return new SyncWriterUnavailableError("failed");
  };

  const clearIdle = () => {
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  };

  const scheduleIdle = () => {
    clearIdle();
    if (!fileConn) {
      return;
    }
    idleTimer = setTimeout(() => {
      idleTimer = null;
      const conn = fileConn;
      fileConn = null;
      conn?.worker.terminate();
    }, fileIdleMs);
  };

  const settle = (op: FileOp) => {
    op.settled = true;
    if (op.timer !== null) {
      clearTimeout(op.timer);
      op.timer = null;
    }
  };

  const expire = (op: FileOp) => {
    if (op.settled) {
      return;
    }
    settle(op);
    const error = timedOut();
    op.reject(error);
    if (op.posted) {
      const conn = fileConn;
      fileConn = null;
      clearIdle();
      conn?.fail(error);
    }
  };

  const pump = async () => {
    if (pumping) {
      return;
    }
    pumping = true;
    try {
      while (queue.length > 0) {
        const op = queue[0];
        if (!op) {
          break;
        }
        if (op.settled || now() >= op.deadline) {
          queue.shift();
          if (!op.settled) {
            settle(op);
            op.reject(timedOut());
          }
          continue;
        }
        clearIdle();
        if (fileConn?.dead()) {
          fileConn.worker.terminate();
          fileConn = null;
        }
        let conn = fileConn;
        if (!conn) {
          const next = connect(() => {
            if (fileConn === next) {
              fileConn = null;
              clearIdle();
            }
          });
          if (!next) {
            latched = "unsupported";
            queue.shift();
            settle(op);
            op.reject(new SyncWriterUnavailableError("unsupported"));
            continue;
          }
          const state = await next.ready;
          if (state !== "supported") {
            const error = unavailableFor(state);
            next.worker.terminate();
            queue.shift();
            if (!op.settled) {
              settle(op);
              op.reject(error);
            }
            continue;
          }
          if (op.settled) {
            next.worker.terminate();
            queue.shift();
            continue;
          }
          fileConn = next;
          conn = next;
        }
        queue.shift();
        op.posted = true;
        try {
          await conn.request(op.build, op.transfer);
          if (!op.settled) {
            settle(op);
            startFailures = 0;
            op.resolve();
          }
        } catch (error) {
          if (!op.settled) {
            settle(op);
            op.reject(error as Error);
          }
          if (fileConn === conn && conn.dead()) {
            fileConn = null;
          }
        }
      }
    } finally {
      pumping = false;
      scheduleIdle();
    }
  };

  const fileOp = (
    build: (id: number) => SyncWriterInMsg,
    transfer: Transferable[],
    bytes: number,
  ): Promise<void> =>
    new Promise<void>((resolve, reject) => {
      if (latched) {
        reject(new SyncWriterUnavailableError(latched));
        return;
      }
      const limit =
        fileOpBaseMs + Math.floor(bytes / SYNC_WRITER_FILE_OP_BYTES_PER_MS);
      const op: FileOp = {
        build,
        transfer,
        deadline: now() + limit,
        settled: false,
        posted: false,
        timer: null,
        resolve,
        reject,
      };
      op.timer = setTimeout(() => expire(op), limit);
      queue.push(op);
      void pump();
    });

  return {
    async open(path: string): Promise<ByteStream> {
      if (latched) {
        throw new SyncWriterUnavailableError(latched);
      }
      const conn = takeSpare() ?? connect();
      if (!conn) {
        latched = "unsupported";
        throw new SyncWriterUnavailableError("unsupported");
      }
      const state = await conn.ready;
      if (state !== "supported") {
        const error = unavailableFor(state);
        conn.worker.terminate();
        throw error;
      }
      const openTimeout = new Error(
        `full-quality recording writer open timed out after ${openTimeoutMs}ms`,
      );
      const openTimer = setTimeout(() => conn.fail(openTimeout), openTimeoutMs);
      try {
        await conn.request((id) => ({ type: "open", id, path }));
      } catch (error) {
        conn.worker.terminate();
        if (error === openTimeout) {
          // A hung createSyncAccessHandle() is a slow start: the worker is
          // gone, so fall back to createWritable() for this segment.
          noteStartFailure();
          throw new SyncWriterUnavailableError("failed", { cause: error });
        }
        throw error;
      } finally {
        clearTimeout(openTimer);
      }
      startFailures = 0;
      scheduleSpare();
      let end = 0;
      let closed = false;
      /** First write failure; later writes reject so no offset-less write leaves a hole. */
      let writeError: Error | null = null;
      return {
        async write(bytes: Uint8Array, offset?: number) {
          if (writeError) {
            throw writeError;
          }
          const at = offset ?? end;
          const buf = bytes.slice().buffer as ArrayBuffer;
          const done = conn.request(
            (id) => ({ type: "write", id, bytes: buf, offset: at }),
            [buf],
          );
          end = Math.max(end, at + bytes.byteLength);
          try {
            await done;
          } catch (error) {
            writeError ??= error as Error;
            throw error;
          }
        },
        async close() {
          if (closed) {
            return;
          }
          closed = true;
          try {
            await conn.request((id) => ({ type: "close", id }));
          } finally {
            conn.worker.terminate();
          }
        },
        abort() {
          conn.fail(
            new Error("The full-quality recording writer was aborted."),
          );
        },
      };
    },
    probe(path: string): Promise<void> {
      return fileOp((id) => ({ type: "probe", id, path }), [], 0).then(() =>
        scheduleSpare(),
      );
    },
    writeFile(path: string, bytes: Uint8Array): Promise<void> {
      const buf = bytes.slice().buffer as ArrayBuffer;
      return fileOp(
        (id) => ({ type: "writeFile", id, path, bytes: buf }),
        [buf],
        bytes.byteLength,
      );
    },
    rewriteHeader(
      path: string,
      header: Uint8Array,
      byteLength: number,
    ): Promise<void> {
      const buf = header.slice().buffer as ArrayBuffer;
      return fileOp(
        (id) => ({ type: "rewriteHeader", id, path, header: buf, byteLength }),
        [buf],
        header.byteLength,
      );
    },
  };
}

export function spawnKeeperSyncWorker(): SyncWriterWorker | null {
  if (typeof Worker === "undefined") {
    return null;
  }
  return new Worker(new URL("./syncWriter.worker.ts", import.meta.url), {
    type: "module",
    name: "sharecut-keeper-writer",
  }) as unknown as SyncWriterWorker;
}

let shared: SyncWriterClient | null = null;

export function sharedKeeperSyncWriter(): SyncWriterClient {
  shared ??= createSyncWriterClient(spawnKeeperSyncWorker);
  return shared;
}
