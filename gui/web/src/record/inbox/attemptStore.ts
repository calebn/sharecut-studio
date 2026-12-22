/**
 * The guest inbox's own IndexedDB database. `add()` on `current` gives atomic
 * create-if-absent across tabs with no lock. A blocked store is not a lost one:
 * only a successful read that finds nothing, or a failed checksum, is "lost".
 */

import { sha256 } from "@noble/hashes/sha2.js";
import type { Snapshot } from "./broker";
import type { Refused } from "./policy";
import type { Unusable } from "./scan";
import { concatBytes, type ManifestKind, toHex } from "./wire";

export const INBOX_DB_NAME = "sharecut-guest-inbox";
export const PRUNE_AFTER_MS = 30 * 86_400_000;

export type LinkRecord = {
  capabilityId: string;
  linkSecret: Uint8Array;
  inboxPk: Uint8Array;
  recoveryPk: Uint8Array;
  sessionId: string;
  participantId: string;
  accepted: { textSha256: string; atMs: number } | null;
  withdrawnTakes: number[];
  createdAtMs: number;
};

export type Frozen = {
  v: 1;
  capabilityId: string;
  /** `session/participant/take/segment/file_sha256`: the content, not a link. */
  segmentKey: string;
  takeIndex: number;
  segmentIndex: number;
  kind: ManifestKind;
  takeRef: Uint8Array;
  envelopeId: Uint8Array;
  wavPath: string;
  fileSha256: Uint8Array;
  wavByteLength: number;
  header: Uint8Array;
};

/** Secret, and dropped once nothing can be uploaded any more. */
export type Sealing = {
  ck: Uint8Array;
  manifest: Uint8Array;
  partSha256: Uint8Array[];
};

export type Mutable = {
  last: Snapshot | null;
  ended: Refused | "source_changed" | null;
  withdrawRequested: boolean;
  terminalAtMs: number | null;
};

export type Attempt = Mutable & {
  headerHash: string;
  frozen: Frozen;
  sealing: Sealing | null;
  checksum: string;
  rev: number;
};

export type Current = { headerHash: string; pruned: boolean };

/** What the sending tab knows that no attempt record says, for waiting tabs. */
export type SendingStatus = {
  failingSince: number | null;
  /** Refusals being waited out, by header hash. */
  held: Record<string, Refused>;
  unusable: Unusable[];
};

export type Freeze =
  | { won: true; attempt: Attempt }
  | { won: false; existing: string };

export class StoreBlockedError extends Error {
  constructor(options?: ErrorOptions) {
    super("the guest inbox database is not available right now", options);
    this.name = "StoreBlockedError";
  }
}

export type Change = Partial<Mutable & { sealing: Sealing | null }>;

export interface AttemptStore {
  putLink(link: LinkRecord): Promise<void>;
  links(): Promise<LinkRecord[]>;
  current(segmentKey: string): Promise<Current | null>;
  /** Writes the attempt and claims `current`, replacing it only if it still names `replaces`. */
  freeze(
    input: { frozen: Frozen; sealing: Sealing },
    replaces: string | null,
  ): Promise<Freeze>;
  get(headerHash: string): Promise<Attempt | "lost">;
  all(): Promise<Attempt[]>;
  /** False when the stored revision is no longer `expectedRev`. */
  write(attempt: Attempt, expectedRev: number): Promise<boolean>;
  /** Re-reads and retries on a revision conflict. */
  mutate(
    headerHash: string,
    change: (attempt: Attempt) => Change | null,
  ): Promise<Attempt | "lost">;
  prune(nowMs: number): Promise<void>;
  putStatus(key: string, status: SendingStatus): Promise<void>;
  status(key: string): Promise<SendingStatus | null>;
}

const STORES = ["links", "attempts", "current", "status"] as const;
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

export function createAttemptStore(
  factory: IDBFactory = indexedDB,
): AttemptStore {
  let opening: Promise<IDBDatabase> | null = null;

  const open = (): Promise<IDBDatabase> => {
    opening ??= new Promise<IDBDatabase>((resolve, reject) => {
      const request = factory.open(INBOX_DB_NAME, 1);
      request.onupgradeneeded = () => {
        const db = request.result;
        db.createObjectStore("links", { keyPath: "capabilityId" });
        db.createObjectStore("attempts", { keyPath: "headerHash" });
        db.createObjectStore("current", { keyPath: "segmentKey" });
        db.createObjectStore("status");
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => {
          db.close();
          opening = null;
        };
        resolve(db);
      };
      request.onerror = () => reject(request.error);
      request.onblocked = () => reject(new Error("open blocked"));
    });
    opening.catch(() => {
      opening = null;
    });
    return opening;
  };

  /** Runs `body` in one transaction and resolves once it has committed. */
  async function run<T>(
    mode: IDBTransactionMode,
    names: readonly StoreName[],
    body: (
      store: (name: StoreName) => IDBObjectStore,
      done: (value: T) => void,
    ) => void,
  ): Promise<T> {
    try {
      const db = await open();
      return await new Promise<T>((resolve, reject) => {
        const tx =
          mode === "readwrite"
            ? db.transaction([...names], mode, { durability: "strict" })
            : db.transaction([...names], mode);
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
      const request = query(store(name));
      request.onsuccess = () => done(request.result as T);
    });
  }

  const get = async (headerHash: string): Promise<Attempt | "lost"> => {
    const found = await read<unknown>("attempts", (s) => s.get(headerHash));
    return intact(found) ? found : "lost";
  };

  const write = (attempt: Attempt, expectedRev: number): Promise<boolean> =>
    run<boolean>("readwrite", ["attempts"], (store, done) => {
      const attempts = store("attempts");
      const request = attempts.get(attempt.headerHash);
      request.onsuccess = () => {
        const stored = request.result as Attempt | undefined;
        if (stored?.rev !== expectedRev) {
          done(false);
          return;
        }
        attempts.put({
          ...attempt,
          rev: expectedRev + 1,
          checksum: checksumOf(attempt.frozen, attempt.sealing),
        });
        done(true);
      };
    });

  const current = async (segmentKey: string): Promise<Current | null> => {
    const found = await read<Current | undefined>("current", (s) =>
      s.get(segmentKey),
    );
    return found
      ? { headerHash: found.headerHash, pruned: found.pruned }
      : null;
  };

  return {
    putLink: (link) =>
      run<void>("readwrite", ["links"], (store) => {
        store("links").put(link);
      }),
    links: () => read<LinkRecord[]>("links", (s) => s.getAll()),
    current,
    get,
    write,
    putStatus: (key, status) =>
      run<void>("readwrite", ["status"], (store) => {
        store("status").put(status, key);
      }),
    status: async (key) =>
      (await read<SendingStatus | undefined>("status", (s) => s.get(key))) ??
      null,
    async freeze({ frozen, sealing }, replaces) {
      const headerHash = toHex(sha256(concatBytes(frozen.header)));
      const attempt: Attempt = {
        headerHash,
        frozen,
        sealing,
        checksum: checksumOf(frozen, sealing),
        rev: 0,
        last: null,
        ended: null,
        withdrawRequested: false,
        terminalAtMs: null,
      };
      let taken = false;
      try {
        await run<void>("readwrite", ["attempts", "current"], (store) => {
          const pointers = store("current");
          const request = pointers.get(frozen.segmentKey);
          request.onsuccess = () => {
            const held = request.result as Current | undefined;
            const entry = {
              segmentKey: frozen.segmentKey,
              headerHash,
              pruned: false,
            };
            const replacing =
              replaces !== null && held?.headerHash === replaces;
            const claim = replacing ? pointers.put(entry) : pointers.add(entry);
            claim.onerror = () => {
              taken = claim.error?.name === "ConstraintError";
            };
            claim.onsuccess = () => {
              store("attempts").put(attempt);
            };
          };
          request.onerror = () => undefined;
        });
      } catch (error) {
        if (!taken) throw error;
        const winner = await current(frozen.segmentKey);
        if (!winner) throw error;
        return { won: false, existing: winner.headerHash };
      }
      return { won: true, attempt };
    },
    async all() {
      const found = await read<unknown[]>("attempts", (s) => s.getAll());
      return found.filter(intact);
    },
    async mutate(headerHash, change) {
      for (;;) {
        const attempt = await get(headerHash);
        if (attempt === "lost") return attempt;
        const patch = change(attempt);
        if (!patch) return attempt;
        const next = { ...attempt, ...patch };
        if (await write(next, attempt.rev)) {
          return {
            ...next,
            rev: attempt.rev + 1,
            checksum: checksumOf(next.frozen, next.sealing),
          };
        }
      }
    },
    async prune(nowMs) {
      await run<void>("readwrite", STORES, (store) => {
        const attempts = store("attempts");
        const all = attempts.getAll();
        all.onsuccess = () => {
          const kept = new Set<string>();
          for (const attempt of all.result as Attempt[]) {
            const ended = attempt.terminalAtMs;
            if (ended === null || nowMs - ended < PRUNE_AFTER_MS) {
              kept.add(attempt.frozen?.capabilityId);
              continue;
            }
            attempts.delete(attempt.headerHash);
            const pointers = store("current");
            const held = pointers.get(attempt.frozen.segmentKey);
            held.onsuccess = () => {
              const entry = held.result as Current | undefined;
              if (entry?.headerHash === attempt.headerHash) {
                pointers.put({ ...entry, pruned: true });
              }
            };
          }
          const links = store("links").getAll();
          links.onsuccess = () => {
            for (const link of links.result as LinkRecord[]) {
              if (
                !kept.has(link.capabilityId) &&
                nowMs - link.createdAtMs >= PRUNE_AFTER_MS
              ) {
                store("links").delete(link.capabilityId);
              }
            }
          };
        };
      });
    },
  };
}
