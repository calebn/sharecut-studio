import { canManageProjects } from "../shareMode";
import type { useDawStore } from "../state/dawStore";
import { ignoreWouldRestore } from "./transcriptIgnore";

type DawState = ReturnType<typeof useDawStore.getState>;

export function wordsRestoreAvailability(
  s: DawState,
): { reason: string | null } | null {
  if (
    s.stage !== "edit" ||
    !canManageProjects(s.projectPath) ||
    s.selection?.kind !== "transcriptRange" ||
    !s.project ||
    !ignoreWouldRestore(s.project, s.selection)
  )
    return null;
  return {
    reason:
      s.project.meta.hydration?.transcript_words === false
        ? "Transcript words not loaded"
        : s.rangeBusy
          ? "Range action in progress"
          : s.joinMutationInFlight
            ? "Wait for the join edit"
            : null,
  };
}
