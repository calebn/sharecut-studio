import {
  idbGet,
  idbSet,
  idbTransactionFailure,
  openDb,
  STORE,
} from "../../state/idbKv";
import { clearOutbox } from "../../state/outboxStore";
import { isLinkEnded } from "../../utils/linkEnded";
import type {
  OfflineSnapshot,
  RecordParticipantLease,
} from "./offlineStoreTypes";

function snapKey(token: string): string {
  return `snap:${token}`;
}

function recordParticipantKey(token: string): string {
  return `record:${token}:participant`;
}

/** Snapshot writes that have begun, per link, so ending the link can wait for them. */
const snapshotWrites = new Map<string, Set<Promise<unknown>>>();

function trackSnapshotWrite<T>(token: string, write: Promise<T>): Promise<T> {
  const open = snapshotWrites.get(token) ?? new Set<Promise<unknown>>();
  snapshotWrites.set(token, open);
  const settled = write.then(
    () => undefined,
    () => undefined,
  );
  open.add(settled);
  void settled.then(() => {
    open.delete(settled);
    if (open.size === 0) snapshotWrites.delete(token);
  });
  return write;
}

export function saveOfflineSnapshot(
  token: string,
  snapshot: OfflineSnapshot,
): Promise<void> {
  // A link that ended keeps no saved copy: nothing may bring it back.
  if (isLinkEnded(token)) return Promise.resolve();
  return trackSnapshotWrite(token, idbSet(snapKey(token), snapshot));
}

/**
 * The link ended: let the writes that had already begun finish, then delete the
 * saved copy and the kept and returned posts, whose words the cover has already
 * handed back. Never rejects; a failed delete leaves them for the dead-link
 * answer to clear on the next open.
 */
export async function retireOfflineSnapshot(token: string): Promise<void> {
  try {
    while (snapshotWrites.has(token)) {
      await Promise.all([...(snapshotWrites.get(token) ?? [])]);
    }
    await Promise.all([clearOfflineSnapshot(token), clearOutbox(token)]);
  } catch {
    // Nothing more can be done for a store that will not answer.
  }
}

export async function loadOfflineSnapshot(
  token: string,
): Promise<OfflineSnapshot | undefined> {
  return idbGet<OfflineSnapshot>(snapKey(token));
}

export async function clearOfflineSnapshot(token: string): Promise<void> {
  if (typeof indexedDB === "undefined") {
    return;
  }
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).delete(snapKey(token));
      tx.oncomplete = () => resolve();
      tx.onabort = () =>
        reject(tx.error ?? new Error("IndexedDB transaction aborted"));
      tx.onerror = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

/** Merge patch into the existing offline snapshot (keeps prior project/manifest). */
export async function mergeOfflineSnapshot(
  token: string,
  patch: Omit<Partial<OfflineSnapshot>, "saved_at">,
  {
    matchesSavedProject,
  }: { matchesSavedProject?: (project: unknown) => boolean } = {},
): Promise<boolean> {
  if (isLinkEnded(token)) return false;
  return trackSnapshotWrite(
    token,
    (async () => {
      const db = await openDb();
      try {
        return await new Promise<boolean>((resolve, reject) => {
          let written = false;
          const tx = db.transaction(STORE, "readwrite");
          const store = tx.objectStore(STORE);
          const key = snapKey(token);
          const read = store.get(key);
          read.onsuccess = () => {
            if (isLinkEnded(token)) return;
            const previous = read.result as OfflineSnapshot | undefined;
            if (
              matchesSavedProject &&
              previous?.project !== undefined &&
              !matchesSavedProject(previous.project)
            )
              return;
            try {
              store.put(
                {
                  ...previous,
                  ...patch,
                  // The playback path can seed a copy, but a prior live snapshot owns its project and date.
                  ...(matchesSavedProject && previous?.project !== undefined
                    ? { project: previous.project }
                    : {}),
                  saved_at: matchesSavedProject
                    ? (previous?.saved_at ?? 0)
                    : Date.now(),
                },
                key,
              );
              written = true;
            } catch (error) {
              // put throws at once when the device is full; an error out of this callback would be uncaught.
              reject(error);
              try {
                tx.abort();
              } catch {}
            }
          };
          tx.oncomplete = () => resolve(written);
          tx.onabort = () =>
            reject(tx.error ?? new Error("IndexedDB transaction aborted"));
          tx.onerror = (event) => reject(idbTransactionFailure(event, tx));
        });
      } finally {
        db.close();
      }
    })(),
  );
}

export async function saveRecordParticipant(
  token: string,
  value: RecordParticipantLease,
): Promise<void> {
  await idbSet(recordParticipantKey(token), value);
}

export async function loadRecordParticipant(
  token: string,
): Promise<RecordParticipantLease | undefined> {
  return idbGet<RecordParticipantLease>(recordParticipantKey(token));
}

export async function clearRecordParticipant(token: string): Promise<void> {
  if (typeof indexedDB === "undefined") {
    return;
  }
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    tx.objectStore(STORE).delete(recordParticipantKey(token));
    tx.oncomplete = () => {
      db.close();
      resolve();
    };
    tx.onabort = () => {
      db.close();
      reject(tx.error ?? new Error("IndexedDB transaction aborted"));
    };
    tx.onerror = () => {
      db.close();
      reject(tx.error);
    };
  });
}
