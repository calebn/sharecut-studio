import { type DocumentScope, documentScope } from "../document/authorityState";
import { seatTranscript } from "../document/seatWords";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { HistoryPreviewViewResponse } from "../types/api.generated";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { HistoryEntryId, HistoryTarget } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import {
  type HistoryCommandType,
  replyHistoryHead,
  submitLiveHistoryCommand,
} from "./documentEdits";
import { apiFetch } from "./http";
import {
  JobCancelledError,
  JobFailedError,
  startPipelineRun,
  startRenderPreview,
  waitForPipelineJob,
} from "./pipeline";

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

export type InvalidatedRunNotice = {
  kind: "pipeline" | "render_preview" | "export";
  job_id: string | null;
  from_step: string | null;
  only_step: string | null;
  skip_steps: string[];
  unattended: boolean;
  can_rerun: boolean;
  message: string;
};

function parseInvalidatedRunNotice(raw: unknown): InvalidatedRunNotice | null {
  if (
    !isRecord(raw) ||
    typeof raw.message !== "string" ||
    raw.message.length === 0 ||
    (raw.kind !== "pipeline" &&
      raw.kind !== "render_preview" &&
      raw.kind !== "export")
  ) {
    return null;
  }
  return {
    kind: raw.kind,
    job_id:
      typeof raw.job_id === "string" && raw.job_id.length > 0
        ? raw.job_id
        : null,
    from_step: typeof raw.from_step === "string" ? raw.from_step : null,
    only_step: typeof raw.only_step === "string" ? raw.only_step : null,
    skip_steps: Array.isArray(raw.skip_steps)
      ? raw.skip_steps.filter((s): s is string => typeof s === "string")
      : [],
    unattended: typeof raw.unattended === "boolean" ? raw.unattended : true,
    can_rerun: raw.can_rerun !== false,
    message: raw.message,
  };
}

/**
 * Wait for a stopped job to finish winding down, then start a fresh run for an
 * invalidated run notice.
 */
export async function rerunInvalidatedRun(
  projectPath: string,
  notice: InvalidatedRunNotice,
): Promise<void> {
  try {
    if (notice.job_id) {
      try {
        await waitForPipelineJob(notice.job_id);
      } catch (err) {
        if (
          !(err instanceof JobCancelledError) &&
          !(err instanceof JobFailedError)
        ) {
          throw err;
        }
      }
    }
    if (notice.kind === "pipeline") {
      const job = await startPipelineRun(projectPath, {
        ...(notice.from_step ? { fromStep: notice.from_step } : {}),
        ...(notice.only_step ? { onlyStep: notice.only_step } : {}),
        ...(notice.skip_steps.length ? { skipSteps: notice.skip_steps } : {}),
        unattended: notice.unattended,
        useWorkingSet: true,
      });
      useDawStore.getState().setPipelineJob(job);
      return;
    }
    if (notice.kind === "render_preview") {
      const res = await startRenderPreview(projectPath);
      if (res.mode === "job") {
        useDawStore.getState().setPipelineJob(res.job);
      }
      return;
    }
    const s = useDawStore.getState();
    s.openStage("deliver");
    s.setExportRequested(true);
  } catch (err) {
    useDawStore.getState().announceStatus(errorMessage(err), { tone: "error" });
  }
}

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
  const rawInvalidated =
    result.invalidated_run ?? historyReplyResult(result).invalidated_run;
  const notice = parseInvalidatedRunNotice(rawInvalidated);
  if (notice) {
    const action =
      notice.can_rerun && !isShareProjectKey(projectPath)
        ? {
            label: toastCopy("history.runAgainAction"),
            run: () => rerunInvalidatedRun(projectPath, notice),
          }
        : undefined;
    useDawStore
      .getState()
      .announceStatus(notice.message, action ? { action } : undefined);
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
  return typeof value === "object" && value !== null && !Array.isArray(value);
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
