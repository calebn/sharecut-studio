import { type DocumentScope, documentScope } from "../document/authorityState";
import { seatTranscript } from "../document/seatWords";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { HistoryPreviewViewResponse } from "../types/api.generated";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { HistoryEntryId, HistoryTarget } from "../types/project";
import { toastCopy } from "../utils/toastCatalog";
import {
  type HistoryCommandType,
  replyHistoryHead,
  submitLiveHistoryCommand,
} from "./documentEdits";
import { apiFetch } from "./http";

export type { HistoryTarget };

export type HistoryPreview = HistoryPreviewViewResponse;

export type SavedSnapshotReply = {
  id: string;
  name: string;
  created_at: string;
  author: string | null;
  entry_id: string;
};

export function historyTargetWire(
  target: HistoryTarget,
): { entry_id: string } | { snapshot_id: string } {
  return target.snapshotId !== undefined
    ? { snapshot_id: target.snapshotId }
    : { entry_id: target.entryId };
}

export async function loadHistoryPreview(
  projectPath: string,
  target: HistoryTarget,
  signal?: AbortSignal,
): Promise<HistoryPreview> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("History preview is not available for shared guests");
  }
  const query = new URLSearchParams({
    path: projectPath,
    ...historyTargetWire(target),
  });
  const res = await apiFetch(
    projectPath,
    { host: `/api/history/preview?${query.toString()}` },
    signal ? { signal } : undefined,
  );
  const preview = (await res.json()) as HistoryPreview;
  const view = preview.view as { transcript?: unknown } | undefined;
  if (!view?.transcript) return preview;
  // Seated once here; a preview never becomes the base of a words op.
  const { transcript } = seatTranscript(view.transcript);
  return { ...preview, view: { ...view, transcript } } as HistoryPreview;
}

export type HistoryMoveOptions = {
  rerender?: boolean;
  scope: DocumentScope;
  /**
   * The head the caller saw (`history.head_id`, `root` before any entry).
   * Required: the server refuses (`history_stale`) once it is not the head.
   */
  expectedHeadId: HistoryEntryId;
};

async function moveHistoryHead(
  type: HistoryCommandType,
  projectPath: string,
  opts: HistoryMoveOptions,
): Promise<HistoryEntryId | null> {
  const result = await submitLiveHistoryCommand(
    projectPath,
    type,
    {
      rerender: opts.rerender ?? false,
      expected_head_id: opts.expectedHeadId,
    },
    opts.scope,
  );
  if (result.guest_step === true) {
    const msg = toastCopy(
      type === DocumentCommand.UndoHistory
        ? "api.undidGuestChange"
        : "api.redidGuestChange",
    );
    useDawStore.getState().announceStatus(msg);
  }
  return replyHistoryHead(result);
}

/** Undo while the captured document opening remains current. */
export function undoHistory(
  projectPath: string,
  opts: HistoryMoveOptions,
): Promise<HistoryEntryId | null> {
  return moveHistoryHead(DocumentCommand.UndoHistory, projectPath, opts);
}

/** Redo while the captured document opening remains current. */
export function redoHistory(
  projectPath: string,
  opts: HistoryMoveOptions,
): Promise<HistoryEntryId | null> {
  return moveHistoryHead(DocumentCommand.RedoHistory, projectPath, opts);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function historyReplyResult(
  reply: Record<string, unknown>,
): Record<string, unknown> {
  const command = reply.command;
  const payload = isRecord(command) ? command.payload : null;
  const result = isRecord(payload) ? payload.result : null;
  return isRecord(result) ? result : {};
}

function snapshotReply(reply: Record<string, unknown>): SavedSnapshotReply {
  const result = historyReplyResult(reply);
  const text = (value: unknown) => (typeof value === "string" ? value : "");
  return {
    id: text(result.id),
    name: text(result.name),
    created_at: text(result.created_at),
    author: typeof result.author === "string" ? result.author : null,
    entry_id: text(result.entry_id),
  };
}

function submitSnapshotCommand(
  projectPath: string,
  type: HistoryCommandType,
  payload: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return submitLiveHistoryCommand(projectPath, type, payload, documentScope());
}

export async function saveSnapshot(
  projectPath: string,
  name: string,
  entryId?: HistoryEntryId,
): Promise<SavedSnapshotReply> {
  return snapshotReply(
    await submitSnapshotCommand(projectPath, DocumentCommand.SaveSnapshot, {
      name,
      ...(entryId ? { entry_id: entryId } : {}),
    }),
  );
}

export async function renameSnapshot(
  projectPath: string,
  snapshotId: string,
  name: string,
): Promise<SavedSnapshotReply> {
  return snapshotReply(
    await submitSnapshotCommand(projectPath, DocumentCommand.RenameSnapshot, {
      snapshot_id: snapshotId,
      name,
    }),
  );
}

export async function deleteSnapshot(
  projectPath: string,
  snapshotId: string,
): Promise<SavedSnapshotReply> {
  return snapshotReply(
    await submitSnapshotCommand(projectPath, DocumentCommand.DeleteSnapshot, {
      snapshot_id: snapshotId,
    }),
  );
}

export async function undeleteSnapshot(
  projectPath: string,
  snapshotId: string,
): Promise<SavedSnapshotReply> {
  return snapshotReply(
    await submitSnapshotCommand(projectPath, DocumentCommand.UndeleteSnapshot, {
      snapshot_id: snapshotId,
    }),
  );
}
