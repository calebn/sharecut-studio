import { documentScope, ownCommandHead } from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import type { HistoryEntryId } from "../types/project";

export function knownHead(projectPath: string): HistoryEntryId | null {
  const shown = useDawStore.getState().project?.history.head_id ?? null;
  const scope = documentScope();
  const observation =
    scope.path === projectPath ? ownCommandHead(scope, shown) : null;
  if (observation) return observation.head;
  return shown;
}
