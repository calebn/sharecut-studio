/**
 * The guest inbox's own IndexedDB database: records and transactions only. Every
 * change to an attempt is `reduce` inside one `readwrite` transaction. A blocked
 * store is not a lost one: only a successful read that finds nothing, or a
 * failed checksum, is "lost".
 */

import { sha256 } from "@noble/hashes/sha2.js";
import type {
  Attempt,
  Frozen,
  LinkRecord,
  Requests,
  Sealing,
  SendingStatus,
  Withdrawal,
} from "./records";
import {
  type AttemptEvent,
  linkReplied,
  type ReplyEvent,
  reduce,
} from "./reduce";
import { mayReplace } from "./renewal";
import { concatBytes, toHex } from "./wire";

export const INBOX_DB_NAME = "sharecut-guest-inbox";
export const PRUNE_AFTER_MS = 30 * 86_400_000;

export type Freeze =
  | { won: true; attempt: Attempt }
  /** `existing` is the attempt in force, or null when the take is withdrawn. */
  | { won: false; existing: string | null };

export type StoreEvent =
  Exclude<AttemptEvent, ReplyEvent> | Omit<ReplyEvent, "heard">;

/** What only the file system knows, for pruning. */
export type FileFacts = {
  /** The guest whose files were listed; only its withdrawals can be judged. */
  guest: string;
  /** Attempts whose WAV is cleanly not found. */
  gone: ReadonlySet<string>;
  /** Withdrawal keys of takes that still have a local file. */
  takes: ReadonlySet<string>;
};

export class StoreBlockedError extends Error {
  constructor(options?: ErrorOptions) {
    super("the guest inbox database is not available right now", options);
    this.name = "StoreBlockedError";
  }
}

export interface AttemptStore {
  /** Adds the link, or only moves `openedAtMs` when its row is already there. */
  openLink(link: Omit<LinkRecord, "accepted">): Promise<void>;
  /** Counts a call about to go out under the link. Its reply carries this. */
  stamp(linkKey: string): Promise<number>;
  accept(
    linkKey: string,
    acceptance: NonNullable<LinkRecord["accepted"]>,
  ): Promise<void>;
  links(): Promise<LinkRecord[]>;
  currents(): Promise<ReadonlyMap<string, string>>;
  /**
   * Writes the attempt and claims `current`. It takes over only from
   * `replaces`, and only while the stored record may still be replaced.
   */
  freeze(
    input: { frozen: Frozen; sealing: Sealing },
    replaces: string | null,
    nowMs: number,
  ): Promise<Freeze>;
  get(headerHash: string): Promise<Attempt | "lost">;
  all(): Promise<Attempt[]>;
  /** A reply is stamped as heard here, in the order the replies are stored. */
  commit(headerHash: string, event: StoreEvent): Promise<Attempt | "lost">;
  /** Records the withdrawal and drops the content key of every attempt of it. */
  withdraw(guest: string, takeIndex: number, nowMs: number): Promise<void>;
  withdrawals(): Promise<Withdrawal[]>;
  confirmWithdrawal(key: string, linkKey: string): Promise<void>;
  requests(guest: string): Promise<Requests>;
  requestTryNow(guest: string): Promise<void>;
  requestRestart(guest: string, headerHash: string): Promise<void>;
  prune(nowMs: number, files: FileFacts): Promise<void>;
  putStatus(guest: string, status: SendingStatus): Promise<void>;
  status(guest: string): Promise<SendingStatus | null>;
}

export function withdrawalKey(guest: string, takeIndex: number): string {
  return `${guest}/${takeIndex}`;
}

/** `session/participant`, the prefix of every segment key of one guest. */
export function guestOf(segmentKey: string): string {
  return segmentKey.split("/", 2).join("/");
}

const STORES = [
  "links",
  "attempts",
  "current",
  "withdrawals",
  "requests",
  "status",
] as const;
type StoreName = (typeof STORES)[number];

function canonical(value: unknown): unknown {
  if (value instanceof Uint8Array) return toHex(value);
  if (Array.isArray(value)) return value.map(canonical);
  if (typeof value !== "object" || value === null) return value;
  return Object.fromEntries(
    Object.entries(value)
      .sort(([a], [b]) => (a < b ? -1 : 1))
      .map(([key, item]) => [key, canonical(item)]),
  );
}

function checksumOf(frozen: Frozen, sealing: Sealing | null): string {
  const text = JSON.stringify(canonical({ frozen, sealing }));
  return toHex(sha256(concatBytes(new TextEncoder().encode(text))));
}

function intact(value: unknown): value is Attempt {
  const attempt = value as Attempt | undefined;
  return (
    attempt?.frozen !== undefined &&
    attempt.checksum === checksumOf(attempt.frozen, attempt.sealing)
  );
}

function sealed(attempt: Attempt): Attempt {
  return { ...attempt, checksum: checksumOf(attempt.frozen, attempt.sealing) };
}

const NO_REQUESTS: Requests = { tryNowSeq: 0, restarts: [] };

type Tx = (name: StoreName) => IDBObjectStore;

function each<T>(request: IDBRequest, then: (value: T) => void): void {
  request.onsuccess = () => then(request.result as T);
}

/** Applies `event` to one stored attempt inside the caller's transaction. */
function apply(
  attempts: IDBObjectStore,
  stored: Attempt,
  event: AttemptEvent,
): Attempt {
  const next = reduce(stored, event);
  if (next === stored) return stored;
  const written = sealed(next);
  attempts.put(written);
  return written;
}

export function createAttemptStore(
  factory: IDBFactory = indexedDB,
): AttemptStore {
  let opening: Promise<IDBDatabase> | null = null;

  const open = (): Promise<IDBDatabase> => {
    if (opening) return opening;
    const attempt = new Promise<IDBDatabase>((resolve, reject) => {
      const request = factory.open(INBOX_DB_NAME, 1);
      request.onupgradeneeded = () => {
        const db = request.result;
        db.createObjectStore("links", { keyPath: "key" });
        db.createObjectStore("attempts", { keyPath: "headerHash" });
        db.createObjectStore("current", { keyPath: "segmentKey" });
        db.createObjectStore("withdrawals", { keyPath: "key" });
        db.createObjectStore("requests");
        db.createObjectStore("status");
      };
      request.onsuccess = () => {
        const db = request.result;
        const forget = () => {
          if (opening === attempt) opening = null;
        };
        db.onversionchange = () => {
          db.close();
          forget();
        };
        db.onclose = forget;
        resolve(db);
      };
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("open blocked"));
    });
    opening = attempt;
    attempt.catch(() => {
      if (opening === attempt) opening = null;
    });
    return attempt;
  };

  /** A connection the browser closed throws on the next transaction. */
  async function begin(
    mode: IDBTransactionMode,
    names: readonly StoreName[],
  ): Promise<IDBTransaction> {
    const start = (db: IDBDatabase) =>
      mode === "readwrite"
        ? db.transaction([...names], mode, { durability: "strict" })
        : db.transaction([...names], mode);
    const db = await open();
    try {
      return start(db);
    } catch (error) {
      if ((error as DOMException).name !== "InvalidStateError") throw error;
      opening = null;
      return start(await open());
    }
  }

  /** Runs `body` in one transaction and resolves once it has committed. */
  async function run<T>(
    mode: IDBTransactionMode,
    names: readonly StoreName[],
    body: (store: Tx, done: (value: T) => void) => void,
  ): Promise<T> {
    try {
      const tx = await begin(mode, names);
      return await new Promise<T>((resolve, reject) => {
        let result: T;
        tx.oncomplete = () => resolve(result);
        tx.onabort = () => reject(tx.error ?? new Error("aborted"));
        try {
          body(
            (name) => tx.objectStore(name),
            (value) => {
              result = value;
            },
          );
        } catch (error) {
          tx.abort();
          reject(error);
        }
      });
    } catch (error) {
      throw new StoreBlockedError({ cause: error });
    }
  }

  function read<T>(
    name: StoreName,
    query: (store: IDBObjectStore) => IDBRequest,
  ): Promise<T> {
    return run<T>("readonly", [name], (store, done) => {
      each<T>(query(store(name)), done);
    });
  }

  function change<T>(
    name: StoreName,
    key: IDBValidKey,
    next: (value: T | undefined) => T | null,
    keyed = false,
  ): Promise<void> {
    return run<void>("readwrite", [name], (store) => {
      const records = store(name);
      each<T | undefined>(records.get(key), (value) => {
        const written = next(value);
        if (written !== null) records.put(written, keyed ? key : undefined);
      });
    });
  }

  return {
    openLink: (link) =>
      change<LinkRecord>("links", link.key, (held) =>
        held
          ? { ...held, openedAtMs: link.openedAtMs }
          : { ...link, accepted: null },
      ),
    accept: (linkKey, acceptance) =>
      change<LinkRecord>("links", linkKey, (held) =>
        held && !held.accepted ? { ...held, accepted: acceptance } : null,
      ),
    stamp: (linkKey) =>
      run<number>("readwrite", ["links"], (store, done) => {
        const links = store("links");
        each<LinkRecord | undefined>(links.get(linkKey), (link) => {
          const calls = (link?.calls ?? 0) + 1;
          if (link) links.put({ ...link, calls });
          done(calls);
        });
      }),
    links: () => read<LinkRecord[]>("links", (s) => s.getAll()),
    async currents() {
      const found = await read<{ segmentKey: string; headerHash: string }[]>(
        "current",
        (s) => s.getAll(),
      );
      return new Map(
        found.map((entry) => [entry.segmentKey, entry.headerHash]),
      );
    },
    async freeze({ frozen, sealing }, replaces, nowMs) {
      const headerHash = toHex(sha256(concatBytes(frozen.header)));
      const attempt = sealed({
        headerHash,
        frozen,
        sealing,
        checksum: "",
        last: null,
        ended: null,
        refused: null,
        proven: false,
        terminalAtMs: null,
        unstagedAtMs: nowMs,
      });
      const guest = guestOf(frozen.segmentKey);
      return run<Freeze>(
        "readwrite",
        ["links", "attempts", "current", "withdrawals", "requests"],
        (store, done) => {
          const attempts = store("attempts");
          const pointers = store("current");
          const key = withdrawalKey(guest, frozen.takeIndex);
          /* Pruned while this was hashed: an attempt under it would have no row. */
          each<number>(store("links").count(frozen.linkKey), (linked) => {
            if (!linked) {
              done({ won: false, existing: null });
              return;
            }
            each<Withdrawal | undefined>(
              store("withdrawals").get(key),
              (withdrawn) => {
                if (withdrawn) {
                  done({ won: false, existing: null });
                  return;
                }
                each<{ headerHash: string } | undefined>(
                  pointers.get(frozen.segmentKey),
                  (held) => {
                    const claim = () => {
                      pointers.put({
                        segmentKey: frozen.segmentKey,
                        headerHash,
                      });
                      attempts.put(attempt);
                      done({ won: true, attempt });
                    };
                    if (!held) {
                      claim();
                      return;
                    }
                    const lose = () =>
                      done({ won: false, existing: held.headerHash });
                    if (held.headerHash !== replaces) {
                      lose();
                      return;
                    }
                    const requests = store("requests");
                    each<Requests | undefined>(requests.get(guest), (asked) => {
                      each<unknown>(attempts.get(held.headerHash), (stored) => {
                        if (!intact(stored)) {
                          attempts.delete(held.headerHash);
                          claim();
                          return;
                        }
                        const restarts = asked?.restarts ?? [];
                        const restart = restarts.includes(held.headerHash);
                        if (!mayReplace(stored, frozen.linkKey, restart)) {
                          lose();
                          return;
                        }
                        if (restart && asked) {
                          requests.put(
                            {
                              ...asked,
                              restarts: restarts.filter(
                                (hash) => hash !== held.headerHash,
                              ),
                            },
                            guest,
                          );
                        }
                        apply(attempts, stored, {
                          type: "superseded",
                          atMs: nowMs,
                        });
                        claim();
                      });
                    });
                  },
                );
              },
            );
          });
        },
      );
    },
    async get(headerHash) {
      const found = await read<unknown>("attempts", (s) => s.get(headerHash));
      return intact(found) ? found : "lost";
    },
    async all() {
      const found = await read<unknown[]>("attempts", (s) => s.getAll());
      return found.filter(intact);
    },
    commit: (headerHash, event) =>
      run<Attempt | "lost">(
        "readwrite",
        ["links", "attempts"],
        (store, done) => {
          const attempts = store("attempts");
          each<unknown>(attempts.get(headerHash), (stored) => {
            if (!intact(stored)) {
              done("lost");
              return;
            }
            if (event.type !== "reply") {
              done(apply(attempts, stored, event));
              return;
            }
            const links = store("links");
            const { linkKey } = stored.frozen;
            each<LinkRecord | undefined>(links.get(linkKey), (link) => {
              const heard = Math.max(link?.calls ?? 0, event.sent) + 1;
              const reply = { ...event, heard };
              done(apply(attempts, stored, reply));
              if (link)
                links.put({ ...linkReplied(link, reply), calls: heard });
            });
          });
        },
      ),
    withdraw: (guest, takeIndex, nowMs) =>
      run<void>(
        "readwrite",
        ["attempts", "current", "withdrawals"],
        (store) => {
          const withdrawals = store("withdrawals");
          const key = withdrawalKey(guest, takeIndex);
          each<Withdrawal | undefined>(withdrawals.get(key), (held) => {
            if (!held) withdrawals.put({ key, atMs: nowMs, confirmed: [] });
          });
          const attempts = store("attempts");
          each<unknown[]>(attempts.getAll(), (all) => {
            for (const stored of all.filter(intact)) {
              const { segmentKey, takeIndex: take } = stored.frozen;
              if (take === takeIndex && guestOf(segmentKey) === guest) {
                apply(attempts, stored, { type: "withdrawn" });
              }
            }
          });
          /* A damaged record still holds a content key. */
          each<{ segmentKey: string; headerHash: string }[]>(
            store("current").getAll(),
            (pointers) => {
              const prefix = `${guest}/${takeIndex}/`;
              for (const { segmentKey, headerHash } of pointers) {
                if (!segmentKey.startsWith(prefix)) continue;
                each<unknown>(attempts.get(headerHash), (stored) => {
                  if (!intact(stored)) attempts.delete(headerHash);
                });
              }
            },
          );
        },
      ),
    withdrawals: () => read<Withdrawal[]>("withdrawals", (s) => s.getAll()),
    confirmWithdrawal: (key, linkKey) =>
      change<Withdrawal>("withdrawals", key, (held) =>
        held && !held.confirmed.includes(linkKey)
          ? { ...held, confirmed: [...held.confirmed, linkKey] }
          : null,
      ),
    async requests(guest) {
      const found = await read<Requests | undefined>("requests", (s) =>
        s.get(guest),
      );
      return found ?? NO_REQUESTS;
    },
    requestTryNow: (guest) =>
      change<Requests>(
        "requests",
        guest,
        (held = NO_REQUESTS) => ({ ...held, tryNowSeq: held.tryNowSeq + 1 }),
        true,
      ),
    requestRestart: (guest, headerHash) =>
      change<Requests>(
        "requests",
        guest,
        (held = NO_REQUESTS) =>
          held.restarts.includes(headerHash)
            ? null
            : { ...held, restarts: [...held.restarts, headerHash] },
        true,
      ),
    putStatus: (guest, status) =>
      run<void>("readwrite", ["status"], (store) => {
        store("status").put(status, guest);
      }),
    status: async (guest) =>
      (await read<SendingStatus | undefined>("status", (s) => s.get(guest))) ??
      null,
    prune: (nowMs, files) =>
      run<void>("readwrite", STORES, (store) => {
        const attempts = store("attempts");
        each<unknown[]>(attempts.getAll(), (found) => {
          const all = found.filter(intact);
          const links = new Set<string>();
          const takes = new Set(files.takes);
          for (const attempt of all) {
            const ended = attempt.terminalAtMs;
            const { segmentKey, takeIndex, linkKey } = attempt.frozen;
            const drop =
              ended !== null &&
              nowMs - ended >= PRUNE_AFTER_MS &&
              files.gone.has(attempt.headerHash);
            if (!drop) {
              links.add(linkKey);
              takes.add(withdrawalKey(guestOf(segmentKey), takeIndex));
              continue;
            }
            attempts.delete(attempt.headerHash);
            const pointers = store("current");
            each<{ headerHash: string } | undefined>(
              pointers.get(segmentKey),
              (held) => {
                if (held?.headerHash === attempt.headerHash) {
                  pointers.delete(segmentKey);
                }
              },
            );
          }
          const linkStore = store("links");
          each<LinkRecord[]>(linkStore.getAll(), (rows) => {
            for (const link of rows) {
              const inForce = rows.every(
                (other) =>
                  other.sessionId !== link.sessionId ||
                  other.participantId !== link.participantId ||
                  (other.accepted?.atMs ?? -1) <= (link.accepted?.atMs ?? -1),
              );
              const old = nowMs - link.openedAtMs >= PRUNE_AFTER_MS;
              if (old && !links.has(link.key) && !(link.accepted && inForce)) {
                linkStore.delete(link.key);
              }
            }
          });
          const withdrawals = store("withdrawals");
          each<Withdrawal[]>(withdrawals.getAll(), (rows) => {
            for (const { key, atMs } of rows) {
              /* A recent one may be for a file this device has yet to write. */
              const judged = key.startsWith(`${files.guest}/`);
              if (judged && !takes.has(key) && nowMs - atMs >= PRUNE_AFTER_MS) {
                withdrawals.delete(key);
              }
            }
          });
        });
      }),
  };
}
