import { shareProjectKey, shareTokenFromKey } from "../../shareMode";
import {
  enqueueCommand,
  enqueueHostCommand,
  loadCommandQueue,
  loadHostCommandQueue,
  markGuestRoomToneWait,
  markHostRoomToneWait,
  type OfflineConflict,
  type QueueAdmission,
  type QueuedCommand,
  removeConflictsWhere,
  removeHostConflictsWhere,
  removeHostQueuedCommand,
  removeHostQueuedCommands,
  removeQueuedCommand,
  removeQueuedCommands,
  settleGuestCommandOutcome,
  settleHostCommandOutcome,
} from "./offlineStore";

/**
 * One persisted queue namespace (host project or share guest) with its
 * storage operations. `path` is the project key live sends and drains are
 * tracked under (`share:{token}` or the host project path).
 */
export interface QueueNamespace {
  path: string;
  isShare: boolean;
  load: () => Promise<QueuedCommand[]>;
  enqueue: (
    cmd: QueuedCommand,
    onPersistenceFailure?: () => void,
  ) => Promise<QueueAdmission>;
  remove: (commandIds: string[]) => Promise<void>;
  removeOne: (commandId: string) => Promise<void>;
  settleOutcome: (
    commandId: string,
    outcome: OfflineConflict | null,
    removeFromQueue: boolean,
  ) => Promise<void>;
  markWaiting: (commandId: string, waiting: boolean) => Promise<void>;
  removeConflictsWhere: (
    superseded: (conflict: OfflineConflict) => boolean,
  ) => Promise<void>;
}

/** Build the `QueueNamespace` for a host project path. */
export function hostQueueNamespace(projectPath: string): QueueNamespace {
  return {
    path: projectPath,
    isShare: false,
    load: () => loadHostCommandQueue(projectPath),
    enqueue: (cmd, onPersistenceFailure) =>
      onPersistenceFailure
        ? enqueueHostCommand(projectPath, cmd, onPersistenceFailure)
        : enqueueHostCommand(projectPath, cmd),
    remove: (ids) => removeHostQueuedCommands(projectPath, ids),
    removeOne: (id) => removeHostQueuedCommand(projectPath, id),
    settleOutcome: (id, outcome, removeFromQueue) =>
      settleHostCommandOutcome(projectPath, id, outcome, removeFromQueue),
    markWaiting: (id, waiting) =>
      markHostRoomToneWait(projectPath, id, waiting),
    removeConflictsWhere: (superseded) =>
      removeHostConflictsWhere(projectPath, superseded),
  };
}

/** Build the `QueueNamespace` for a share guest token. */
export function guestQueueNamespace(token: string): QueueNamespace {
  return {
    path: shareProjectKey(token),
    isShare: true,
    load: () => loadCommandQueue(token),
    enqueue: (cmd) => enqueueCommand(token, cmd),
    remove: (ids) => removeQueuedCommands(token, ids),
    removeOne: (id) => removeQueuedCommand(token, id),
    settleOutcome: (id, outcome, removeFromQueue) =>
      settleGuestCommandOutcome(token, id, outcome, removeFromQueue),
    markWaiting: (id, waiting) => markGuestRoomToneWait(token, id, waiting),
    removeConflictsWhere: (superseded) =>
      removeConflictsWhere(token, superseded),
  };
}

/** Resolve the `QueueNamespace` for either a host project path or a `share:{token}` key. */
export function queueNamespace(projectPath: string): QueueNamespace {
  const token = shareTokenFromKey(projectPath);
  return token ? guestQueueNamespace(token) : hostQueueNamespace(projectPath);
}
