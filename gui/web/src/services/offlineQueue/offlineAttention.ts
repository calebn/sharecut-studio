import { useCallback, useMemo, useSyncExternalStore } from "react";
import { shareTokenFromKey } from "../../shareMode";
import {
  documentActivityBusy,
  subscribeDocumentActivity,
} from "../../state/documentSendOrder";
import { loadOutbox } from "../../state/outboxStore";
import { noteRoomToneWait } from "../../state/roomToneWait";
import {
  classifyStorageError,
  reportStorageFailure,
  reportStorageOk,
} from "../../state/storageHealth";
import {
  dismissConflicts,
  dismissHostConflicts,
  loadGuestAttention,
  loadHostAttention,
  type OfflineConflict,
} from "./offlineStore";

export type AttentionStatus =
  | "checking"
  | "ready"
  | "unreadable"
  | "retrying"
  | "dismissing"
  | "dismiss-failed";

/** What the project's persisted offline queue and conflict list hold, as last read. */
export type AttentionSnapshot = {
  /** Edits queued but not yet applied. */
  pending: number;
  /** Edits whose queued approval waits for room tone. */
  waitingEditIds?: readonly string[];
  waitingPosts: number;
  conflicts: readonly OfflineConflict[];
  recoverySelection: OfflineConflict | null;
  status: AttentionStatus;
  /** True once a read of this project has succeeded. */
  loaded: boolean;
  /** A send is in flight, or ended and the queue has not been read since. */
  settling: boolean;
};

export const ATTENTION_POLL_MS = 2_000;

const INITIAL: AttentionSnapshot = {
  pending: 0,
  waitingEditIds: [],
  waitingPosts: 0,
  conflicts: [],
  recoverySelection: null,
  status: "checking",
  loaded: false,
  settling: false,
};

type Source = {
  snapshot: AttentionSnapshot;
  listeners: Set<() => void>;
  generation: number;
  queuedCommandIds?: readonly string[];
  queueIds?: readonly string[];
  reread?: boolean;
  stop: () => void;
};

const sources = new Map<string, Source>();
const volatileOutcomes = new Map<string, OfflineConflict[]>();
const volatileOutcomeInstances = new WeakSet<OfflineConflict>();

export function volatileOutcomeFor(
  projectPath: string,
  commandId: string,
): OfflineConflict | undefined {
  return volatileOutcomes
    .get(projectPath)
    ?.find((outcome) => outcome.command.command_id === commandId);
}

async function read(projectPath: string) {
  const token = shareTokenFromKey(projectPath);
  const [queue, kept] = await Promise.all([
    token ? loadGuestAttention(token) : loadHostAttention(projectPath),
    token ? loadOutbox(token) : [],
  ]);
  const { pending, conflicts, queuedCommandIds, waitingEditIds = [] } = queue;
  return {
    pending,
    waitingEditIds,
    waitingPosts: kept.length,
    conflicts,
    queuedCommandIds: token ? queuedCommandIds : undefined,
    queueIds: queuedCommandIds,
    waitingCommandIds: queue.waitingCommandIds,
  };
}

function withVolatileOutcomes(
  projectPath: string,
  conflicts: readonly OfflineConflict[],
  queuedCommandIds?: readonly string[],
): OfflineConflict[] {
  const byCommand = new Map(
    conflicts.map((conflict) => [conflict.command.command_id, conflict]),
  );
  for (const conflict of volatileOutcomes.get(projectPath) ?? []) {
    const commandId = conflict.command.command_id;
    const persisted = byCommand.get(commandId);
    const outcome = volatileOutcomeInstances.has(conflict)
      ? conflict
      : persisted && sameOutcome(persisted, conflict) && persisted.dismissed
        ? { ...conflict, dismissed: true }
        : conflict;
    byCommand.delete(commandId);
    byCommand.set(commandId, outcome);
  }
  const queued = new Set(queuedCommandIds);
  return [...byCommand.values()].filter(
    (outcome) =>
      outcome.kind !== "unknown" ||
      outcome.recovery !== "retry-same-command" ||
      !queued.has(outcome.command.command_id),
  );
}

function sameOutcome(left: OfflineConflict, right: OfflineConflict): boolean {
  return (
    left.command.command_id === right.command.command_id &&
    left.command.client_id === right.command.client_id &&
    left.command.client_seq === right.command.client_seq &&
    left.kind === right.kind &&
    left.reason === right.reason &&
    left.recovery === right.recovery
  );
}

export function recordVolatileOutcome(
  projectPath: string,
  conflict: OfflineConflict,
): void {
  volatileOutcomeInstances.add(conflict);
  const current = volatileOutcomes.get(projectPath) ?? [];
  volatileOutcomes.set(projectPath, [
    ...current.filter(
      (item) => item.command.command_id !== conflict.command.command_id,
    ),
    conflict,
  ]);
  const source = sources.get(projectPath);
  if (source) {
    set(source, {
      conflicts: withVolatileOutcomes(
        projectPath,
        source.snapshot.conflicts,
        source.queuedCommandIds,
      ),
    });
  }
}

export function clearVolatileOutcome(
  projectPath: string,
  commandId: string,
): void {
  const remaining = (volatileOutcomes.get(projectPath) ?? []).filter(
    (item) => item.command.command_id !== commandId,
  );
  if (remaining.length) volatileOutcomes.set(projectPath, remaining);
  else volatileOutcomes.delete(projectPath);
  const source = sources.get(projectPath);
  if (source) {
    set(source, {
      conflicts: withVolatileOutcomes(
        projectPath,
        source.snapshot.conflicts.filter(
          (item) => item.command.command_id !== commandId,
        ),
        source.queuedCommandIds,
      ),
    });
  }
}

function set(source: Source, patch: Partial<AttentionSnapshot>): void {
  const next = { ...source.snapshot, ...patch };
  const selection = next.recoverySelection;
  if (
    selection &&
    !next.conflicts.some(
      (conflict) => conflict.dismissed && sameOutcome(conflict, selection),
    )
  ) {
    next.recoverySelection = null;
  }
  source.snapshot = next;
  for (const listener of [...source.listeners]) listener();
}

/** A poll keeps a failed dismissal showing; a Retry (`manual`) reads it fresh. */
function refresh(projectPath: string, source: Source, manual = false): void {
  const { status } = source.snapshot;
  if (status === "dismissing") {
    if (manual) source.reread = true;
    return;
  }
  const keepFailure = status === "dismiss-failed" && !manual;
  const reading = ++source.generation;
  if (!keepFailure)
    set(source, {
      status:
        status === "unreadable" || status === "retrying"
          ? "retrying"
          : "checking",
    });
  read(projectPath)
    .then(
      ({
        pending,
        waitingEditIds,
        waitingPosts,
        conflicts,
        queuedCommandIds,
        queueIds,
        waitingCommandIds,
      }) => {
        if (reading !== source.generation) return;
        if (shareTokenFromKey(projectPath)) reportStorageOk("queue", "read");
        source.queuedCommandIds = queuedCommandIds;
        source.queueIds = queueIds;
        for (const id of waitingCommandIds ?? [])
          noteRoomToneWait(projectPath, id);
        set(source, {
          pending,
          waitingEditIds,
          waitingPosts,
          conflicts: withVolatileOutcomes(
            projectPath,
            conflicts,
            queuedCommandIds,
          ),
          status: keepFailure ? "dismiss-failed" : "ready",
          loaded: true,
          settling: documentActivityBusy(projectPath),
        });
      },
    )
    .catch((error: unknown) => {
      if (reading !== source.generation) return;
      // A guest whose database is refused has no saved edits to lose: say it as a device fact.
      if (
        shareTokenFromKey(projectPath) &&
        classifyStorageError(error) !== "other"
      ) {
        reportStorageFailure("queue", error, "read");
        set(source, {
          status: "ready",
          loaded: true,
          pending: 0,
          waitingEditIds: [],
          waitingPosts: 0,
          conflicts: [],
          settling: documentActivityBusy(projectPath),
        });
        return;
      }
      set(source, {
        status: "unreadable",
        settling: documentActivityBusy(projectPath),
      });
    });
}

function start(projectPath: string): Source {
  let busy = documentActivityBusy(projectPath);
  const source: Source = {
    snapshot: { ...INITIAL, settling: busy },
    listeners: new Set(),
    generation: 0,
    stop: () => {},
  };
  const unsubscribe = subscribeDocumentActivity(() => {
    const now = documentActivityBusy(projectPath);
    if (now && !busy) set(source, { settling: true });
    // A save or drain just ended, and its queue cleanup is done: read the result now.
    // `settling` holds until that read lands, so the stale snapshot never reads as saved.
    if (busy && !now) {
      set(source, { settling: true });
      refresh(projectPath, source);
    }
    busy = now;
  });
  const timer = window.setInterval(
    () => refresh(projectPath, source),
    ATTENTION_POLL_MS,
  );
  source.stop = () => {
    source.generation++;
    unsubscribe();
    window.clearInterval(timer);
  };
  refresh(projectPath, source);
  return source;
}

function subscribe(projectPath: string, listener: () => void): () => void {
  let source = sources.get(projectPath);
  if (!source) {
    source = start(projectPath);
    sources.set(projectPath, source);
  }
  source.listeners.add(listener);
  return () => {
    const current = sources.get(projectPath);
    if (!current) return;
    current.listeners.delete(listener);
    if (current.listeners.size === 0) {
      current.stop();
      sources.delete(projectPath);
    }
  };
}

const NO_IDS: readonly string[] = [];

export function queuedCommandIdsOf(projectPath: string): readonly string[] {
  return sources.get(projectPath)?.queueIds ?? NO_IDS;
}

export function attentionNow(projectPath: string): AttentionSnapshot {
  return sources.get(projectPath)?.snapshot ?? INITIAL;
}

export function useOfflineAttentionSelect<T extends string | number | boolean>(
  projectPath: string | null,
  select: (snapshot: AttentionSnapshot, queueIds: readonly string[]) => T,
): T {
  const follow = useCallback(
    (listener: () => void) =>
      projectPath ? subscribe(projectPath, listener) : () => undefined,
    [projectPath],
  );
  return useSyncExternalStore(follow, () => {
    const source = projectPath ? sources.get(projectPath) : undefined;
    return select(source?.snapshot ?? INITIAL, source?.queueIds ?? NO_IDS);
  });
}

export function queuedCommandCount(projectPath: string): number {
  return sources.get(projectPath)?.snapshot.pending ?? 0;
}

/** Read the queue and conflicts again now, e.g. after a Retry. */
export function refreshOfflineAttention(projectPath: string): void {
  const source = sources.get(projectPath);
  if (source) refresh(projectPath, source, true);
}

export function selectRecoveryOutcome(
  projectPath: string,
  outcome: OfflineConflict,
): boolean {
  const source = sources.get(projectPath);
  const current = source?.snapshot.conflicts.find(
    (conflict) => conflict.dismissed && sameOutcome(conflict, outcome),
  );
  if (!source || !current) return false;
  set(source, { recoverySelection: current });
  return true;
}

function markVolatileDismissed(
  projectPath: string,
  captured: readonly OfflineConflict[],
): void {
  const volatile = volatileOutcomes.get(projectPath) ?? [];
  const marked = volatile.map((conflict) => {
    if (!captured.includes(conflict)) return conflict;
    const dismissed = { ...conflict, dismissed: true };
    volatileOutcomeInstances.add(dismissed);
    return dismissed;
  });
  if (marked.length) volatileOutcomes.set(projectPath, marked);
}

export function conflictByCommandId(
  projectPath: string,
  commandId: string,
): OfflineConflict | undefined {
  return sources
    .get(projectPath)
    ?.snapshot.conflicts.find(
      (conflict) =>
        !conflict.dismissed && conflict.command.command_id === commandId,
    );
}

export function activeConflictIds(projectPath: string): Set<string> {
  return new Set(
    (sources.get(projectPath)?.snapshot.conflicts ?? [])
      .filter((conflict) => !conflict.dismissed)
      .map((conflict) => conflict.command.command_id),
  );
}

export async function hasConflictBeyond(
  projectPath: string,
  known: ReadonlySet<string>,
  matches: (conflict: OfflineConflict) => boolean = () => true,
): Promise<boolean> {
  const { conflicts, queuedCommandIds } = await read(projectPath);
  return withVolatileOutcomes(projectPath, conflicts, queuedCommandIds).some(
    (conflict) =>
      !conflict.dismissed &&
      !known.has(conflict.command.command_id) &&
      matches(conflict),
  );
}

const dismissingOne = new Set<string>();

/**
 * Clear one conflict without the group-wide "dismissing" state. Resolves true once it is
 * cleared; false when the store refused or the same conflict is already being cleared.
 */
export async function dismissOneConflict(
  projectPath: string,
  conflict: OfflineConflict,
): Promise<boolean> {
  const key = `${projectPath}\u0000${conflict.command.command_id}`;
  if (dismissingOne.has(key)) return false;
  dismissingOne.add(key);
  try {
    const token = shareTokenFromKey(projectPath);
    const result = await (token
      ? dismissConflicts(token, [conflict])
      : dismissHostConflicts(projectPath, [conflict]));
    markVolatileDismissed(projectPath, [conflict]);
    const source = sources.get(projectPath);
    if (source) {
      const { status } = source.snapshot;
      if (status !== "dismissing") source.generation++;
      source.queuedCommandIds = result.queuedCommandIds;
      set(source, {
        pending: result.pending,
        conflicts: withVolatileOutcomes(
          projectPath,
          result.conflicts,
          source.queuedCommandIds,
        ),
        status:
          status === "checking" || status === "dismiss-failed"
            ? "ready"
            : status,
      });
      if (status !== "dismissing" && (status === "checking" || source.reread)) {
        source.reread = false;
        refresh(projectPath, source);
      }
    }
    return true;
  } catch {
    return false;
  } finally {
    dismissingOne.delete(key);
  }
}

/** Clear the project's conflict list. A no-op unless the last read succeeded. */
export function dismissAllConflicts(projectPath: string): void {
  const source = sources.get(projectPath);
  if (!source || source.snapshot.status !== "ready") return;
  const clearing = ++source.generation;
  const captured = source.snapshot.conflicts.filter(
    (conflict) => !conflict.dismissed,
  );
  set(source, { status: "dismissing" });
  const token = shareTokenFromKey(projectPath);
  (token
    ? dismissConflicts(token, captured)
    : dismissHostConflicts(projectPath, captured)
  )
    .then((result) => {
      if (clearing === source.generation) {
        markVolatileDismissed(projectPath, captured);
        source.queuedCommandIds = result.queuedCommandIds;
        set(source, {
          pending: result.pending,
          conflicts: withVolatileOutcomes(
            projectPath,
            result.conflicts,
            source.queuedCommandIds,
          ),
          status: "ready",
        });
        if (
          source.reread ||
          (source.snapshot.settling && !documentActivityBusy(projectPath))
        ) {
          source.reread = false;
          refresh(projectPath, source);
        }
      }
    })
    .catch(() => {
      if (clearing !== source.generation) return;
      const reading = ++source.generation;
      source.reread = false;
      set(source, { status: "dismiss-failed" });
      read(projectPath)
        .then(
          ({
            pending,
            waitingEditIds,
            waitingPosts,
            conflicts,
            queuedCommandIds,
            queueIds,
          }) => {
            if (reading !== source.generation) return;
            source.queuedCommandIds = queuedCommandIds;
            source.queueIds = queueIds;
            set(source, {
              pending,
              waitingEditIds,
              waitingPosts,
              conflicts: withVolatileOutcomes(
                projectPath,
                conflicts,
                queuedCommandIds,
              ),
              status: "dismiss-failed",
              loaded: true,
              settling: documentActivityBusy(projectPath),
            });
          },
        )
        .catch(() => {
          if (reading === source.generation) {
            set(source, {
              status: "dismiss-failed",
              settling: documentActivityBusy(projectPath),
            });
          }
        });
    });
}

/**
 * The persisted offline queue and conflicts for a project: one shared poll per
 * project however many components read it. `null` reads nothing. The Review queue's "Needs attention"
 * group lists them and the save state counts them.
 */
export function useOfflineAttention(
  projectPath: string | null,
): AttentionSnapshot {
  const follow = useCallback(
    (listener: () => void) =>
      projectPath ? subscribe(projectPath, listener) : () => undefined,
    [projectPath],
  );
  return useSyncExternalStore(
    follow,
    () => (projectPath && sources.get(projectPath)?.snapshot) || INITIAL,
  );
}

/** The edits whose approval waits for room tone, as last read from the queue. */
export function useRoomToneWaitIds(
  projectPath: string | null,
): ReadonlySet<string> {
  const ids = useOfflineAttentionSelect(projectPath, (snapshot) =>
    JSON.stringify(snapshot.waitingEditIds ?? []),
  );
  return useMemo(() => new Set<string>(JSON.parse(ids)), [ids]);
}
