import { afterEach, describe, expect, it, vi } from "vitest";
import { at, first, last } from "../../test/at";
import {
  createSyncWriterClient,
  SYNC_WRITER_OPEN_TIMEOUT_MS,
  SYNC_WRITER_READY_TIMEOUT_MS,
  type SyncWriterClient,
  type SyncWriterClientOptions,
} from "./syncWriterClient";
import type { SyncWriterWorker } from "./syncWriterConn";
import {
  type SyncWriterInMsg,
  type SyncWriterOutMsg,
  SyncWriterUnavailableError,
} from "./syncWriterProtocol";

type Posted = { msg: SyncWriterInMsg; transfer?: Transferable[] };

function fakeWorker() {
  const posted: Posted[] = [];
  const terminate = vi.fn<() => void>();
  const worker: SyncWriterWorker & { emit(m: SyncWriterOutMsg): void } = {
    postMessage: (msg, transfer) => {
      posted.push({ msg, transfer });
    },
    terminate,
    onmessage: null,
    onerror: null,
    onmessageerror: null,
    emit(m) {
      worker.onmessage?.({ data: m } as MessageEvent<SyncWriterOutMsg>);
    },
  };
  return { worker, posted, terminate };
}

const tick = () => vi.advanceTimersByTimeAsync(0);

async function openReady() {
  const f = fakeWorker();
  const client = createSyncWriterClient(() => f.worker);
  const p = client.open("a.wav");
  f.worker.emit({ type: "ready", supported: true });
  await tick();
  f.worker.emit({ type: "result", id: 1 });
  return { ...f, client, stream: await p };
}

afterEach(() => vi.useRealTimers());

describe("createSyncWriterClient", () => {
  it("waits for ready, posts open and resolves a stream", async () => {
    vi.useFakeTimers();
    const { worker, posted, stream } = await openReady();
    expect(first(posted).msg).toEqual({ type: "open", id: 1, path: "a.wav" });
    const write = stream.write(new Uint8Array([5]), 0);
    worker.emit({ type: "result", id: 2 });
    await write;
    const close = stream.close();
    worker.emit({ type: "result", id: 3 });
    await close;
    expect(posted.map((p) => p.msg.type)).toEqual(["open", "write", "close"]);
  });

  it("writes a copy at explicit and appended offsets", async () => {
    vi.useFakeTimers();
    const { worker, posted, stream } = await openReady();
    const data = new Uint8Array([1, 2, 3, 4]);
    const w1 = stream.write(data, 44);
    worker.emit({ type: "result", id: 2 });
    await w1;
    expect(Array.from(data)).toEqual([1, 2, 3, 4]);
    const second = at(posted, 1);
    expect(second.msg).toMatchObject({ type: "write", offset: 44 });
    expect(second.transfer).toEqual([
      (second.msg as { bytes: ArrayBuffer }).bytes,
    ]);
    const w2 = stream.write(new Uint8Array(2));
    worker.emit({ type: "result", id: 3 });
    await w2;
    expect(at(posted, 2).msg).toMatchObject({ type: "write", offset: 48 });
  });

  it("closes once and terminates", async () => {
    vi.useFakeTimers();
    const { worker, posted, stream, terminate } = await openReady();
    const c = stream.close();
    worker.emit({ type: "result", id: 2 });
    await c;
    expect(at(posted, 1).msg.type).toBe("close");
    expect(terminate).toHaveBeenCalledTimes(1);
    await stream.close();
    expect(posted).toHaveLength(2);
  });

  it("marks unsupported and does not respawn", async () => {
    vi.useFakeTimers();
    const f = fakeWorker();
    const spawn = vi.fn(() => f.worker);
    const client = createSyncWriterClient(spawn);
    const assertion = expect(client.open("a.wav")).rejects.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    f.worker.emit({ type: "ready", supported: false });
    await assertion;
    await expect(client.open("b.wav")).rejects.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    expect(spawn).toHaveBeenCalledTimes(1);
  });

  it("is unavailable when spawn returns null or throws", async () => {
    await expect(
      createSyncWriterClient(() => null).open("a"),
    ).rejects.toBeInstanceOf(SyncWriterUnavailableError);
    await expect(
      createSyncWriterClient(() => {
        throw new Error("csp");
      }).open("a"),
    ).rejects.toBeInstanceOf(SyncWriterUnavailableError);
  });

  it("falls back per segment on a slow start and latches after repeated ones", async () => {
    vi.useFakeTimers();
    const spawn = vi.fn(() => fakeWorker().worker);
    const client = createSyncWriterClient(spawn, {
      canFallBack: () => true,
    });
    for (const name of ["a", "b"]) {
      const assertion = expect(client.open(name)).rejects.toBeInstanceOf(
        SyncWriterUnavailableError,
      );
      await vi.advanceTimersByTimeAsync(SYNC_WRITER_READY_TIMEOUT_MS);
      await assertion;
    }
    expect(spawn).toHaveBeenCalledTimes(2);
    await expect(client.open("c")).rejects.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    expect(spawn).toHaveBeenCalledTimes(2);
  });

  it("treats an error before ready as a per-segment fallback", async () => {
    vi.useFakeTimers();
    const f = fakeWorker();
    const spawn = vi.fn(() => f.worker);
    const client = createSyncWriterClient(spawn);
    const assertion = expect(client.open("a")).rejects.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    f.worker.onerror?.(new Event("error"));
    await assertion;
    void client.open("b").catch(() => undefined);
    expect(spawn).toHaveBeenCalledTimes(2);
  });

  it("rejects writes and close at once after the worker dies post-ready", async () => {
    vi.useFakeTimers();
    const { worker, posted, stream } = await openReady();
    worker.onerror?.(new Event("error"));
    await expect(stream.write(new Uint8Array(2))).rejects.toThrow(
      "stopped unexpectedly",
    );
    await expect(stream.close()).rejects.toThrow("stopped unexpectedly");
    expect(posted).toHaveLength(1);
  });

  it("abort terminates the worker and rejects an in-flight close", async () => {
    vi.useFakeTimers();
    const { stream, terminate } = await openReady();
    const c = stream.close();
    await stream.abort?.();
    await expect(c).rejects.toThrow("aborted");
    expect(terminate).toHaveBeenCalled();
  });

  it("latches after repeated open timeouts", async () => {
    vi.useFakeTimers();
    const spawn = vi.fn(() => fakeWorker());
    const workers: ReturnType<typeof fakeWorker>[] = [];
    const client = createSyncWriterClient(
      () => {
        const f = spawn();
        workers.push(f);
        return f.worker;
      },
      { openTimeoutMs: 50, canFallBack: () => true },
    );
    for (const name of ["a", "b"]) {
      const p = client.open(name);
      last(workers).worker.emit({
        type: "ready",
        supported: true,
      });
      await tick();
      const assertion = expect(p).rejects.toBeInstanceOf(
        SyncWriterUnavailableError,
      );
      await vi.advanceTimersByTimeAsync(50);
      await assertion;
    }
    await expect(client.open("c")).rejects.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    expect(spawn).toHaveBeenCalledTimes(2);
  });

  it("a successful open resets the start-failure count", async () => {
    vi.useFakeTimers();
    const spawn = vi.fn(() => fakeWorker());
    const workers: ReturnType<typeof fakeWorker>[] = [];
    const client = createSyncWriterClient(
      () => {
        const f = spawn();
        workers.push(f);
        return f.worker;
      },
      { openTimeoutMs: 50 },
    );
    const lastWorker = () => last(workers).worker;
    const hang = async (name: string) => {
      const p = client.open(name);
      lastWorker().emit({ type: "ready", supported: true });
      await tick();
      const assertion = expect(p).rejects.toBeInstanceOf(
        SyncWriterUnavailableError,
      );
      await vi.advanceTimersByTimeAsync(50);
      await assertion;
    };
    await hang("a");
    const ok = client.open("b");
    lastWorker().emit({ type: "ready", supported: true });
    await tick();
    lastWorker().emit({ type: "result", id: 1 });
    await ok;
    await hang("c");
    void client.open("d").catch(() => undefined);
    expect(spawn).toHaveBeenCalledTimes(4);
  });

  it("falls back when an open hangs and terminates the worker", async () => {
    vi.useFakeTimers();
    const f = fakeWorker();
    const client = createSyncWriterClient(() => f.worker, {
      openTimeoutMs: 50,
    });
    const p = client.open("a");
    f.worker.emit({ type: "ready", supported: true });
    await tick();
    const assertion = expect(p).rejects.toSatisfy(
      (e: unknown) =>
        e instanceof SyncWriterUnavailableError &&
        /open timed out after 50ms/.test(String((e.cause as Error).message)),
    );
    await vi.advanceTimersByTimeAsync(50);
    await assertion;
    expect(f.terminate).toHaveBeenCalled();
  });

  it("fails closed after a write error so later offset-less writes cannot leave a hole", async () => {
    vi.useFakeTimers();
    const { worker, posted, stream } = await openReady();
    const w = stream.write(new Uint8Array(4), 44);
    worker.emit({ type: "error", id: 2, name: "Error", message: "short" });
    await expect(w).rejects.toThrow("short");
    await expect(stream.write(new Uint8Array(2))).rejects.toThrow("short");
    expect(posted).toHaveLength(2);
  });

  it("fails pending writes when the worker dies after ready", async () => {
    vi.useFakeTimers();
    const { worker, stream, terminate } = await openReady();
    const assertion = expect(stream.write(new Uint8Array(2))).rejects.toThrow(
      "stopped unexpectedly",
    );
    worker.onerror?.(new Event("error"));
    await assertion;
    expect(terminate).toHaveBeenCalled();
  });

  it("surfaces an open error without marking the client unavailable", async () => {
    vi.useFakeTimers();
    const f = fakeWorker();
    const g = fakeWorker();
    const spawn = vi
      .fn()
      .mockReturnValueOnce(f.worker)
      .mockReturnValue(g.worker);
    const client = createSyncWriterClient(spawn);
    const assertion = expect(client.open("a")).rejects.toMatchObject({
      name: "NoModificationAllowedError",
    });
    f.worker.emit({ type: "ready", supported: true });
    await tick();
    f.worker.emit({
      type: "error",
      id: 1,
      name: "NoModificationAllowedError",
      message: "locked",
    });
    await assertion;
    expect(f.terminate).toHaveBeenCalled();
    void client.open("b").catch(() => undefined);
    expect(spawn).toHaveBeenCalledTimes(2);
  });
});

type FileOpClient = SyncWriterClient & {
  probe(path: string): Promise<void>;
  writeFile(path: string, bytes: Uint8Array): Promise<void>;
  rewriteHeader(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void>;
};

function pool() {
  const workers: ReturnType<typeof fakeWorker>[] = [];
  const spawn = vi.fn(() => {
    const f = fakeWorker();
    workers.push(f);
    return f.worker;
  });
  return { workers, spawn };
}

function clientWith(
  spawn: () => SyncWriterWorker | null,
  options: Record<string, unknown> = {},
) {
  return createSyncWriterClient(
    spawn,
    options as SyncWriterClientOptions,
  ) as FileOpClient;
}

const ready = async (f: ReturnType<typeof fakeWorker>) => {
  f.worker.emit({ type: "ready", supported: true });
  await tick();
};

const ack = (f: ReturnType<typeof fakeWorker>) =>
  f.worker.emit({ type: "result", id: last(posts(f)).id });

const posts = (f: ReturnType<typeof fakeWorker>) =>
  f.posted.map((p) => p.msg as unknown as { type: string; id: number });

describe("sync writer deadlines and latching", () => {
  it("keeps ready plus open below the five second session bound", () => {
    expect(
      SYNC_WRITER_READY_TIMEOUT_MS + SYNC_WRITER_OPEN_TIMEOUT_MS,
    ).toBeLessThan(5_000);
  });

  it("canFallBack=false never latches after repeated slow starts", async () => {
    vi.useFakeTimers();
    const { spawn } = pool();
    const client = clientWith(spawn, { canFallBack: () => false });
    for (const name of ["a", "b", "c", "d"]) {
      const assertion = expect(client.open(name)).rejects.toBeInstanceOf(
        SyncWriterUnavailableError,
      );
      await vi.advanceTimersByTimeAsync(SYNC_WRITER_READY_TIMEOUT_MS);
      await assertion;
    }
    expect(spawn).toHaveBeenCalledTimes(4);
  });

  it("canFallBack=false never latches after repeated open timeouts", async () => {
    vi.useFakeTimers();
    const { spawn, workers } = pool();
    const client = clientWith(spawn, {
      canFallBack: () => false,
      openTimeoutMs: 50,
    });
    for (const name of ["a", "b", "c"]) {
      const p = client.open(name);
      await ready(last(workers));
      const assertion = expect(p).rejects.toBeInstanceOf(
        SyncWriterUnavailableError,
      );
      await vi.advanceTimersByTimeAsync(50);
      await assertion;
    }
    expect(spawn).toHaveBeenCalledTimes(3);
  });

  it("canFallBack=true still latches after two slow starts", async () => {
    vi.useFakeTimers();
    const { spawn } = pool();
    const client = clientWith(spawn, { canFallBack: () => true });
    for (const name of ["a", "b"]) {
      const assertion = expect(client.open(name)).rejects.toBeInstanceOf(
        SyncWriterUnavailableError,
      );
      await vi.advanceTimersByTimeAsync(SYNC_WRITER_READY_TIMEOUT_MS);
      await assertion;
    }
    await expect(client.open("c")).rejects.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    expect(spawn).toHaveBeenCalledTimes(2);
  });

  it.each([
    [true, 2],
    [false, 3],
  ])(
    "by default latches after two slow starts only when createWritable is %s on the prototype",
    async (writable, spawns) => {
      vi.useFakeTimers();
      vi.stubGlobal("FileSystemFileHandle", {
        prototype: writable ? { createWritable: () => null } : {},
      });
      try {
        const { spawn } = pool();
        const client = clientWith(spawn);
        for (const name of ["a", "b", "c"]) {
          const assertion = expect(client.open(name)).rejects.toBeInstanceOf(
            SyncWriterUnavailableError,
          );
          await vi.advanceTimersByTimeAsync(SYNC_WRITER_READY_TIMEOUT_MS);
          await assertion;
        }
        expect(spawn).toHaveBeenCalledTimes(spawns);
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  it("an unsupported worker latches even without a fallback", async () => {
    vi.useFakeTimers();
    const { spawn, workers } = pool();
    const client = clientWith(spawn, { canFallBack: () => false });
    const assertion = expect(client.open("a")).rejects.toMatchObject({
      reason: "unsupported",
    });
    last(workers).worker.emit({ type: "ready", supported: false });
    await assertion;
    await expect(client.open("b")).rejects.toMatchObject({
      reason: "unsupported",
    });
    expect(spawn).toHaveBeenCalledTimes(1);
  });

  it("a slow start is a failed, not an unsupported, writer", async () => {
    vi.useFakeTimers();
    const { spawn } = pool();
    const client = clientWith(spawn, { canFallBack: () => false });
    const assertion = expect(client.open("a")).rejects.toMatchObject({
      reason: "failed",
    });
    await vi.advanceTimersByTimeAsync(SYNC_WRITER_READY_TIMEOUT_MS);
    await assertion;
  });
});

describe("sync writer file operations", () => {
  it("transfers a copy of the bytes and keeps the caller's array usable", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn);
    const bytes = new Uint8Array([1, 2, 3]);
    const p = client.writeFile("a/0.json", bytes);
    await ready(first(workers));
    const posted = first(first(workers).posted);
    expect(posted.msg).toMatchObject({ type: "writeFile", path: "a/0.json" });
    expect(posted.transfer).toEqual([
      (posted.msg as unknown as { bytes: ArrayBuffer }).bytes,
    ]);
    expect(bytes.byteLength).toBe(3);
    ack(first(workers));
    await p;
  });

  it("uses one lazily started worker and runs operations one at a time", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn);
    expect(spawn).not.toHaveBeenCalled();
    const a = client.writeFile("a", new Uint8Array(1));
    const b = client.rewriteHeader("w", new Uint8Array(44), 60);
    await ready(first(workers));
    expect(spawn).toHaveBeenCalledTimes(1);
    expect(posts(first(workers)).map((m) => m.type)).toEqual(["writeFile"]);
    ack(first(workers));
    await a;
    await tick();
    expect(posts(first(workers)).map((m) => m.type)).toEqual([
      "writeFile",
      "rewriteHeader",
    ]);
    ack(first(workers));
    await b;
    expect(spawn).toHaveBeenCalledTimes(1);
  });

  it("measures the deadline from the call, including the ready wait", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn, {
      fileOpBaseMs: 100,
      now: () => Date.now(),
    });
    const assertion = expect(
      client.writeFile("a", new Uint8Array(1)),
    ).rejects.toThrow(/timed out/);
    await vi.advanceTimersByTimeAsync(100);
    await assertion;
    expect(workers.flatMap((w) => w.posted)).toHaveLength(0);
    expect(spawn).toHaveBeenCalled();
  });

  it("does not post an operation that expired while queued", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn, {
      fileOpBaseMs: 100,
      now: () => Date.now(),
    });
    const a = client.writeFile("a", new Uint8Array(1));
    const b = client.writeFile("b", new Uint8Array(1));
    const results = Promise.allSettled([a, b]);
    await ready(first(workers));
    await vi.advanceTimersByTimeAsync(100);
    const [ra, rb] = await results;
    expect(ra?.status).toBe("rejected");
    expect(rb?.status).toBe("rejected");
    expect(String((rb as PromiseRejectedResult).reason)).toMatch(/timed out/);
    expect(
      workers.flatMap((w) => posts(w)).filter((m) => m.type === "writeFile"),
    ).toHaveLength(1);
  });

  it("an operation timeout terminates the worker, is not Unavailable and the queue continues on a fresh worker", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn, {
      fileOpBaseMs: 100,
      now: () => Date.now(),
    });
    const a = client.writeFile("a", new Uint8Array(1));
    const aAssertion = a.then(
      () => null,
      (error: unknown) => error,
    );
    await ready(first(workers));
    await vi.advanceTimersByTimeAsync(50);
    const b = client.writeFile("b", new Uint8Array(1));
    await vi.advanceTimersByTimeAsync(50);
    const error = await aAssertion;
    expect(error).toBeInstanceOf(Error);
    expect(error).not.toBeInstanceOf(SyncWriterUnavailableError);
    expect((error as Error).name).toBe("KeeperStorageTimeoutError");
    expect(first(workers).terminate).toHaveBeenCalled();
    expect(spawn).toHaveBeenCalledTimes(2);
    await ready(at(workers, 1));
    expect(posts(at(workers, 1)).map((m) => m.type)).toEqual(["writeFile"]);
    ack(at(workers, 1));
    await b;
  });

  it("terminates the file worker after it has been idle", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn, { fileIdleMs: 1_000 });
    const p = client.probe("p");
    await ready(first(workers));
    ack(first(workers));
    await p;
    expect(first(workers).terminate).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(first(workers).terminate).toHaveBeenCalled();
    const next = client.probe("p2");
    await tick();
    expect(spawn.mock.calls.length).toBeGreaterThanOrEqual(2);
    void next.catch(() => undefined);
  });

  it("never posts a queued operation whose deadline passed while another held the worker", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn, {
      fileOpBaseMs: 100,
      now: () => Date.now(),
    });
    const a = client.writeFile("a", new Uint8Array(1_000_000));
    await ready(first(workers));
    const b = client.writeFile("b", new Uint8Array(1)).then(
      () => null,
      (error: unknown) => error,
    );
    await vi.advanceTimersByTimeAsync(150);
    expect((await b) as Error).toMatchObject({
      name: "KeeperStorageTimeoutError",
    });
    ack(first(workers));
    await a;
    await tick();
    expect(spawn).toHaveBeenCalledTimes(1);
    expect(workers.flatMap((w) => w.posted).map((p) => p.msg)).toEqual([
      expect.objectContaining({ type: "writeFile", path: "a" }),
    ]);
  });

  it("replaces a file worker that died while idle", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn);
    const initial = client.writeFile("a", new Uint8Array(1));
    await ready(first(workers));
    ack(first(workers));
    await initial;
    first(workers).worker.onerror?.(new Event("error"));
    const second = client.writeFile("b", new Uint8Array(1));
    await tick();
    expect(spawn).toHaveBeenCalledTimes(2);
    await ready(at(workers, 1));
    expect(posts(at(workers, 1))).toEqual([
      expect.objectContaining({ type: "writeFile", path: "b" }),
    ]);
    ack(at(workers, 1));
    await expect(second).resolves.toBeUndefined();
  });

  it("a worker crash during an operation rejects it without Unavailable", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn);
    const p = client.writeFile("a", new Uint8Array(1));
    const assertion = expect(p).rejects.not.toBeInstanceOf(
      SyncWriterUnavailableError,
    );
    await ready(first(workers));
    first(workers).worker.onerror?.(new Event("error"));
    await assertion;
    expect(first(workers).terminate).toHaveBeenCalled();
  });

  it("surfaces a worker error reply with its name", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn);
    const p = client.writeFile("a", new Uint8Array(1));
    const assertion = expect(p).rejects.toMatchObject({
      name: "QuotaExceededError",
    });
    await ready(first(workers));
    first(workers).worker.emit({
      type: "error",
      id: 1,
      name: "QuotaExceededError",
      message: "full",
    });
    await assertion;
  });

  it("a worker that cannot start rejects with a failed Unavailable error", async () => {
    vi.useFakeTimers();
    const { spawn } = pool();
    const client = clientWith(spawn, { canFallBack: () => true });
    const assertion = expect(
      client.writeFile("a", new Uint8Array(1)),
    ).rejects.toMatchObject({
      name: "SyncWriterUnavailableError",
      reason: "failed",
    });
    await vi.advanceTimersByTimeAsync(SYNC_WRITER_READY_TIMEOUT_MS);
    await assertion;
  });
});

describe("sync writer warm spare", () => {
  it("opens on the spare started after a successful probe without waiting for ready", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn);
    const probe = client.probe("p");
    await ready(first(workers));
    ack(first(workers));
    await probe;
    await tick();
    expect(spawn).toHaveBeenCalledTimes(2);
    await ready(at(workers, 1));
    const opening = client.open("a.wav");
    await tick();
    expect(spawn).toHaveBeenCalledTimes(2);
    expect(posts(at(workers, 1))).toEqual([
      expect.objectContaining({ type: "open" }),
    ]);
    ack(at(workers, 1));
    await opening;
    await tick();
    expect(spawn).toHaveBeenCalledTimes(3);
  });

  it("a spare that errors is discarded and does not count as a start failure", async () => {
    vi.useFakeTimers();
    const { workers, spawn } = pool();
    const client = clientWith(spawn, { canFallBack: () => true });
    const probe = client.probe("p");
    await ready(first(workers));
    ack(first(workers));
    await probe;
    await tick();
    await ready(at(workers, 1));
    at(workers, 1).worker.onerror?.(new Event("error"));
    await tick();
    const before = spawn.mock.calls.length;
    const opening = client.open("a.wav");
    await ready(last(workers));
    expect(spawn.mock.calls.length).toBeGreaterThan(before);
    ack(last(workers));
    const stream = await opening;
    const write = stream.write(new Uint8Array([1]), 0);
    ack(last(workers));
    await write;
    expect(posts(last(workers)).map((m) => m.type)).toEqual(["open", "write"]);
  });
});
