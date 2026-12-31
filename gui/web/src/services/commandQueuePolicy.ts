/** Outcome/settlement, identity validation, side policy, and replay/queue-head helpers for `commandQueue`. */

import type { DocumentCommandReply } from "../api";
import { shareTokenFromKey } from "../shareMode";
import { supportsCommandSendOwnership } from "../state/commandSendOwnership";
import {
  beginDocumentSend,
  DOCUMENT_SEND_WAIT_MS,
  type DocumentSend,
} from "../state/documentSendOrder";
import { DocumentCommand } from "../types/documentCommands.generated";
import {
  type ApiError,
  HISTORY_REFUSAL_CODES,
  isEditHeld,
  isRetryLater,
  projectUnavailableReason,
  SHARE_PAUSED_CODE,
  writeFailureReason,
} from "../utils/apiError";
import {
  documentClientId,
  newCommandId,
  nextDocumentClientSeq,
} from "../utils/documentClient";
import { rememberSharingPaused } from "../utils/pausedShares";
import { raceTimeout } from "../utils/raceTimeout";
import { isHistoryCommand } from "./historyCommandType";
import {
  clearVolatileOutcome,
  recordVolatileOutcome,
  volatileOutcomeFor,
} from "./offlineQueue/offlineAttention";
import type {
  OfflineConflict,
  QueueAdmission,
  QueuedCommand,
} from "./offlineQueue/offlineStore";
import {
  guestQueueNamespace,
  hostQueueNamespace,
  type QueueNamespace,
  queueNamespace,
} from "./offlineQueue/queueNamespace";
import {
  requestGuestDrainLazy,
  requestHostDrainLazy,
} from "./offlineQueue/requestDrainLazy";

export type CommandIdentity = Pick<
  QueuedCommand,
  "client_id" | "command_id" | "client_seq"
>;

type CommandSettings = {
  structural_mode?: "propose" | "apply";
  offline?: boolean;
  /** The caller shows the transcript-refine Waive form, so a gate refusal needs no Needs attention item. */
  refineRecoveryInline?: boolean;
  refusalInline?: boolean | string | readonly string[];
  /** Runs right after HTTP POST starts (or queues behind a predecessor) so draft display never blocks dispatch. */
  onDispatched?: () => void;
};

export type DocumentCommandOptions = CommandSettings &
  (
    | (Partial<CommandIdentity> & { replaying?: false })
    | (CommandIdentity & { replaying: true })
  );

export type ResolvedCommandOptions = CommandSettings &
  CommandIdentity & { replaying: boolean };

export const HISTORY_UNKNOWN_REASON =
  "Undo or Redo may have been applied. Check History before trying again.";

export const RETRY_REASON =
  "The server may have applied this edit. Retrying will reuse the same command.";

export function commandOutcome(
  command: QueuedCommand,
  kind: OfflineConflict["kind"],
  reason: string,
  replayable = false,
  code?: string | null,
): OfflineConflict {
  return kind === "refused"
    ? {
        command,
        kind,
        reason,
        recovery: "edit-and-resubmit",
        ...(code ? { code } : {}),
      }
    : {
        command,
        kind,
        reason,
        recovery:
          isHistoryCommand(command.type) || !replayable
            ? "inspect-history"
            : "retry-same-command",
      };
}

export function blockingRefusal(
  command: QueuedCommand,
  reason: string,
): OfflineConflict {
  return {
    command,
    kind: "refused",
    reason,
    recovery: "edit-and-resubmit",
    blocksSave: true,
  };
}

export async function settleCommandOutcome(
  ns: QueueNamespace,
  command: QueuedCommand,
  outcome: OfflineConflict | null,
  removeFromQueue: boolean,
): Promise<void> {
  try {
    await ns.settleOutcome(command.command_id, outcome, removeFromQueue);
    clearVolatileOutcome(ns.path, command.command_id);
  } catch {
    if (outcome) {
      recordVolatileOutcome(ns.path, outcome);
      if (removeFromQueue) throw new Error(outcome.reason);
    } else clearVolatileOutcome(ns.path, command.command_id);
  }
}

/** A command saved, so an earlier "project file missing or damaged" outcome no longer holds. */
export async function clearBlockingOutcomes(ns: QueueNamespace): Promise<void> {
  const blocking = (c: OfflineConflict) =>
    c.kind === "refused" && c.blocksSave === true;
  try {
    await ns.removeConflictsWhere(blocking);
  } catch {
    // The light stays red until the outcome is dismissed; the save itself succeeded.
  }
}

/** The refusal can be this page's first word of a pause; a 401 is noted where it is answered. */
export function noteEditHeld(projectPath: string, failure: ApiError): void {
  const token = shareTokenFromKey(projectPath);
  if (token && failure.code === SHARE_PAUSED_CODE)
    rememberSharingPaused(token, true);
}

export async function settleHistoryFailure(
  ns: QueueNamespace,
  cmd: QueuedCommand,
  reply: Extract<DocumentCommandReply, { ok: false }>,
): Promise<Error> {
  const { failure, status } = reply;
  const unavailable = projectUnavailableReason(failure, ns.isShare);
  if (unavailable) {
    await settleCommandOutcome(
      ns,
      cmd,
      blockingRefusal(cmd, unavailable),
      true,
    );
    return new Error(unavailable);
  }
  const written = writeFailureReason(failure);
  if (status >= 500 || isRetryLater(failure)) {
    const reason = written
      ? `${written} Check History before trying again.`
      : HISTORY_UNKNOWN_REASON;
    await settleCommandOutcome(
      ns,
      cmd,
      commandOutcome(cmd, "unknown", reason),
      true,
    );
    return new Error(reason);
  }
  if (isEditHeld(failure)) noteEditHeld(ns.path, failure);
  if (HISTORY_REFUSAL_CODES.has(failure.code) || isEditHeld(failure)) {
    await settleCommandOutcome(ns, cmd, null, true);
    return failure;
  }
  await settleCommandOutcome(
    ns,
    cmd,
    commandOutcome(cmd, "refused", failure.message),
    true,
  );
  return failure;
}

export async function reconcileCommandBeforeReplay(
  projectPath: string,
  command: QueuedCommand,
): Promise<"send" | "skip" | "stop"> {
  const volatile = volatileOutcomeFor(projectPath, command.command_id);
  let outcome: OfflineConflict | null = null;
  if (isHistoryCommand(command.type)) {
    outcome =
      volatile ?? commandOutcome(command, "unknown", HISTORY_UNKNOWN_REASON);
  } else if (volatile?.kind === "refused") {
    outcome = volatile;
  }
  if (!outcome) return "send";
  try {
    await settleCommandOutcome(
      queueNamespace(projectPath),
      command,
      outcome,
      true,
    );
    return "skip";
  } catch {
    return "stop";
  }
}

export function queuedResult(
  command_id: string,
  client_seq: number,
): Record<string, unknown> {
  return { ok: true, queued: true, command_id, client_seq };
}

function isCommandIdentity(
  value: Partial<CommandIdentity>,
): value is CommandIdentity {
  return (
    typeof value.client_id === "string" &&
    value.client_id.length > 0 &&
    typeof value.command_id === "string" &&
    value.command_id.length > 0 &&
    typeof value.client_seq === "number" &&
    Number.isSafeInteger(value.client_seq) &&
    value.client_seq > 0
  );
}

export function resolveCommandOptions(
  opts?: DocumentCommandOptions,
): ResolvedCommandOptions {
  if (opts?.replaying) {
    if (!isCommandIdentity(opts))
      throw new Error("Invalid document command identity");
    return opts;
  }
  if (
    (opts?.client_id !== undefined &&
      (typeof opts.client_id !== "string" || opts.client_id.length === 0)) ||
    (opts?.command_id !== undefined &&
      (typeof opts.command_id !== "string" || opts.command_id.length === 0)) ||
    (opts?.client_seq !== undefined &&
      (typeof opts.client_seq !== "number" ||
        !Number.isSafeInteger(opts.client_seq) ||
        opts.client_seq <= 0))
  )
    throw new Error("Invalid document command identity");
  const resolved = {
    ...opts,
    command_id: opts?.command_id ?? newCommandId(),
    client_seq: opts?.client_seq ?? nextDocumentClientSeq(),
    client_id: opts?.client_id ?? documentClientId(),
    replaying: false,
  };
  if (!isCommandIdentity(resolved))
    throw new Error("Invalid document command identity");
  return resolved;
}

/**
 * What differs between the host and share-guest submit paths. Everything else
 * (admit to the persisted queue, wait for an earlier send, post, settle the
 * outcome, apply the result) is one flow over `QueueNamespace`.
 */
export interface SubmitSide {
  namespace: QueueNamespace;
  role: "viewer" | "guest";
  structuralMode(): "propose" | "apply" | undefined;
  /** Persist the command; throws when it must not be sent without a record. */
  admit(cmd: QueuedCommand): Promise<QueueAdmission>;
  /** Begin tracking a live history send when this side tracks history sends. */
  beginHistorySend?: (commandId: string) => DocumentSend;
  /** Verify the history reservation appears in a freshly loaded queue. */
  requireHistoryInQueue: boolean;
  /** Remove the history reservation in `finally` (host) vs `catch`-only after enqueue (guest). */
  removeHistoryInFinally: boolean;
  requestDrain: () => void;
  post(
    body: Record<string, unknown>,
    clientRetries?: boolean,
  ): Promise<DocumentCommandReply>;
  /** Post the queued head's payload when an earlier send left it ahead of us. */
  adoptQueuedPayload: boolean;
  /** A replayed send that did not land is rethrown instead of reported queued. */
  rethrowUnlandedReplay: boolean;
  /** This call removes its own row on landing or refusal, even unpersisted. */
  ownsQueueRow: boolean;
  /** Why an unpersisted send that never got a reply has an unknown outcome. */
  unpersistedTransportReason: string;
}

export interface CommandTransport {
  postGuest(
    token: string,
    body: Record<string, unknown>,
    clientRetries?: boolean,
  ): Promise<DocumentCommandReply>;
  postHost(
    projectPath: string,
    body: Record<string, unknown>,
    clientRetries?: boolean,
  ): Promise<DocumentCommandReply>;
}

function guestSide(
  namespace: QueueNamespace,
  token: string,
  postGuest: CommandTransport["postGuest"],
  type: string,
  opts?: ResolvedCommandOptions,
): SubmitSide {
  const structural =
    type === DocumentCommand.SplitAtTime ||
    type === DocumentCommand.DeleteClip ||
    type === DocumentCommand.EditSelectedRange;
  const offline =
    opts?.offline === true ||
    (typeof navigator !== "undefined" && navigator.onLine === false);
  const structural_mode =
    opts?.structural_mode ?? (offline && structural ? "propose" : undefined);
  return {
    namespace,
    role: "guest",
    structuralMode: () => structural_mode,
    admit: (cmd) => namespace.enqueue(cmd),
    requireHistoryInQueue: true,
    removeHistoryInFinally: false,
    requestDrain: () => requestGuestDrainLazy(token),
    post: (body, clientRetries) => postGuest(token, body, clientRetries),
    adoptQueuedPayload: false,
    rethrowUnlandedReplay: true,
    ownsQueueRow: true,
    unpersistedTransportReason: RETRY_REASON,
  };
}

function hostSide(
  namespace: QueueNamespace,
  postHost: CommandTransport["postHost"],
  opts?: ResolvedCommandOptions,
): SubmitSide {
  return {
    namespace,
    role: "viewer",
    structuralMode: () => opts?.structural_mode,
    admit: async (cmd) => {
      // A replay already owns its persisted queue record.
      if (opts?.replaying) return { persisted: true, hadPredecessor: false };
      let persistenceFailed = false;
      let admitted: QueueAdmission;
      try {
        admitted = await namespace.enqueue(cmd, () => {
          persistenceFailed = true;
        });
      } catch (error) {
        if (!persistenceFailed) throw error;
        // Direct send is safe only when a readable queue proves there is no older edit.
        let pending;
        try {
          pending = await namespace.load();
        } catch {
          throw error;
        }
        if (pending.length > 0) {
          throw new Error(
            "Cannot send this edit while older offline edits are pending",
          );
        }
        return { persisted: false, hadPredecessor: false };
      }
      if (!admitted.persisted) {
        throw new Error("Cannot send this edit without local persistence");
      }
      return admitted;
    },
    beginHistorySend: (commandId) =>
      beginDocumentSend(namespace.path, commandId),
    requireHistoryInQueue: false,
    removeHistoryInFinally: true,
    requestDrain: () => requestHostDrainLazy(namespace.path),
    post: (body, clientRetries) =>
      postHost(namespace.path, body, clientRetries),
    adoptQueuedPayload: true,
    rethrowUnlandedReplay: false,
    ownsQueueRow: false,
    unpersistedTransportReason:
      "The server may have applied this edit. Check the project before submitting it again.",
  };
}

export function commandSide(
  projectPath: string,
  transport: CommandTransport,
  type = "",
  opts?: ResolvedCommandOptions,
): SubmitSide {
  const token = shareTokenFromKey(projectPath);
  if (token) {
    return guestSide(
      guestQueueNamespace(token),
      token,
      transport.postGuest,
      type,
      opts,
    );
  }
  return hostSide(hostQueueNamespace(projectPath), transport.postHost, opts);
}

export async function queueHeadAfterPriorSend(
  loadQueue: () => Promise<QueuedCommand[]>,
  commandId: string,
  send: DocumentSend,
): Promise<QueuedCommand | null> {
  const earlier = supportsCommandSendOwnership()
    ? raceTimeout(
        send.earlier.then(() => true),
        DOCUMENT_SEND_WAIT_MS,
        () => false,
      )
    : send.earlierWithin(DOCUMENT_SEND_WAIT_MS);
  if (!(await earlier)) {
    return null;
  }
  try {
    const queue = await loadQueue();
    return queue[0]?.command_id === commandId ? queue[0] : null;
  } catch {
    // Unreadable queue: stay queued to keep order; the drain retries it.
    return null;
  }
}
