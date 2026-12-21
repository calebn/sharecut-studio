import type { HistoryEntryId, ProjectView } from "../types/project";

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

export type HistoryWentBack = {
  targetEntryId: HistoryEntryId;
  fromHead: HistoryEntryId;
  newHead: HistoryEntryId;
  label: string;
  history: ProjectView["history"] | null;
};

type HistoryWentBackListener = (
  projectPath: string,
  wentBack: HistoryWentBack,
) => void;

let wentBackListener: HistoryWentBackListener | null = null;

export function registerHistoryWentBack(next: HistoryWentBackListener): void {
  wentBackListener = next;
}

export function notifyHistoryWentBack(
  projectPath: string,
  wentBack: HistoryWentBack,
): void {
  try {
    wentBackListener?.(projectPath, wentBack);
  } catch {
    return;
  }
}
