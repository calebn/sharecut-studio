import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import type { DocumentCommandPayloads } from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";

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
};

export async function sendVideoEdit<Type extends keyof DocumentCommandPayloads>(
  projectPath: string,
  type: Type,
  payload: DocumentCommandPayloads[Type],
): Promise<VideoEditReply> {
  const reply = await submitDocumentCommand(projectPath, type, { ...payload });
  return {
    changed: resultOf(reply).changed === true,
    queued: reply.queued === true,
    historyHead: parseHistoryEntryId(reply.history_head_id),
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
