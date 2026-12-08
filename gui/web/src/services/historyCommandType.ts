import { DocumentCommand } from "../types/documentCommands.generated";

const HISTORY_COMMANDS = [
  DocumentCommand.UndoHistory,
  DocumentCommand.RedoHistory,
  DocumentCommand.RestoreHistory,
  DocumentCommand.SaveSnapshot,
  DocumentCommand.RenameSnapshot,
  DocumentCommand.DeleteSnapshot,
  DocumentCommand.UndeleteSnapshot,
] as const;

export type HistoryCommandType = (typeof HISTORY_COMMANDS)[number];

const HISTORY_COMMAND_SET: ReadonlySet<string> = new Set(HISTORY_COMMANDS);

export function isHistoryCommand(type: string): type is HistoryCommandType {
  return HISTORY_COMMAND_SET.has(type);
}
