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
import { serverSeqOf } from "../document/projectPatch";
import { canApplyPass12, shareTokenFromKey } from "../shareMode";
import { withCommandSendOwnership } from "../state/commandSendOwnership";
import { useDawStore } from "../state/dawStore";
import {
  beginDocumentSend,
  type DocumentSend,
  noteSaveLanded,
  trackEditSave,
} from "../state/documentSendOrder";
import {
  cancelRoomToneRetry,
  retryRoomToneWait,
  roomToneLanding,
  settleRoomToneLanding,
  watchQueuedApproval,
} from "../state/roomToneWait";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import {
  ApiError,
  CUT_SCOPE_CHANGED_CODE,
  FROZEN_REVIEW_VIEW_CODE,
  isEditHeld,
  isRetryLater,
  projectUnavailableReason,
  ROOM_TONE_MEASURING_CODE,
  refusalReason,
  STALE_CLIP_CODES,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
  writeFailureReason,
} from "../utils/apiError";
import { raiseEditStakes } from "../utils/editStakes";
import { postWithExpectedFile } from "./commandQueueOutdated";
import {
  blockingRefusal,
  type CommandIdentity,
  type CommandTransport,
  clearBlockingOutcomes,
  commandOutcome,
  commandSide,
  type DocumentCommandOptions,
  HISTORY_UNKNOWN_REASON,
  noteEditHeld,
  queuedResult,
  queueHeadAfterPriorSend,
  RETRY_REASON,
  type ResolvedCommandOptions,
  reconcileCommandBeforeReplay,
  resolveCommandOptions,
  settleCommandOutcome,
  settleHistoryFailure,
} from "./commandQueuePolicy";
import {
  type HistoryCommandType,
  isHistoryCommand,
} from "./historyCommandType";
import {
  refreshOfflineAttention,
  volatileOutcomeFor,
} from "./offlineQueue/offlineAttention";
import type { QueuedCommand } from "./offlineQueue/offlineStore";
import { appliesCuts } from "./offlineQueue/offlineStoreTypes";
import { clearSupersededCorrectionConflicts } from "./offlineQueue/supersededCorrections";

export type { DocumentCommandOptions };
export { reconcileCommandBeforeReplay };

const DOCUMENT_TRANSPORT: CommandTransport = {
  postGuest: (token, body, clientRetries) =>
    clientRetries
      ? postGuestDocumentCommand(token, body, true)
      : postGuestDocumentCommand(token, body),
  postHost: (projectPath, body, clientRetries) =>
    clientRetries
      ? postHostDocumentCommand(projectPath, body, undefined, true)
      : postHostDocumentCommand(projectPath, body),
};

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

function noteOwnHeadIfSeq(
  scope: DocumentScope,
  projectPath: string,
  head: HistoryEntryId,
  result: Record<string, unknown>,
): void {
  const seq = serverSeqOf(result);
  if (seq === null) return;
  const { projectPath: openPath, project } = useDawStore.getState();
  if (openPath !== projectPath) return;
  noteOwnCommandHead(scope, {
    seq,
    head,
    displayedFrom: project?.history.head_id ?? null,
    canUndo: typeof result.can_undo === "boolean" ? result.can_undo : undefined,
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
      if (error instanceof ApiError && STALE_CLIP_CODES.has(error.code)) {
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
  // Decision D-studio-history-intent-lifetime (docs/history.md)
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
  const side = commandSide(projectPath, DOCUMENT_TRANSPORT);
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
    const result = await submitThroughQueue(
      projectPath,
      { scope, command_id, client_seq, type, payload, bodyBase },
      opts,
      send,
    );
    if (send && appliesCuts(type) && result.queued && !result.landing)
      return { ...result, ...watchQueuedApproval(projectPath, command_id) };
    return result;
  } finally {
    send?.finish();
  }
}

async function submitThroughQueue(
  projectPath: string,
  body: DocumentCommandBody,
  opts: ResolvedCommandOptions,
  send: DocumentSend | null,
): Promise<Record<string, unknown>> {
  const { command_id, client_seq, type } = body;
  let bodyBase = body.bodyBase;
  const side = commandSide(projectPath, DOCUMENT_TRANSPORT, type, opts);
  const { namespace: ns } = side;
  const structural_mode = side.structuralMode();
  const queued = (): QueuedCommand => ({
    ...bodyBase,
    structural_mode,
    created_at: Date.now(),
  });

  /** `landing` settles when the server answers this command for good. */
  const waitForRoomTone = (retryAfterSec: number | null) => {
    retryRoomToneWait(projectPath, retryAfterSec, side.requestDrain);
    refreshOfflineAttention(projectPath);
    return {
      ...queuedResult(command_id, client_seq),
      landing: roomToneLanding(projectPath, command_id),
    };
  };
  const isWaiting = async () => {
    if (!appliesCuts(type)) return false;
    const rows = await ns.load().catch(() => []);
    const from = rows.findIndex((row) => row.waiting_room_tone);
    return (
      from >= 0 && rows.findIndex((r) => r.command_id === command_id) >= from
    );
  };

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
      return (await isWaiting())
        ? waitForRoomTone(null)
        : queuedResult(command_id, client_seq);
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
    post: (wire) =>
      appliesCuts(type) && admitted.persisted
        ? side.post(wire, true)
        : side.post(wire),
    onDispatched: opts.onDispatched,
  });
  const failure =
    posted.kind === "reply" && !posted.reply.ok ? posted.reply.failure : null;
  const stillWaiting =
    failure?.code === ROOM_TONE_MEASURING_CODE ||
    (ns.isShare && isEditHeld(failure));
  if (
    !stillWaiting &&
    (posted.kind !== "reply" || failure) &&
    (await isWaiting())
  ) {
    // Any other answer, or none: the row is an ordinary queued command again.
    cancelRoomToneRetry(projectPath);
    await ns.markWaiting(command_id, false).catch(() => undefined);
  }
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
  if (!reply.ok && reply.failure.code === ROOM_TONE_MEASURING_CODE) {
    await settleCommandOutcome(ns, queued(), null, false);
    if (!admitted.persisted) throw reply.failure;
    await ns.markWaiting(command_id, true);
    const waiting = waitForRoomTone(reply.failure.retryAfterSec);
    if (staysQueued) return waiting;
    throw reply.failure;
  }
  if (!reply.ok) {
    const { failure, status } = reply;
    const held = ns.isShare && isEditHeld(failure) && admitted.persisted;
    if (!held && !isRetryLater(failure) && status < 500)
      settleRoomToneLanding(projectPath, command_id, null);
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
    if (held) {
      noteEditHeld(projectPath, failure);
      await settleCommandOutcome(ns, cmd, null, false);
      if (staysQueued) return queuedResult(command_id, client_seq);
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
  settleRoomToneLanding(projectPath, command_id, data);
  return data;
}
