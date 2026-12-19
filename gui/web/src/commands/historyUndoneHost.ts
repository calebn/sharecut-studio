import type { HistoryEntryId } from "../types/project";

type HistoryUndone = (projectPath: string, undoneHead: HistoryEntryId) => void;

let listener: HistoryUndone | null = null;

export function registerHistoryUndone(next: HistoryUndone): void {
  listener = next;
}

export function notifyHistoryUndone(
  projectPath: string,
  undoneHead: HistoryEntryId,
): void {
  try {
    listener?.(projectPath, undoneHead);
  } catch {
    return;
  }
}
