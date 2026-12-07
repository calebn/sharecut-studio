import {
  activateDocumentScope,
  type DocumentScope,
  documentScope,
  isCurrentDocumentScope,
  noteOwnCommandHead,
} from "../document/authorityState";
import {
  beginDocumentDraft,
  finishDocumentDraft,
} from "../document/pendingDrafts";
import { snapshotFromResult } from "../document/projectPatch";
/** Persisted command order, replay, conflict, and result-application policy. */

import {
  type DocumentCommandReply,
  postGuestDocumentCommand,
  postHostDocumentCommand,
} from "../api/documentTransport";
import {
  applyDocumentResult,
  refreshDocumentDisplay,
  refreshDocumentProject,
} from "../document/applyDocumentUpdate";
import { canApplyPass12, shareTokenFromKey } from "../shareMode";
import {
  supportsCommandSendOwnership,
  withCommandSendOwnership,
} from "../state/commandSendOwnership";
import { useDawStore } from "../state/dawStore";
import {
  beginDocumentSend,
  DOCUMENT_SEND_WAIT_MS,
  type DocumentSend,
  noteSaveLanded,
  trackEditSave,
} from "../state/documentSendOrder";
import { DocumentCommand } from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import {
  ApiError,
  CUT_SCOPE_CHANGED_CODE,
  FROZEN_REVIEW_VIEW_CODE,
  HISTORY_REFUSAL_CODES,
  isRetryLater,
  projectUnavailableReason,
  refusalReason,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
  writeFailureReason,
} from "../utils/apiError";
import {
  documentClientId,
  newCommandId,
  nextDocumentClientSeq,
} from "../utils/documentClient";
import { raiseEditStakes } from "../utils/editStakes";
import { raceTimeout } from "../utils/raceTimeout";
import { postWithExpectedFile } from "./commandQueueOutdated";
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
import { clearSupersededCorrectionConflicts } from "./offlineQueue/supersededCorrections";

type CommandIdentity = Pick<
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
type ResolvedCommandOptions = CommandSettings &
  CommandIdentity & { replaying: boolean };

export type HistoryCommandType =
  | typeof DocumentCommand.UndoHistory
  | typeof DocumentCommand.RedoHistory;

export function isHistoryCommand(type: string): type is HistoryCommandType {
  return (
    type === DocumentCommand.UndoHistory || type === DocumentCommand.RedoHistory
  );
}

function commandOutcome(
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

function blockingRefusal(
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

async function settleCommandOutcome(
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
async function clearBlockingOutcomes(ns: QueueNamespace): Promise<void> {
  const blocking = (c: OfflineConflict) =>
    c.kind === "refused" && c.blocksSave === true;
  try {
    await ns.removeConflictsWhere(blocking);
  } catch {
    // The light stays red until the outcome is dismissed; the save itself succeeded.
  }
}

const HISTORY_UNKNOWN_REASON =
  "Undo or Redo may have been applied. Check History before trying again.";

async function settleHistoryFailure(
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
  if (HISTORY_REFUSAL_CODES.has(failure.code)) {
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

interface DocumentCommandBody {
  scope: DocumentScope;
  command_id: string;
  client_seq: number;
  type: string;
  payload: Record<string, unknown>;
  bodyBase: {
    client_id: string;
    client_seq: number;
    command_id: string;
    type: string;
    payload: Record<string, unknown>;
    structural_mode?: "propose" | "apply";
  };
}

function queuedResult(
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

function resolveCommandOptions(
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

function noteOwnHeadIfSeq(
  scope: DocumentScope,
  projectPath: string,
  head: HistoryEntryId,
  result: Record<string, unknown>,
): void {
  const seq = snapshotFromResult(result)?.server_seq ?? result.server_seq;
  if (typeof seq !== "number" || !Number.isSafeInteger(seq) || seq <= 0) return;
  const { projectPath: openPath, project } = useDawStore.getState();
  if (openPath !== projectPath) return;
  noteOwnCommandHead(scope, {
    seq,
    head,
    displayedFrom: project?.history.head_id ?? null,
  });
}

export function submitQueuedDocumentCommand(
  projectPath: string,
  type: string,
  payload: Record<string, unknown> = {},
  opts?: DocumentCommandOptions,
): Promise<Record<string, unknown>> {
  const operation = submitQueuedDocumentCommandWithinOwnership(
    projectPath,
    type,
    payload,
    opts,
  );
  return opts?.replaying ? operation : trackEditSave(projectPath, operation);
}

async function submitQueuedDocumentCommandWithinOwnership(
  projectPath: string,
  type: string,
  payload: Record<string, unknown> = {},
  opts?: DocumentCommandOptions,
): Promise<Record<string, unknown>> {
  if (isHistoryCommand(type)) {
    throw new Error("History commands must use submitLiveHistoryCommand");
  }
  const resolved = resolveCommandOptions(opts);
  const commandId = resolved.command_id;
  const active = useDawStore.getState().projectPath === projectPath;
  const scope = active ? activateDocumentScope(projectPath) : documentScope();
  if (active) beginDocumentDraft(commandId, type, payload, resolved.replaying);
  try {
    const result = await withCommandSendOwnership(projectPath, "shared", () =>
      submitCommand(projectPath, type, payload, resolved, scope),
    );
    const head = parseHistoryEntryId(result.history_head_id);
    if (head && result.queued !== true) {
      noteSaveLanded(projectPath, head, scope);
      const { guestMode, shareCapabilities } = useDawStore.getState();
      if (active && canApplyPass12(projectPath, guestMode, shareCapabilities))
        raiseEditStakes(shareTokenFromKey(projectPath));
      if (active) noteOwnHeadIfSeq(scope, projectPath, head, result);
    }
    if (active && isCurrentDocumentScope(scope) && result.queued !== true) {
      finishDocumentDraft(commandId);
      refreshDocumentDisplay();
    }
    // A replay clears its own in drainOfflineQueue.ts.
    if (!resolved.replaying && result.queued !== true) {
      await clearSupersededCorrectionConflicts(projectPath, type, payload);
    }
    return result;
  } catch (error) {
    if (active && isCurrentDocumentScope(scope)) {
      finishDocumentDraft(commandId);
      refreshDocumentDisplay();
      if (
        error instanceof ApiError &&
        (error.code === "clip_fade_changed" ||
          error.code === "clip_gain_changed")
      ) {
        await refreshDocumentProject(projectPath).catch(() => undefined);
      }
    }
    throw error;
  }
}

export async function submitLiveHistoryCommand(
  projectPath: string,
  type: HistoryCommandType,
  payload: Record<string, unknown>,
  scope: DocumentScope,
): Promise<Record<string, unknown>> {
  if (scope.path !== projectPath || !isCurrentDocumentScope(scope)) {
    throw new ApiError(
      "The project changed before Undo or Redo could run",
      "history_stale",
      409,
    );
  }
  const resolved = resolveCommandOptions();
  const { command_id, client_seq, client_id } = resolved;
  const active = useDawStore.getState().projectPath === projectPath;
  if (active) beginDocumentDraft(command_id, type, payload, false);
  try {
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      throw new Error("Undo and Redo are unavailable offline");
    }
    const data = await withCommandSendOwnership(projectPath, "exclusive", () =>
      submitLiveHistoryIntent(projectPath, type, payload, scope, {
        command_id,
        client_id,
        client_seq,
      }),
    );
    const head = parseHistoryEntryId(data.history_head_id);
    if (head) {
      noteSaveLanded(projectPath, head, scope);
      if (active) noteOwnHeadIfSeq(scope, projectPath, head, data);
    }
    if (active && isCurrentDocumentScope(scope)) {
      finishDocumentDraft(command_id);
      refreshDocumentDisplay();
    }
    return data;
  } catch (error) {
    if (active && isCurrentDocumentScope(scope)) {
      finishDocumentDraft(command_id);
      refreshDocumentDisplay();
    }
    throw error;
  }
}

const HISTORY_PERSIST_UNAVAILABLE =
  "Undo and Redo cannot run right now. Reload the project and try again.";

async function submitLiveHistoryIntent(
  projectPath: string,
  type: HistoryCommandType,
  payload: Record<string, unknown>,
  scope: DocumentScope,
  identity: CommandIdentity,
): Promise<Record<string, unknown>> {
  const side = commandSide(projectPath);
  const { namespace: ns } = side;
  const offline = () =>
    typeof navigator !== "undefined" && navigator.onLine === false;
  const requireCurrent = () => {
    if (!isCurrentDocumentScope(scope)) {
      throw new ApiError(
        "The project changed before Undo or Redo could run",
        "history_stale",
        409,
      );
    }
    if (offline()) throw new Error("Undo and Redo are unavailable offline");
  };
  requireCurrent();
  const bodyBase = {
    ...identity,
    type,
    payload,
  };
  const cmd: QueuedCommand = {
    ...identity,
    type,
    payload,
    created_at: Date.now(),
  };
  const cleanupHistoryRow = async () => {
    try {
      if (!volatileOutcomeFor(projectPath, identity.command_id)) {
        await ns.removeOne(identity.command_id);
      }
    } catch {}
  };
  const send = side.beginHistorySend?.(identity.command_id) ?? null;
  try {
    requireCurrent();
    const admitted = await ns.enqueue(cmd);
    try {
      requireCurrent();
      if (admitted && !admitted.persisted) {
        throw new Error(HISTORY_PERSIST_UNAVAILABLE);
      }
      const pending = await ns.load();
      requireCurrent();
      if (
        side.requireHistoryInQueue &&
        !pending.some((item) => item.command_id === identity.command_id)
      ) {
        throw new Error(HISTORY_PERSIST_UNAVAILABLE);
      }
      const effective = pending.filter(
        (item) =>
          !isHistoryCommand(item.type) ||
          item.command_id === identity.command_id,
      );
      if (effective[0]?.command_id !== identity.command_id) {
        side.requestDrain();
        throw new Error("Undo and Redo must wait until older edits are sent");
      }
      requireCurrent();
      let reply: DocumentCommandReply;
      try {
        reply = await side.post({
          ...bodyBase,
          role: side.role,
        });
      } catch {
        await settleCommandOutcome(
          ns,
          cmd,
          commandOutcome(cmd, "unknown", HISTORY_UNKNOWN_REASON),
          true,
        );
        throw new Error(HISTORY_UNKNOWN_REASON);
      }
      if (!reply.ok) {
        throw await settleHistoryFailure(ns, cmd, reply);
      }
      await settleCommandOutcome(ns, cmd, null, true);
      const data = reply.data;
      if (useDawStore.getState().projectPath === projectPath) {
        applyDocumentResult(data, scope);
      }
      return data;
    } catch (error) {
      if (!side.removeHistoryInFinally) await cleanupHistoryRow();
      throw error;
    }
  } finally {
    if (side.removeHistoryInFinally) await cleanupHistoryRow();
    send?.finish();
  }
}

async function submitCommand(
  projectPath: string,
  type: string,
  payload: Record<string, unknown>,
  opts: ResolvedCommandOptions,
  scope: DocumentScope,
): Promise<Record<string, unknown>> {
  const { command_id, client_seq } = opts;
  const bodyBase = {
    client_id: opts.client_id,
    client_seq,
    command_id,
    type,
    payload,
    ...(opts.structural_mode ? { structural_mode: opts.structural_mode } : {}),
  };

  const send = opts.replaying
    ? null
    : beginDocumentSend(projectPath, command_id);
  try {
    return await submitThroughQueue(
      projectPath,
      { scope, command_id, client_seq, type, payload, bodyBase },
      opts,
      send,
    );
  } finally {
    send?.finish();
  }
}

const RETRY_REASON =
  "The server may have applied this edit. Retrying will reuse the same command.";

/**
 * What differs between the host and share-guest submit paths. Everything else
 * (admit to the persisted queue, wait for an earlier send, post, settle the
 * outcome, apply the result) is one flow over `QueueNamespace`.
 */
interface SubmitSide {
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
  post(body: Record<string, unknown>): Promise<DocumentCommandReply>;
  /** Post the queued head's payload when an earlier send left it ahead of us. */
  adoptQueuedPayload: boolean;
  /** A replayed send that did not land is rethrown instead of reported queued. */
  rethrowUnlandedReplay: boolean;
  /** This call removes its own row on landing or refusal, even unpersisted. */
  ownsQueueRow: boolean;
  /** Why an unpersisted send that never got a reply has an unknown outcome. */
  unpersistedTransportReason: string;
}

function guestSide(
  namespace: QueueNamespace,
  token: string,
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
    post: (body) => postGuestDocumentCommand(token, body),
    adoptQueuedPayload: false,
    rethrowUnlandedReplay: true,
    ownsQueueRow: true,
    unpersistedTransportReason: RETRY_REASON,
  };
}

function hostSide(
  namespace: QueueNamespace,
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
    post: (body) => postHostDocumentCommand(namespace.path, body),
    adoptQueuedPayload: true,
    rethrowUnlandedReplay: false,
    ownsQueueRow: false,
    unpersistedTransportReason:
      "The server may have applied this edit. Check the project before submitting it again.",
  };
}

function commandSide(
  projectPath: string,
  type = "",
  opts?: ResolvedCommandOptions,
): SubmitSide {
  const token = shareTokenFromKey(projectPath);
  if (token) {
    return guestSide(guestQueueNamespace(token), token, type, opts);
  }
  return hostSide(hostQueueNamespace(projectPath), opts);
}

async function submitThroughQueue(
  projectPath: string,
  body: DocumentCommandBody,
  opts: ResolvedCommandOptions,
  send: DocumentSend | null,
): Promise<Record<string, unknown>> {
  const { command_id, client_seq, type } = body;
  let bodyBase = body.bodyBase;
  const side = commandSide(projectPath, type, opts);
  const { namespace: ns } = side;
  const structural_mode = side.structuralMode();
  const queued = (): QueuedCommand => ({
    ...bodyBase,
    structural_mode,
    created_at: Date.now(),
  });

  const admitted = await side.admit(queued());
  if (admitted.hadPredecessor && !opts.replaying) {
    // A predecessor that is this tab's own live send is not an offline edit:
    // wait for it, then send this command if nothing older remains.
    const head = send
      ? await queueHeadAfterPriorSend(ns.load, command_id, send)
      : null;
    if (!head) {
      // Nothing in this call will send it, so make sure a drain does.
      side.requestDrain();
      opts.onDispatched?.();
      return queuedResult(command_id, client_seq);
    }
    if (side.adoptQueuedPayload) {
      bodyBase = { ...bodyBase, payload: head.payload };
    }
  }

  // The command stays queued and replays on reconnect unless this call is
  // a guest replay, whose caller owns the retry.
  const staysQueued =
    admitted.persisted && !(opts.replaying && side.rethrowUnlandedReplay);
  const posted = await postWithExpectedFile({
    projectPath,
    scope: body.scope,
    bodyBase,
    structuralMode: structural_mode,
    role: side.role,
    post: (wire) => side.post(wire),
    onDispatched: opts.onDispatched,
  });
  if (posted.kind === "outdated-queued") {
    if (!opts.replaying) side.requestDrain();
    if (admitted.persisted) return queuedResult(command_id, client_seq);
    throw posted.failure;
  }
  if (posted.kind === "transport-error") {
    // The request never reached the server, or its reply did not arrive in
    // time.
    const cmd = queued();
    await settleCommandOutcome(
      ns,
      cmd,
      commandOutcome(
        cmd,
        "unknown",
        admitted.persisted ? RETRY_REASON : side.unpersistedTransportReason,
        admitted.persisted,
      ),
      false,
    );
    if (staysQueued) return queuedResult(command_id, client_seq);
    throw posted.error;
  }
  const reply = posted.reply;
  if (!reply.ok) {
    const { failure, status } = reply;
    const cmd = queued();
    const unavailable = projectUnavailableReason(failure, ns.isShare);
    if (unavailable) {
      await settleCommandOutcome(
        ns,
        cmd,
        blockingRefusal(cmd, unavailable),
        side.ownsQueueRow || admitted.persisted,
      );
      throw failure;
    }
    if (isRetryLater(failure) || status >= 500) {
      await settleCommandOutcome(
        ns,
        cmd,
        commandOutcome(
          cmd,
          "unknown",
          writeFailureReason(failure) ?? RETRY_REASON,
          admitted.persisted,
        ),
        false,
      );
      if (staysQueued) return queuedResult(command_id, client_seq);
      throw failure;
    }
    const answeredInline =
      !opts.replaying &&
      (opts.refusalInline === true ||
        opts.refusalInline === failure.code ||
        (Array.isArray(opts.refusalInline) &&
          opts.refusalInline.includes(failure.code)) ||
        (failure.code === CUT_SCOPE_CHANGED_CODE ||
        failure.code === FROZEN_REVIEW_VIEW_CODE
          ? ns.isShare
          : failure.code === TRANSCRIPT_REFINE_REQUIRED_CODE &&
            opts.refineRecoveryInline === true &&
            !ns.isShare));
    await settleCommandOutcome(
      ns,
      cmd,
      answeredInline
        ? null
        : commandOutcome(
            cmd,
            "refused",
            refusalReason(failure),
            false,
            failure.code,
          ),
      side.ownsQueueRow || admitted.persisted,
    );
    throw failure;
  }
  await settleCommandOutcome(
    ns,
    queued(),
    null,
    side.ownsQueueRow || (admitted.persisted && !opts.replaying),
  );
  await clearBlockingOutcomes(ns);
  const data = reply.data;
  if (useDawStore.getState().projectPath === projectPath) {
    applyDocumentResult(data, body.scope);
  }
  return data;
}

async function queueHeadAfterPriorSend(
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
