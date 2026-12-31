/** Minimal IndexedDB helpers for offline snapshot + command queue. */

import {
  idbGet,
  idbSet,
  openDb,
  STORE,
  updateStoredList,
} from "../../state/idbKv";
import {
  reportStorageFailure,
  reportStorageOk,
} from "../../state/storageHealth";
import {
  type DismissalResult,
  type OfflineAttentionData,
  type OfflineConflict,
  type OfflineSnapshot,
  outcomeIdentity,
  parseCommandList,
  parseConflictList,
  parseQueuedCommand,
  type QueueAdmission,
  type QueuedCommand,
  type RecordParticipantLease,
  roomToneWaitingIds,
} from "./offlineStoreTypes";
import { chainQueuedEnvelopeBaseline } from "./queuedEnvelopeBaseline";
import { chainQueuedTextBaseline } from "./queuedTextBaseline";

export {
  clearOfflineSnapshot,
  clearRecordParticipant,
  loadOfflineSnapshot,
  loadRecordParticipant,
  mergeOfflineSnapshot,
  retireOfflineSnapshot,
  saveOfflineSnapshot,
  saveRecordParticipant,
} from "./offlineSnapshotStore";
export type {
  DismissalResult,
  OfflineAttentionData,
  OfflineConflict,
  OfflineSnapshot,
  QueueAdmission,
  QueuedCommand,
  RecordParticipantLease,
};

function queueKey(token: string): string {
  return `queue:${token}`;
}

function hostQueueKey(projectPath: string): string {
  return `host-queue:${projectPath}`;
}

function conflictKey(token: string): string {
  return `conflicts:${token}`;
}

function hostConflictKey(projectPath: string): string {
  return `host-conflicts:${projectPath}`;
}

const hostQueueLocks = new Map<string, Promise<void>>();

async function withHostQueueLock<T>(
  projectPath: string,
  action: () => Promise<T>,
): Promise<T> {
  const previous = hostQueueLocks.get(projectPath) ?? Promise.resolve();
  let release!: () => void;
  const current = new Promise<void>((resolve) => {
    release = resolve;
  });
  const chain = previous.then(() => current);
  hostQueueLocks.set(projectPath, chain);
  await previous;
  try {
    return await action();
  } finally {
    release();
    if (hostQueueLocks.get(projectPath) === chain) {
      hostQueueLocks.delete(projectPath);
    }
  }
}

async function readOfflineAttention(
  queueKeyValue: string,
  conflictKeyValue: string,
): Promise<OfflineAttentionData> {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readonly");
      const store = tx.objectStore(STORE);
      const queueRequest = store.get(queueKeyValue);
      const conflictRequest = store.get(conflictKeyValue);
      let queue: QueuedCommand[] | undefined;
      let conflicts: OfflineConflict[] | undefined;
      const finish = () => {
        if (queue === undefined || conflicts === undefined) return;
        const waiting = roomToneWaitingIds(queue);
        resolve({
          pending: queue.length,
          conflicts,
          queuedCommandIds: queue.map((row) => row.command_id),
          ...(waiting.length ? { waitingEditIds: waiting } : {}),
        });
      };
      queueRequest.onsuccess = () => {
        try {
          queue = parseCommandList(queueRequest.result);
          finish();
        } catch (error) {
          reject(error);
        }
      };
      conflictRequest.onsuccess = () => {
        try {
          conflicts = parseConflictList(conflictRequest.result);
          finish();
        } catch (error) {
          reject(error);
        }
      };
      tx.onabort = () =>
        reject(tx.error ?? new Error("IndexedDB transaction aborted"));
      tx.onerror = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

function rewriteQueueAndConflicts<Result>(
  queueKeyValue: string,
  conflictKeyValue: string,
  rewrite: (
    queue: QueuedCommand[],
    conflicts: OfflineConflict[],
  ) => {
    queue: QueuedCommand[];
    conflicts: OfflineConflict[];
    result: Result;
  },
): Promise<Result> {
  return openDb().then(
    (db) =>
      new Promise<Result>((resolve, reject) => {
        const tx = db.transaction(STORE, "readwrite");
        const store = tx.objectStore(STORE);
        const queueRequest = store.get(queueKeyValue);
        const conflictRequest = store.get(conflictKeyValue);
        let queue: QueuedCommand[] | undefined;
        let conflicts: OfflineConflict[] | undefined;
        let settled: { result: Result } | undefined;
        let written = false;
        const write = () => {
          if (written || queue === undefined || conflicts === undefined) return;
          written = true;
          const next = rewrite(queue, conflicts);
          settled = { result: next.result };
          try {
            store.put(parseCommandList(next.queue), queueKeyValue);
            store.put(parseConflictList(next.conflicts), conflictKeyValue);
          } catch (error) {
            reject(error);
            tx.abort();
          }
        };
        queueRequest.onsuccess = () => {
          try {
            queue = parseCommandList(queueRequest.result);
            write();
          } catch (error) {
            reject(error);
            tx.abort();
          }
        };
        conflictRequest.onsuccess = () => {
          try {
            conflicts = parseConflictList(conflictRequest.result);
            write();
          } catch (error) {
            reject(error);
            tx.abort();
          }
        };
        tx.oncomplete = () => {
          db.close();
          if (settled === undefined) {
            reject(
              new Error("IndexedDB transaction completed without a write"),
            );
          } else {
            resolve(settled.result);
          }
        };
        tx.onabort = () => {
          db.close();
          reject(tx.error ?? new Error("IndexedDB transaction aborted"));
        };
        tx.onerror = () => {
          db.close();
          reject(tx.error);
        };
      }),
  );
}

function settleOfflineOutcome(
  queueKeyValue: string,
  conflictKeyValue: string,
  commandId: string,
  outcome: OfflineConflict | null,
  removeFromQueue: boolean,
): Promise<void> {
  return rewriteQueueAndConflicts(
    queueKeyValue,
    conflictKeyValue,
    (queue, conflicts) => {
      const nextQueue = removeFromQueue
        ? queue.filter((command) => command.command_id !== commandId)
        : queue;
      const previous = conflicts.find(
        (conflict) => conflict.command.command_id === commandId,
      );
      const nextConflicts = conflicts.filter(
        (conflict) => conflict.command.command_id !== commandId,
      );
      if (outcome) {
        const keepsDismissal =
          previous?.dismissed &&
          previous.command.client_id === outcome.command.client_id &&
          previous.command.client_seq === outcome.command.client_seq &&
          previous.kind === outcome.kind &&
          previous.recovery === outcome.recovery &&
          (outcomeIdentity(previous) === outcomeIdentity(outcome) ||
            (outcome.kind === "unknown" &&
              outcome.recovery === "inspect-history"));
        nextConflicts.push(
          keepsDismissal ? { ...outcome, dismissed: true } : outcome,
        );
      }
      return { queue: nextQueue, conflicts: nextConflicts, result: undefined };
    },
  );
}

function updateHostQueue<Result>(
  projectPath: string,
  update: (queue: QueuedCommand[]) => {
    queue: QueuedCommand[];
    result: Result;
  },
  onPersistenceFailure?: () => void,
): Promise<Result> {
  return updateStoredList<QueuedCommand, Result>(
    hostQueueKey(projectPath),
    parseCommandList,
    (queue) => {
      const next = update(queue);
      return { items: next.queue, result: next.result };
    },
    onPersistenceFailure,
  );
}

export async function loadCommandQueue(
  token: string,
): Promise<QueuedCommand[]> {
  return parseCommandList(await idbGet<unknown>(queueKey(token)));
}

export async function saveCommandQueue(
  token: string,
  queue: QueuedCommand[],
): Promise<void> {
  await idbSet(queueKey(token), parseCommandList(queue));
}

/**
 * The one admission rule for both queues: append `cmd`, or keep the row that
 * already has its `command_id` where it stands. A replay re-admits the row it
 * is sending, and neither rewriting it nor moving it to the tail may reorder it
 * behind later edits if the pass stops there. `hadPredecessor` tells a live
 * send whether older rows are queued ahead.
 */
function admitCommand(
  queue: QueuedCommand[],
  cmd: QueuedCommand,
  append: (queue: QueuedCommand[], cmd: QueuedCommand) => QueuedCommand,
): { items: QueuedCommand[]; result: QueueAdmission } {
  const index = queue.findIndex((item) => item.command_id === cmd.command_id);
  if (index >= 0) {
    return {
      items: queue,
      result: { persisted: true, hadPredecessor: index > 0 },
    };
  }
  return {
    items: [...queue, append(queue, cmd)],
    result: { persisted: true, hadPredecessor: queue.length > 0 },
  };
}

export async function enqueueCommand(
  token: string,
  cmd: QueuedCommand,
): Promise<QueueAdmission> {
  cmd = parseQueuedCommand(cmd);
  if (typeof indexedDB === "undefined") {
    return { persisted: false, hadPredecessor: false };
  }
  return updateStoredList<QueuedCommand, QueueAdmission>(
    queueKey(token),
    parseCommandList,
    (queue) => admitCommand(queue, cmd, chainQueuedTextBaseline),
  ).then(
    (admission) => {
      reportStorageOk("queue");
      return admission;
    },
    (error: unknown) => {
      reportStorageFailure("queue", error);
      throw error;
    },
  );
}

export async function loadHostCommandQueue(
  projectPath: string,
): Promise<QueuedCommand[]> {
  return parseCommandList(await idbGet<unknown>(hostQueueKey(projectPath)));
}

export async function loadHostCommandCount(
  projectPath: string,
): Promise<number> {
  return (await loadHostCommandQueue(projectPath)).length;
}

export async function enqueueHostCommand(
  projectPath: string,
  cmd: QueuedCommand,
  onPersistenceFailure?: () => void,
): Promise<QueueAdmission> {
  cmd = parseQueuedCommand(cmd);
  if (typeof indexedDB === "undefined") {
    return { persisted: false, hadPredecessor: false };
  }
  return withHostQueueLock(projectPath, async () => {
    return updateHostQueue(
      projectPath,
      (existing) => {
        const { items, result } = admitCommand(existing, cmd, (queue, row) =>
          chainQueuedTextBaseline(
            queue,
            chainQueuedEnvelopeBaseline(queue, row),
          ),
        );
        return { queue: items, result };
      },
      onPersistenceFailure,
    );
  });
}

/**
 * `waiting` marks the row. Otherwise the marks on it and on every row behind it are dropped: the
 * server answered something else, so none of them is known to wait for room tone.
 */
function marked(
  queue: QueuedCommand[],
  commandId: string,
  waiting: boolean,
): QueuedCommand[] {
  const at = queue.findIndex((row) => row.command_id === commandId);
  return queue.map((row, i) => {
    if (at < 0 || i < at || (waiting && i > at)) return row;
    const { waiting_room_tone: _, ...rest } = row;
    return waiting ? { ...rest, waiting_room_tone: true } : rest;
  });
}

export async function markHostRoomToneWait(
  projectPath: string,
  commandId: string,
  waiting: boolean,
): Promise<void> {
  await withHostQueueLock(projectPath, async () => {
    await updateHostQueue(projectPath, (existing) => ({
      queue: marked(existing, commandId, waiting),
      result: undefined,
    }));
  });
}

export async function markGuestRoomToneWait(
  token: string,
  commandId: string,
  waiting: boolean,
): Promise<void> {
  await updateStoredList<QueuedCommand, void>(
    queueKey(token),
    parseCommandList,
    (queue) => ({
      items: marked(queue, commandId, waiting),
      result: undefined,
    }),
  );
}

export async function removeHostQueuedCommand(
  projectPath: string,
  commandId: string,
): Promise<void> {
  await removeHostQueuedCommands(projectPath, [commandId]);
}

export async function removeHostQueuedCommands(
  projectPath: string,
  commandIds: string[],
): Promise<void> {
  if (commandIds.length === 0) return;
  if (typeof indexedDB === "undefined") return;
  const ids = new Set(commandIds);
  await withHostQueueLock(projectPath, async () => {
    await updateHostQueue(projectPath, (existing) => ({
      queue: existing.filter((c) => !ids.has(c.command_id)),
      result: undefined,
    }));
  });
}

export async function removeQueuedCommand(
  token: string,
  commandId: string,
): Promise<void> {
  await removeQueuedCommands(token, [commandId]);
}

export async function removeQueuedCommands(
  token: string,
  commandIds: string[],
): Promise<void> {
  if (commandIds.length === 0 || typeof indexedDB === "undefined") return;
  const ids = new Set(commandIds);
  await updateStoredList<QueuedCommand, void>(
    queueKey(token),
    parseCommandList,
    (queue) => ({
      items: queue.filter((command) => !ids.has(command.command_id)),
      result: undefined,
    }),
  );
}

async function loadConflictList(key: string): Promise<OfflineConflict[]> {
  return parseConflictList(await idbGet<unknown>(key));
}

function updateConflictList(
  key: string,
  update: (conflicts: OfflineConflict[]) => OfflineConflict[],
): Promise<void> {
  return updateStoredList<OfflineConflict, void>(
    key,
    parseConflictList,
    (conflicts) => ({ items: update(conflicts), result: undefined }),
  );
}

async function clearConflictList(key: string): Promise<void> {
  if (typeof indexedDB === "undefined") return;
  await updateConflictList(key, () => []);
}

async function addToConflictList(
  key: string,
  conflict: OfflineConflict,
): Promise<void> {
  const admitted = parseConflictList([conflict]);
  await updateConflictList(key, (conflicts) => [
    ...conflicts.filter(
      (existing) => existing.command.command_id !== conflict.command.command_id,
    ),
    ...admitted,
  ]);
}

async function removeFromConflictList(
  key: string,
  superseded: (conflict: OfflineConflict) => boolean,
): Promise<void> {
  if (typeof indexedDB === "undefined") return;
  await updateConflictList(key, (conflicts) =>
    conflicts.filter((conflict) => !superseded(conflict)),
  );
}

export function loadConflicts(token: string): Promise<OfflineConflict[]> {
  return loadConflictList(conflictKey(token));
}

export function clearConflicts(token: string): Promise<void> {
  return clearConflictList(conflictKey(token));
}

export function addConflict(
  token: string,
  conflict: OfflineConflict,
): Promise<void> {
  return addToConflictList(conflictKey(token), conflict);
}

/** Drop the guest conflicts `superseded` matches, e.g. an earlier refused correction of a word just corrected (#746). */
export function removeConflictsWhere(
  token: string,
  superseded: (conflict: OfflineConflict) => boolean,
): Promise<void> {
  return removeFromConflictList(conflictKey(token), superseded);
}

export function loadHostConflicts(
  projectPath: string,
): Promise<OfflineConflict[]> {
  return loadConflictList(hostConflictKey(projectPath));
}

export function clearHostConflicts(projectPath: string): Promise<void> {
  return clearConflictList(hostConflictKey(projectPath));
}

function dismissOfflineOutcomes(
  queueKeyValue: string,
  conflictKeyValue: string,
  captured: readonly OfflineConflict[],
  includeQueuedIds = false,
): Promise<DismissalResult> {
  const identities = new Set(captured.map(outcomeIdentity));
  return rewriteQueueAndConflicts(
    queueKeyValue,
    conflictKeyValue,
    (queue, conflicts) => {
      const currentIds = new Set(
        conflicts.map((conflict) => conflict.command.command_id),
      );
      const additions = captured.filter(
        (conflict) => !currentIds.has(conflict.command.command_id),
      );
      const nextConflicts = [...conflicts, ...additions].map((conflict) =>
        identities.has(outcomeIdentity(conflict))
          ? { ...conflict, dismissed: true }
          : conflict,
      );
      const retired = new Set(
        captured
          .filter((conflict) => conflict.kind === "refused")
          .filter((conflict) =>
            nextConflicts.some(
              (current) =>
                current.kind === "refused" &&
                outcomeIdentity(current) === outcomeIdentity(conflict) &&
                current.dismissed,
            ),
          )
          .map((conflict) => conflict.command.command_id),
      );
      const nextQueue = queue.filter((command) => {
        if (!retired.has(command.command_id)) return true;
        const capturedRefusal = captured.find(
          (conflict) =>
            conflict.kind === "refused" &&
            conflict.command.command_id === command.command_id &&
            conflict.command.client_id === command.client_id &&
            conflict.command.client_seq === command.client_seq,
        );
        return !capturedRefusal;
      });
      return {
        queue: nextQueue,
        conflicts: nextConflicts,
        result: {
          pending: nextQueue.length,
          conflicts: nextConflicts,
          ...(includeQueuedIds
            ? { queuedCommandIds: nextQueue.map((row) => row.command_id) }
            : {}),
        },
      };
    },
  );
}

export function dismissConflicts(
  token: string,
  captured: readonly OfflineConflict[],
): Promise<DismissalResult> {
  return dismissOfflineOutcomes(
    queueKey(token),
    conflictKey(token),
    captured,
    true,
  );
}

export function dismissHostConflicts(
  projectPath: string,
  captured: readonly OfflineConflict[],
): Promise<DismissalResult> {
  return dismissOfflineOutcomes(
    hostQueueKey(projectPath),
    hostConflictKey(projectPath),
    captured,
  );
}

export function addHostConflict(
  projectPath: string,
  conflict: OfflineConflict,
): Promise<void> {
  return addToConflictList(hostConflictKey(projectPath), conflict);
}

export function loadHostAttention(
  projectPath: string,
): Promise<OfflineAttentionData> {
  return readOfflineAttention(
    hostQueueKey(projectPath),
    hostConflictKey(projectPath),
  );
}

export async function loadGuestAttention(
  token: string,
): Promise<OfflineAttentionData> {
  const queue = queueKey(token);
  const conflicts = conflictKey(token);
  try {
    return await readOfflineAttention(queue, conflicts);
  } catch (error) {
    if (!(error instanceof DOMException) || error.name !== "InvalidStateError")
      throw error;
    return readOfflineAttention(queue, conflicts);
  }
}

export function settleHostCommandOutcome(
  projectPath: string,
  commandId: string,
  outcome: OfflineConflict | null,
  removeFromQueue: boolean,
): Promise<void> {
  return withHostQueueLock(projectPath, () =>
    settleOfflineOutcome(
      hostQueueKey(projectPath),
      hostConflictKey(projectPath),
      commandId,
      outcome,
      removeFromQueue,
    ),
  );
}

export function settleGuestCommandOutcome(
  token: string,
  commandId: string,
  outcome: OfflineConflict | null,
  removeFromQueue: boolean,
): Promise<void> {
  return settleOfflineOutcome(
    queueKey(token),
    conflictKey(token),
    commandId,
    outcome,
    removeFromQueue,
  );
}

/** Drop the host conflicts `superseded` matches, e.g. an earlier refused correction of a word just corrected (#746). */
export function removeHostConflictsWhere(
  projectPath: string,
  superseded: (conflict: OfflineConflict) => boolean,
): Promise<void> {
  return removeFromConflictList(hostConflictKey(projectPath), superseded);
}
