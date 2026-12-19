import { isHostProjectKey } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { LearnedWords } from "./LearnedWords";
import { useWordList } from "./useWordList";

export function LearnedWordsHost() {
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const host = isHostProjectKey(projectPath);
  const { state, retry, remove } = useWordList(projectPath, projectEpoch, host);
  if (!host) return null;
  return <LearnedWords state={state} onRemove={remove} onRetry={retry} />;
}
