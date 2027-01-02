import { documentScope, ownCommandHead } from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import type { HistoryEntryId } from "../types/project";

export function ownHeadForDisplay(
  projectPath: string,
  shown: HistoryEntryId | null,
) {
  const scope = documentScope();
  return scope.path === projectPath ? ownCommandHead(scope, shown) : null;
}

export function knownHead(projectPath: string): HistoryEntryId | null {
  const shown = useDawStore.getState().project?.history.head_id ?? null;
  return ownHeadForDisplay(projectPath, shown)?.head ?? shown;
}
