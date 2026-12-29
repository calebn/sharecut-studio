import { submitDocumentCommand } from "../api";
import { serverSeqOf } from "../document/projectPatch";
import { useDawStore } from "../state/dawStore";
import {
  DocumentCommand,
  type DocumentCommandPayloads,
} from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import { CAMERA_NAME_CHANGED_CODE, CROP_CHANGED_CODE } from "../utils/apiError";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The handler's own result inside a document command reply; empty when it has none. */
export function resultOf(reply: Readonly<Record<string, unknown>>) {
  const payload = isRecord(reply.command) ? reply.command.payload : null;
  const result = isRecord(payload) ? payload.result : null;
  return isRecord(result) ? result : {};
}

export type VideoEditReply = {
  readonly changed: boolean;
  readonly queued: boolean;
  readonly historyHead: HistoryEntryId | null;
  /** `currentDocumentSeq` reaches it when the project shows the edit. */
  readonly seq: number | null;
  /** What the host tells about the edit beside that it is done. */
  readonly note?: string;
};

export async function sendVideoEdit<Type extends keyof DocumentCommandPayloads>(
  projectPath: string,
  type: Type,
  payload: DocumentCommandPayloads[Type],
): Promise<VideoEditReply> {
  const reply = await submitDocumentCommand(
    projectPath,
    type,
    { ...payload },
    // Whoever sends an auto-frame or a name says that the newer one stays, so nothing needs attention.
    ...("instead_of" in payload
      ? [
          {
            refusalInline:
              type === DocumentCommand.SetCameraLabel
                ? CAMERA_NAME_CHANGED_CODE
                : CROP_CHANGED_CODE,
          },
        ]
      : []),
  );
  const { changed, note } = resultOf(reply);
  return {
    changed: changed === true,
    queued: reply.queued === true,
    historyHead: parseHistoryEntryId(reply.history_head_id),
    seq: serverSeqOf(reply),
    ...(typeof note === "string" && note ? { note } : {}),
  };
}

/** The toast for a sent edit: done with Undo, or kept for later. Quiet when nothing changed. */
export function announceVideoEdit(
  reply: VideoEditReply,
  copy: { readonly done: string; readonly queued: string },
): void {
  const { announceStatus } = useDawStore.getState();
  if (reply.queued) announceStatus(copy.queued);
  else if (reply.changed) {
    announceStatus(copy.done, { undo: reply.historyHead });
  }
}
