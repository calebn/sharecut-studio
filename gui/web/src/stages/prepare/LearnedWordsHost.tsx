import { isHostProjectKey } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { isPipelineKindJob, isPipelineRunning } from "../../utils/pipeline";
import { LearnedWords } from "./LearnedWords";
import { useWordList } from "./useWordList";

export function LearnedWordsHost() {
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const pipelineBusy = useDawStore(
    (s) =>
      isPipelineKindJob(s.pipelineJob) &&
      isPipelineRunning(s.pipelineJob ?? undefined),
  );
  const host = isHostProjectKey(projectPath);
  const { state, retry, remove, apply, applying } = useWordList(
    projectPath,
    projectEpoch,
    host,
  );
  if (!host) return null;
  return (
    <LearnedWords
      key={`${projectPath}\u0000${projectEpoch}`}
      state={state}
      onRemove={remove}
      onRetry={retry}
      onApply={apply}
      applying={applying}
      pipelineBusy={pipelineBusy}
    />
  );
}
