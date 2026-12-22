import { IDBFactory } from "fake-indexeddb";
import { describe, expect, it, vi } from "vitest";
import {
  type AttemptStore,
  createAttemptStore,
  type Frozen,
  INBOX_DB_NAME,
  PRUNE_AFTER_MS,
  type Sealing,
  StoreBlockedError,
} from "./attemptStore";
import { toHex } from "./wire";

function bytes(value: number, length = 32): Uint8Array {
  return new Uint8Array(length).fill(value);
}

function frozen(headerByte: number, segmentKey = "s/p/1/0/aa"): Frozen {
  return {
    v: 1,
    capabilityId: "c1",
    segmentKey,
    takeIndex: 1,
    segmentIndex: 0,
    kind: "keeper",
    takeRef: bytes(1, 16),
    envelopeId: bytes(2, 16),
    wavPath: "keeper/s/1/p/0.wav",
    fileSha256: bytes(3),
    wavByteLength: 1044,
    header: bytes(headerByte, 276),
  };
}

const sealing: Sealing = {
  ck: bytes(9),
  manifest: bytes(8, 40),
  partSha256: [bytes(7)],
};

async function freeze(
  store: AttemptStore,
  header: number,
  replaces: string | null = null,
) {
  return store.freeze({ frozen: frozen(header), sealing }, replaces);
}

async function raw(factory: IDBFactory): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const open = factory.open(INBOX_DB_NAME);
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}

describe("the attempt store", () => {
  it("freezes one attempt per segment across two connections", async () => {
    const factory = new IDBFactory();
    const one = createAttemptStore(factory);
    const two = createAttemptStore(factory);
    const [a, b] = await Promise.all([freeze(one, 1), freeze(two, 2)]);
    expect([a.won, b.won].sort((x, y) => Number(x) - Number(y))).toEqual([
      false,
      true,
    ]);
    const winner = a.won ? a : b;
    const loser = a.won ? b : a;
    if (!winner.won || loser.won) throw new Error("expected one winner");
    expect(loser.existing).toBe(winner.attempt.headerHash);
    expect(await one.current("s/p/1/0/aa")).toEqual({
      headerHash: winner.attempt.headerHash,
      pruned: false,
    });
    expect(await two.all()).toHaveLength(1);
  });

  it("replaces only the attempt it was told ended", async () => {
    const store = createAttemptStore(new IDBFactory());
    const first = await freeze(store, 1);
    if (!first.won) throw new Error("lost");
    const stale = await freeze(store, 2, "not-the-current-one");
    expect(stale.won).toBe(false);
    const next = await freeze(store, 3, first.attempt.headerHash);
    expect(next.won).toBe(true);
    expect(await store.all()).toHaveLength(2);
  });

  it("asks for strict durability", async () => {
    const store = createAttemptStore(new IDBFactory());
    const { IDBDatabase: FDBDatabase } = await import("fake-indexeddb");
    const spy = vi.spyOn(FDBDatabase.prototype, "transaction");
    await freeze(store, 1);
    const writes = spy.mock.calls.filter(([, mode]) => mode === "readwrite");
    expect(writes.length).toBeGreaterThan(0);
    for (const call of writes) {
      expect(call[2]).toEqual({ durability: "strict" });
    }
    spy.mockRestore();
  });

  it("refuses a write against a stale revision and retries a mutation", async () => {
    const factory = new IDBFactory();
    const one = createAttemptStore(factory);
    const two = createAttemptStore(factory);
    const made = await freeze(one, 1);
    if (!made.won) throw new Error("lost");
    const hash = made.attempt.headerHash;
    await two.mutate(hash, () => ({ withdrawRequested: true }));
    expect(await one.write(made.attempt, made.attempt.rev)).toBe(false);
    const after = await one.mutate(hash, () => ({ terminalAtMs: 5 }));
    expect(after).toMatchObject({
      withdrawRequested: true,
      terminalAtMs: 5,
      rev: 2,
    });
  });

  it("reports a corrupt checksum as lost, not as blocked", async () => {
    const factory = new IDBFactory();
    const store = createAttemptStore(factory);
    const made = await freeze(store, 1);
    if (!made.won) throw new Error("lost");
    const db = await raw(factory);
    await new Promise<void>((resolve) => {
      const tx = db.transaction("attempts", "readwrite");
      tx.objectStore("attempts").put({
        ...made.attempt,
        frozen: { ...made.attempt.frozen, wavByteLength: 2000 },
      });
      tx.oncomplete = () => resolve();
    });
    db.close();
    expect(await store.get(made.attempt.headerHash)).toBe("lost");
    expect(await store.get(toHex(bytes(0)))).toBe("lost");
    expect(await store.all()).toEqual([]);
  });

  it("is blocked, not empty, when a read or an open fails", async () => {
    const failing = {
      open: () => {
        throw new DOMException("no", "InvalidStateError");
      },
    } as unknown as IDBFactory;
    const store = createAttemptStore(failing);
    await expect(store.get("x")).rejects.toBeInstanceOf(StoreBlockedError);
    await expect(store.all()).rejects.toBeInstanceOf(StoreBlockedError);
    await expect(store.current("x")).rejects.toBeInstanceOf(StoreBlockedError);
  });

  it("commits nothing when a write is refused for quota", async () => {
    const factory = new IDBFactory();
    const store = createAttemptStore(factory);
    await store.all();
    const { IDBObjectStore } = await import("fake-indexeddb");
    const spy = vi
      .spyOn(IDBObjectStore.prototype, "put")
      .mockImplementation(() => {
        throw new DOMException("full", "QuotaExceededError");
      });
    await expect(freeze(store, 1)).rejects.toBeInstanceOf(StoreBlockedError);
    spy.mockRestore();
    expect(await store.all()).toEqual([]);
    expect(await store.current("s/p/1/0/aa")).toBeNull();
  });

  it("commits nothing when a transaction aborts", async () => {
    const factory = new IDBFactory();
    const store = createAttemptStore(factory);
    await store.all();
    const { IDBObjectStore } = await import("fake-indexeddb");
    const original = Object.getOwnPropertyDescriptor(
      IDBObjectStore.prototype,
      "put",
    )?.value as IDBObjectStore["put"];
    const spy = vi
      .spyOn(IDBObjectStore.prototype, "put")
      .mockImplementation(function abortAfter(this: IDBObjectStore, ...args) {
        const request = original.apply(this, args);
        this.transaction.abort();
        return request;
      });
    await expect(freeze(store, 1)).rejects.toBeInstanceOf(StoreBlockedError);
    spy.mockRestore();
    expect(await store.all()).toEqual([]);
  });

  it("prunes only ended attempts, and links nobody uses", async () => {
    const store = createAttemptStore(new IDBFactory());
    const link = {
      linkSecret: bytes(1),
      inboxPk: bytes(2),
      recoveryPk: bytes(3),
      sessionId: "s",
      participantId: "p_1",
      accepted: null,
      withdrawnTakes: [],
      createdAtMs: 0,
    };
    await store.putLink({ ...link, capabilityId: "c1" });
    await store.putLink({ ...link, capabilityId: "c2" });
    const made = await freeze(store, 1);
    if (!made.won) throw new Error("lost");
    await store.prune(PRUNE_AFTER_MS * 3);
    expect(await store.all()).toHaveLength(1);
    expect((await store.links()).map((l) => l.capabilityId)).toEqual(["c1"]);
    await store.mutate(made.attempt.headerHash, () => ({ terminalAtMs: 100 }));
    await store.prune(100 + PRUNE_AFTER_MS - 1);
    expect(await store.all()).toHaveLength(1);
    await store.prune(100 + PRUNE_AFTER_MS);
    expect(await store.all()).toEqual([]);
    expect(await store.links()).toEqual([]);
    expect(await store.current("s/p/1/0/aa")).toEqual({
      headerHash: made.attempt.headerHash,
      pruned: true,
    });
  });
});
