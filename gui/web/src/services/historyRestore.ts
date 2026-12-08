import { type HistoryTarget, historyTargetWire } from "../api";
import type { DocumentScope } from "../document/authorityState";
import { DocumentCommand } from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import { submitLiveHistoryCommand } from "./commandQueue";

export async function submitHistoryRestore(
  projectPath: string,
  target: HistoryTarget,
  expectedHeadId: HistoryEntryId,
  scope: DocumentScope,
): Promise<HistoryEntryId | null> {
  const reply = await submitLiveHistoryCommand(
    projectPath,
    DocumentCommand.RestoreHistory,
    { target: historyTargetWire(target), expected_head_id: expectedHeadId },
    scope,
  );
  return parseHistoryEntryId(reply.history_head_id);
}
