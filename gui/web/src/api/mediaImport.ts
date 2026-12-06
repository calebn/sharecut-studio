import { DocumentCommand } from "../types/documentCommands.generated";
import { submitDocumentCommand } from "./documentEdits";
import { apiFetch } from "./http";

export type ImportMediaBatchItemInput = {
  stage_id: string;
  track_id?: string;
  replace_existing?: boolean;
  label?: string;
  role?: string;
  speaker?: string;
};

export type ImportMediaBatchPayload = {
  batch_id: string;
  items: ImportMediaBatchItemInput[];
};

export type MediaBatchCancelResult = {
  cancelled: boolean;
  batch_id: string;
};

/** Remove an uncommitted staged media upload batch without touching committed audio. */
export async function cancelStagedMediaBatch(
  projectPath: string,
  batchId: string,
): Promise<MediaBatchCancelResult> {
  const encoded = encodeURIComponent(batchId);
  const res = await apiFetch(
    projectPath,
    {
      host: `/api/media/upload/${encoded}?path=${encodeURIComponent(projectPath)}`,
      guest: `/daw/media/upload/${encoded}`,
    },
    { method: "DELETE" },
  );
  return res.json() as Promise<MediaBatchCancelResult>;
}

/** Commit one validated staged media batch in a single atomic document command. */
export async function importMediaBatchCommand(
  projectPath: string,
  payload: ImportMediaBatchPayload,
  options?: { commandId?: string },
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.ImportMediaBatch,
    payload,
    options?.commandId ? { command_id: options.commandId } : undefined,
  );
}
