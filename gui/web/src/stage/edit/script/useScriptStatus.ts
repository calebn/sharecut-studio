import { rowProgress } from "../../../stages/prepare/prepareMappers";
import { useDawStore } from "../../../state/dawStore";
import { isTranscribing } from "../../../state/jobMedia";
import type { ScriptStatus } from "../../../system/scriptPieces";

/** Whether the open project's transcript words are still loading. */
export const selectTranscriptLoading = (
  s: ReturnType<typeof useDawStore.getState>,
) => s.project?.meta.hydration?.transcript_words === false;

export function useScriptStatus(
  hasWords: boolean,
  onTranscribe: (() => void) | undefined,
): Exclude<ScriptStatus, { kind: "outOfDate" }> {
  const loading = useDawStore(selectTranscriptLoading);
  const transcribing = useDawStore((s) =>
    isTranscribing(s.pipelineJob, s.projectPath) ? s.pipelineJob : null,
  );
  if (loading) return { kind: "loading" };
  if (transcribing) {
    return {
      kind: "transcribing",
      progress: rowProgress(transcribing, "transcribe")?.value,
    };
  }
  return hasWords ? { kind: "ready" } : { kind: "empty", onTranscribe };
}
