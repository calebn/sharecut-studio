import { DocumentCommand } from "../types/documentCommands.generated";
import type { DeliverSkipOutput, HistoryEntryId } from "../types/project";
import { replyHistoryHead, submitDocumentCommand } from "./documentEdits";

export async function setDeliverSkip(
  projectPath: string,
  output: DeliverSkipOutput,
  skip: boolean,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.SetDeliverSkip, {
      output,
      skip,
    }),
  );
}
