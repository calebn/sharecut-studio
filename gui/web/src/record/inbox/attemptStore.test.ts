import { IDBFactory } from "fake-indexeddb";
import { describe, expect, it, vi } from "vitest";
import {
  type AttemptStore,
  createAttemptStore,
  INBOX_DB_NAME,
  PRUNE_AFTER_MS,
  StoreBlockedError,
} from "./attemptStore";
import type { Snapshot } from "./broker";
import type { RefusalReason, RevocationKind } from "./policy";
import type { Frozen, Sealing } from "./records";
import { toHex, XWING_PK_LEN } from "./wire";

const KEY = "s/p/1/0/aa";

function bytes(value: number, length = 32): Uint8Array {
  return new Uint8Array(length).fill(value);
}

function frozen(headerByte: number, linkKey = "s/p/c1/k1"): Frozen {
  return {
    v: 1,
    capabilityId: "c1",
    linkKey,
    segmentKey: KEY,
    takeIndex: 1,
    segmentIndex: 0,
    kind: "keeper",
    takeRef: bytes(1, 16),
    envelopeId: bytes(2, 16),
    wavPath: "keeper/s/1/p/0.wav",
    fileSha256: bytes(3),
    wavByteLength: 1044,
    header: bytes(headerByte, 2452),
  };
}

const sealing: Sealing = {
  ck: bytes(9),
  manifest: bytes(8, 40),
  partSha256: [bytes(7)],
};

/** An attempt is only ever frozen under a link the store still holds. */
async function freeze(
  store: AttemptStore,
  header: number,
  replaces: string | null = null,
  linkKey = "s/p/c1/k1",
) {
  await store.openLink({
    key: linkKey,
    capabilityId: "c1",
    linkSecret: bytes(1),
    inboxPk: bytes(2, XWING_PK_LEN),
    recoveryPk: bytes(3, XWING_PK_LEN),
    sessionId: "s",
    participantId: "p",
    openedAtMs: 1,
  });
  return store.freeze(
    { frozen: frozen(header, linkKey), sealing },
    replaces,
    100,
  );
}

async function made(store: AttemptStore, header = 1) {
  const result = await freeze(store, header);
  if (!result.won) throw new Error("lost");
  return result.attempt;
}

/** A status that says the broker never reserved the header. */
function neverReserved(store: AttemptStore, hash: string) {
  return store.commit(hash, {
    type: "reply",
    reply: {
      kind: "ok",
      snapshot: { attempt: hash, state: null, next: { kind: "grant" } },
    },
    call: "status",
    sent: 1,
    linkSecret: bytes(1),
    atMs: 100,
  });
}

async function raw(factory: IDBFactory): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const open = factory.open(INBOX_DB_NAME);
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}

function two(): [AttemptStore, AttemptStore] {
  const factory = new IDBFactory();
  return [createAttemptStore(factory), createAttemptStore(factory)];
}

describe("what was last said of a link", () => {
  it("is the last answer stored that holds for the whole link", async () => {
    const [store, other] = two();
    const { headerHash } = await made(store);
    const said = async () => (await other.links())[0]?.said;
    const answer = async (next: Snapshot["next"], atMs: number) =>
      store.commit(headerHash, {
        type: "reply",
        reply: {
          kind: "ok",
          snapshot: { attempt: headerHash, state: null, next },
        },
        call: "status",
        sent: await store.stamp("s/p/c1/k1"),
        linkSecret: bytes(1),
        atMs,
      });
    const refused = (
      reason: RefusalReason,
      kind: RevocationKind | null = null,
    ) => ({ kind: "refused", reason, revocation: kind }) as const;
    expect(await said()).toBeUndefined();
    await answer(refused("expired"), 900);
    expect(await said()).toEqual(refused("expired"));
    /* Of one take, and named before the link is looked at. */
    await answer(refused("revoked", "consent"), 901);
    expect(await said()).toEqual(refused("expired"));
    /* The clock went back in between: what was stored last still counts. */
    await answer({ kind: "grant" }, 5);
    expect(await said()).toBeNull();
    await answer(refused("revoked", "link"), 6);
    expect(await said()).toEqual(refused("revoked", "link"));
    /* Opening the link again takes nothing back. */
    await store.openLink({
      key: "s/p/c1/k1",
      capabilityId: "c1",
      linkSecret: bytes(1),
      inboxPk: bytes(2, XWING_PK_LEN),
      recoveryPk: bytes(3, XWING_PK_LEN),
      sessionId: "s",
      participantId: "p",
      openedAtMs: 9,
    });
    expect(await said()).toEqual(refused("revoked", "link"));
  });
});

describe("the order of the replies", () => {
  it("is that of the calls, across tabs and a reload", async () => {
    const factory = new IDBFactory();
    const one = createAttemptStore(factory);
    const other = createAttemptStore(factory);
    const { headerHash } = await made(one);
    const key = "s/p/c1/k1";
    const answer = (
      store: AttemptStore,
      next: Snapshot["next"],
      sent: number,
    ) =>
      store.commit(headerHash, {
        type: "reply",
        reply: {
          kind: "ok",
          snapshot: { attempt: headerHash, state: null, next },
        },
        call: "status",
        sent,
        linkSecret: bytes(1),
        atMs: 100,
      });
    const next = async () => {
      const attempt = await one.get(headerHash);
      return attempt === "lost" ? attempt : attempt.last?.next;
    };
    const grant = { kind: "grant" } as const;
    const removed = {
      kind: "refused",
      reason: "revoked",
      revocation: "removed",
    } as const;
    const [early, late] = await Promise.all([one.stamp(key), other.stamp(key)]);
    expect(early).not.toBe(late);
    await answer(one, removed, early);
    /* Out at the same time in the other tab: it may well be the older one. */
    await answer(other, grant, late);
    expect(await next()).toEqual(removed);
    expect((await one.links())[0]?.said).toEqual(removed);
    /* A page opened later counts on, whatever its clock says. */
    const later = createAttemptStore(factory);
    const after = await later.stamp(key);
    expect(after).toBeGreaterThan(Math.max(early, late));
    await answer(later, grant, after);
    expect(await next()).toEqual(grant);
    expect((await one.links())[0]?.said).toBeNull();
  });
});

describe("freeze", () => {
  it("claims one attempt per segment across two connections", async () => {
    const [one, other] = two();
    const [a, b] = await Promise.all([freeze(one, 1), freeze(other, 2)]);
    const winner = a.won ? a : b;
    const loser = a.won ? b : a;
    if (!winner.won || loser.won) throw new Error("expected one winner");
    expect(loser.existing).toBe(winner.attempt.headerHash);
    expect([...(await one.currents())]).toEqual([
      [KEY, winner.attempt.headerHash],
    ]);
    expect(await other.all()).toHaveLength(1);
  });

  it("refuses a withdrawn take, whichever connection withdrew it", async () => {
    const [one, other] = two();
    const [, result] = await Promise.all([
      other.withdraw("s/p", 1, 100),
      freeze(one, 1),
    ]);
    expect(result).toEqual({ won: false, existing: null });
    expect(await one.all()).toEqual([]);
  });

  it("never leaves a content key beside a withdrawal", async () => {
    const [one, other] = two();
    await Promise.all([freeze(one, 1), other.withdraw("s/p", 1, 100)]);
    for (const attempt of await one.all()) {
      expect(attempt.sealing).toBeNull();
    }
  });

  it("takes over only while the stored record may still be replaced", async () => {
    const [one, other] = two();
    const first = await made(one);
    expect(await freeze(one, 2, first.headerHash, "s/p/c2/k2")).toMatchObject({
      won: false,
    });
    await neverReserved(other, first.headerHash);
    const next = await freeze(one, 3, first.headerHash, "s/p/c2/k2");
    expect(next.won).toBe(true);
    const stored = await one.get(first.headerHash);
    expect(stored).toMatchObject({ sealing: null, terminalAtMs: 100 });
    expect(await freeze(other, 4, first.headerHash, "s/p/c2/k2")).toMatchObject(
      { won: false },
    );
  });

  it("serves a restart request once", async () => {
    const [one, other] = two();
    const first = await made(one);
    await one.commit(first.headerHash, {
      type: "reply",
      reply: {
        kind: "ok",
        snapshot: {
          attempt: first.headerHash,
          state: { kind: "closed", cause: "damaged", detail: null },
          next: { kind: "grant" },
        },
      },
      call: "status",
      sent: 1,
      linkSecret: bytes(1),
      atMs: 100,
    });
    expect((await freeze(one, 2, first.headerHash)).won).toBe(false);
    await other.requestRestart("s/p", first.headerHash);
    await other.requestRestart("s/p", first.headerHash);
    expect((await one.requests("s/p")).restarts).toEqual([first.headerHash]);
    expect((await freeze(one, 2, first.headerHash)).won).toBe(true);
    expect((await one.requests("s/p")).restarts).toEqual([]);
  });

  it("replaces a record that fails its checksum", async () => {
    const factory = new IDBFactory();
    const store = createAttemptStore(factory);
    const first = await made(store);
    const db = await raw(factory);
    await new Promise<void>((resolve) => {
      const tx = db.transaction("attempts", "readwrite");
      tx.objectStore("attempts").put({
        ...first,
        frozen: { ...first.frozen, wavByteLength: 2000 },
      });
      tx.oncomplete = () => resolve();
    });
    db.close();
    expect(await store.get(first.headerHash)).toBe("lost");
    expect(await store.get(toHex(bytes(0)))).toBe("lost");
    expect(await store.all()).toEqual([]);
    expect((await freeze(store, 2, first.headerHash)).won).toBe(true);
  });
});

describe("the other transactions", () => {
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

  it("commits from two connections without losing either change", async () => {
    const [one, other] = two();
    const first = await made(one);
    await Promise.all([
      one.commit(first.headerHash, { type: "withdrawn" }),
      other.commit(first.headerHash, {
        type: "withdraw_confirmed",
        atMs: 5,
      }),
    ]);
    expect(await one.get(first.headerHash)).toMatchObject({
      sealing: null,
      terminalAtMs: 5,
    });
  });

  it("accepts only the row it is told, once", async () => {
    const store = createAttemptStore(new IDBFactory());
    const link = {
      capabilityId: "c1",
      linkSecret: bytes(1),
      inboxPk: bytes(2, XWING_PK_LEN),
      recoveryPk: bytes(3, XWING_PK_LEN),
      sessionId: "s",
      participantId: "p",
      openedAtMs: 1,
    };
    await store.openLink({ ...link, key: "s/p/c1/k1" });
    await store.openLink({ ...link, key: "s/p/c1/k2" });
    await store.accept("s/p/c1/k1", { textSha256: "t", atMs: 2 });
    await store.accept("s/p/c1/k1", { textSha256: "t", atMs: 9 });
    await store.openLink({ ...link, key: "s/p/c1/k1", openedAtMs: 7 });
    expect(await store.links()).toMatchObject([
      { key: "s/p/c1/k1", openedAtMs: 7, accepted: { atMs: 2 } },
      { key: "s/p/c1/k2", openedAtMs: 1, accepted: null },
    ]);
  });
});

describe("a link that was pruned while its file was hashed", () => {
  it("gets no attempt frozen under it", async () => {
    const store = createAttemptStore(new IDBFactory());
    const lost = await store.freeze({ frozen: frozen(1), sealing }, null, 100);
    expect(lost).toEqual({ won: false, existing: null });
    expect(await store.all()).toEqual([]);
  });
});

describe("a store that is not available", () => {
  it("is blocked, not empty, when an open fails", async () => {
    const failing = {
      open: () => {
        throw new DOMException("no", "InvalidStateError");
      },
    } as unknown as IDBFactory;
    const store = createAttemptStore(failing);
    await expect(store.get("x")).rejects.toBeInstanceOf(StoreBlockedError);
    await expect(store.all()).rejects.toBeInstanceOf(StoreBlockedError);
    await expect(store.currents()).rejects.toBeInstanceOf(StoreBlockedError);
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
    expect((await store.currents()).size).toBe(0);
  });
});

describe("pruning", () => {
  const files = (gone: string[], takes: string[] = []) => ({
    guest: "s/p",
    gone: new Set(gone),
    takes: new Set(takes),
  });

  it("drops an ended attempt only after its file is gone", async () => {
    const store = createAttemptStore(new IDBFactory());
    const link = {
      capabilityId: "c1",
      linkSecret: bytes(1),
      inboxPk: bytes(2, XWING_PK_LEN),
      recoveryPk: bytes(3, XWING_PK_LEN),
      sessionId: "s",
      participantId: "p",
      openedAtMs: 0,
    };
    await store.openLink({ ...link, key: "s/p/c1/k1" });
    await store.openLink({ ...link, key: "s/p/c2/k2" });
    await store.withdraw("s/p", 1, 0);
    await store.withdraw("s/p", 2, 0);
    const factoryNow = PRUNE_AFTER_MS * 3;
    await store.prune(factoryNow, files([], ["s/p/2"]));
    expect((await store.withdrawals()).map((w) => w.key)).toEqual(["s/p/2"]);
    expect(await store.links()).toEqual([]);
  });

  it("keeps the attempt, its link and its pointer until then", async () => {
    const store = createAttemptStore(new IDBFactory());
    await store.openLink({
      key: "s/p/c1/k1",
      capabilityId: "c1",
      linkSecret: bytes(1),
      inboxPk: bytes(2, XWING_PK_LEN),
      recoveryPk: bytes(3, XWING_PK_LEN),
      sessionId: "s",
      participantId: "p",
      openedAtMs: 0,
    });
    const first = await made(store);
    const later = 100 + PRUNE_AFTER_MS;
    await store.prune(later, files([first.headerHash]));
    expect(await store.all()).toHaveLength(1);
    await store.commit(first.headerHash, {
      type: "withdraw_confirmed",
      atMs: 100,
    });
    await store.prune(later - 1, files([first.headerHash]));
    await store.prune(later, files([]));
    expect(await store.all()).toHaveLength(1);
    expect(await store.links()).toHaveLength(1);
    await store.prune(later, files([first.headerHash]));
    expect(await store.all()).toEqual([]);
    expect(await store.links()).toEqual([]);
    expect((await store.currents()).size).toBe(0);
  });
});
